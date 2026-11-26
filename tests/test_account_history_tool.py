"""Readonly model-scoped history, bounded responses, MCP transport and backend tool wiring."""
import io
import json
import sqlite3
import subprocess
import sys
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import test_autonomous as fixtures
from monitor.history_tool import (HistoryReader, MARKET_NAME, MARKET_RESPONSE_BYTES, MARKET_TOTAL_BYTES,
                                  MarketHistoryReader, NAME, compact_json, serve)
from monitor.jd_public_history import BANK_INTRADAY, SGE_DAILY, day_start
from monitor.history_access import session
from monitor.store import utc_now


class AccountHistoryTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.AutonomousTests();self.f.setUp()
        self.asof=utc_now().isoformat()
    def tearDown(self):self.f.tearDown()
    def reader(self,model='codex',maximum=6):return HistoryReader(self.f.settings.db_path,model,self.asof,maximum)

    def test_only_own_six_accounts_no_sql_or_model_override(self):
        reader=self.reader()
        result=reader.call({})
        self.assertEqual(len(result['items']),3)
        self.assertTrue(all(r['account'].startswith('codex:') for r in result['items']))
        for args in ({'account':'claude:short_full'},{'account':'codex:short_full'},{'model':'claude'},{'sql':'SELECT * FROM state'}):
            self.assertIn('error',reader.call(args))
        self.assertTrue(all(r['account'].startswith('claude:') for r in self.reader('claude').call({})['items']))

    def test_pagination_time_cutoff_precision_and_text_bound(self):
        f=self.f;initial=f.account('short_full')['grams']
        result=self.reader().call({'account':'short_full','limit':1})
        self.assertEqual(result['items'][0]['grams'],initial)
        first=self.reader().call({'limit':1});second=self.reader().call({'limit':1,'offset':first['next_offset']})
        self.assertNotEqual(first['items'][0]['id'],second['items'][0]['id'])
        self.assertTrue(first['has_more'])
        before=(utc_now()-timedelta(days=1)).isoformat()
        self.assertEqual(self.reader().call({'end':before})['items'],[])
        future=(utc_now()+timedelta(days=1)).isoformat()
        self.assertIn('error',self.reader().call({'end':future}))
        f.store.conn.execute("UPDATE ai_portfolio_fills SET reason=? WHERE account='codex:short_full'",('long'*300,));f.store.conn.commit()
        self.assertEqual(len(self.reader().call({'account':'short_full'})['items'][0]['reason']),160)

    def test_invalid_inputs_and_query_budget(self):
        for args in ({'limit':11},{'limit':True},{'offset':-1},{'kind':'state'},{'start':'2026-01-01'}, {'start':self.asof,'end':'2020-01-01T00:00:00Z'}):
            self.assertIn('error',self.reader().call(args))
        r=self.reader(maximum=1)
        self.assertIn('items',r.call({}))
        self.assertIn('error',r.call({}))
        self.assertEqual(r.calls,2)

    def test_decisions_and_cycles_are_readonly_and_scoped(self):
        f=self.f;f.publish(short_empty=dict(reason='r'*500));self.asof=utc_now().isoformat()
        f.m.portfolios.on_tick(fixtures.snapshot());self.asof=utc_now().isoformat()
        old=f.store.conn.total_changes
        plans=self.reader().call({'kind':'plans'})
        self.assertTrue(plans['items'])
        self.assertTrue(all(r['account'].startswith('codex:') for r in plans['items']))
        self.assertNotIn('decision_json',plans['items'][0])
        self.assertTrue(all(len(r['decision']['reason'])<=160 for r in plans['items']))
        self.assertEqual(len(self.reader().call({'kind':'cycles'})['items']),3)
        self.assertEqual(f.store.conn.total_changes,old)

    def test_mcp_initialize_catalog_call_and_errors(self):
        packets=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26'}},
                 {'jsonrpc':'2.0','method':'notifications/initialized'},
                 {'jsonrpc':'2.0','id':2,'method':'tools/list'},
                 {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':NAME,'arguments':{'limit':1}}},
                 {'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'execute_sql'}}]
        output=io.StringIO();serve(self.reader(),io.StringIO('\n'.join(map(json.dumps,packets))+'\n'),output)
        results=[json.loads(l) for l in output.getvalue().splitlines()]
        self.assertEqual(len(results),4)
        self.assertTrue(results[1]['result']['tools'][0]['annotations']['readOnlyHint'])
        self.assertEqual(len(json.loads(results[2]['result']['content'][0]['text'])['items']),1)
        self.assertIn('error',results[-1])

    def test_standalone_stdio_server_works_without_project_env_or_imports(self):
        args=[sys.executable,'-I',str(Path(__file__).resolve().parents[1]/'monitor/history_tool.py'),'--db',str(self.f.settings.db_path),'--model','codex','--as-of',self.asof]
        request={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':NAME,'arguments':{'limit':1}}}
        result=subprocess.run(args,input=json.dumps(request)+'\n',text=True,capture_output=True,check=True,timeout=5)
        packet=json.loads(result.stdout)
        self.assertFalse(packet['result']['isError'])
        self.assertEqual(result.stderr,'')

    def test_cli_session_binds_identity_and_collects_audit(self):
        f=self.f;usage={}
        with session(f.a,f.context(),usage) as binding:
            spec=binding['claude']['mcpServers']['account_history']
            self.assertIn('--model',spec['args']);self.assertEqual(spec['args'][spec['args'].index('--model')+1],'codex')
            packet={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':NAME,'arguments':{'limit':1}}}
            subprocess.run([spec['command'],*spec['args']],input=json.dumps(packet)+'\n',text=True,capture_output=True,check=True,timeout=5)
        self.assertEqual(usage['performance']['history_queries'],1)
        self.assertEqual(usage['performance']['history_rows'],1)

        self.assertEqual(usage['history_queries'][0]['result']['model'],'codex')
        cancelled={}
        with session(f.a,f.context(),cancelled) as binding:
            binding['reader'].call({'limit':1})
            with binding['reader'].audit.open('a') as out:out.write('{"partial":')
        self.assertEqual(cancelled['performance']['history_queries'],1)
        self.assertTrue(cancelled['performance']['history_audit_incomplete'])
        # Production Claude wiring must retain web permissions when history is added.
        f.a.settings=replace(f.settings,ai_max_searches=2)
        def process(cmd,**kwargs):
            allowed=cmd[cmd.index('--allowedTools')+1:cmd.index('--disallowedTools')]
            self.assertIn('WebSearch',allowed);self.assertIn('WebFetch',allowed)
            self.assertIn('mcp__account_history__query_account_history',allowed)
            self.assertIn('--mcp-config',cmd)
            return SimpleNamespace(returncode=0,stdout=json.dumps({'subtype':'success','structured_output':fixtures.response().model_dump()}),stderr='')
        f.a._run_process=process
        f.a._run_claude_code(f.context(),{})

    def test_live_market_tool_exposes_only_public_jd_series(self):
        f = self.f
        f.a.settings = replace(f.settings, ai_trading_mode='live_only', ai_max_searches=0)
        end = utc_now()
        context = {'snapshot_at': end.isoformat(), 'live_readonly_accounts': {'accounts': {'zheshang': {}}}}
        usage = {}
        with session(f.a, context, usage) as binding:
            self.assertEqual([t['name'] for t in binding['definitions']], [MARKET_NAME])
            spec = binding['claude']['mcpServers']['account_history']
            query = {'series': 'zheshang', 'start': None, 'end': None}
            packets = [{'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                       {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                        'params': {'name': MARKET_NAME, 'arguments': query}}]
            call = subprocess.run([spec['command'], *spec['args']], input='\n'.join(map(json.dumps, packets))+'\n',
                                  encoding='utf-8', capture_output=True, check=True, timeout=8)
            catalog, rejected = [json.loads(line)['result'] for line in call.stdout.splitlines()]
            self.assertEqual(catalog['tools'][0]['inputSchema']['properties']['series']['enum'], [BANK_INTRADAY, SGE_DAILY])
            self.assertTrue(rejected['isError'])
            future = {**query, 'series': BANK_INTRADAY, 'end': (end + timedelta(seconds=1)).isoformat()}
            self.assertIn('error', binding['readers'][MARKET_NAME].call(future))
        self.assertEqual(usage['performance']['market_history_queries'], 2)

    def test_public_intraday_filters_to_snapshot_and_preserves_prices_with_budget(self):
        today = day_start(utc_now())
        end = today + timedelta(hours=12)
        points = [(today + timedelta(minutes=i), today + timedelta(minutes=i), (700 + i,) * 4) for i in range(760)]
        points[20] = (*points[20][:2], (601,) * 4)
        reader = MarketHistoryReader(end.isoformat(), 8)
        query = {'series': BANK_INTRADAY, 'start': (today + timedelta(seconds=30)).isoformat(), 'end': None,
                 'max_points': 80}
        with patch('monitor.history_tool.jd_public_history.bank_intraday', return_value=points) as upstream:
            results = [reader.call(query) for _ in range(8)]
        upstream.assert_called_once_with()
        usable = [result for result in results if 'error' not in result]
        self.assertGreaterEqual(len(usable), 4)
        sizes = [len(compact_json(result).encode()) for result in usable]
        self.assertLessEqual(max(sizes), MARKET_RESPONSE_BYTES)
        self.assertLessEqual(sum(sizes), MARKET_TOTAL_BYTES)
        self.assertEqual(reader.remaining_bytes, MARKET_TOTAL_BYTES - sum(sizes))
        first = usable[0]
        self.assertEqual(first['samples'], 720)
        self.assertEqual(first['last_at'], end.isoformat())
        self.assertEqual(first['max_internal_gap_seconds'], 60)
        self.assertTrue(first['coarsened_for_budget'])
        field = 'reference_price_cny'
        self.assertEqual(min(item['prices'][field][2] for item in first['items']), 601)
        self.assertEqual(first['items'][-1]['prices'][field][-1], 1420)

    def test_daily_filters_out_unfinished_candles_and_intraday_for_previous_date(self):
        today = day_start(utc_now())
        yesterday = today - timedelta(days=1)
        now = today + timedelta(hours=16)
        rows = [(yesterday, yesterday + timedelta(hours=15), (760, 800, 730, 770)),
                (today, today + timedelta(hours=15), (770, 880, 720, 800))]
        reader = MarketHistoryReader(now.isoformat(), 8)
        with patch('monitor.history_tool.jd_public_history.sge_daily', return_value=rows):
            result = reader.call({'series': SGE_DAILY, 'start': None, 'end': None})
        self.assertEqual(result['samples'], 1)
        self.assertEqual(tuple(result['items'][0]['prices']['market_price_cny']), (760, 800, 730, 770))
        with patch('monitor.history_tool.jd_public_history.bank_intraday') as upstream:
            result = reader.call({'series': BANK_INTRADAY, 'start': None, 'end': yesterday.isoformat()})
        self.assertEqual(result['status'], 'outside_provider_day')
        upstream.assert_not_called()


    def test_live_page_tool_initializes_with_cold_start_budget_and_no_simulation_history(self):
        f=self.f;usage={}
        f.a.settings=replace(f.settings,ai_trading_mode='live_only',ai_max_searches=1,ai_page_fetch_max_calls=1)
        with session(f.a,{'snapshot_at':self.asof},usage) as binding:
            self.assertEqual([t['name'] for t in binding['definitions']],['fetch_public_page'])
            self.assertIn('mcp_servers.account_history.startup_timeout_sec=30',binding['codex'])
            spec=binding['claude']['mcpServers']['account_history']
            packets=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{}},
                     {'jsonrpc':'2.0','id':2,'method':'tools/list'}]
            result=subprocess.run([spec['command'],*spec['args']],input='\n'.join(json.dumps(p) for p in packets)+'\n',
                text=True,capture_output=True,check=True,timeout=30)
            replies=[json.loads(line) for line in result.stdout.splitlines()]
            self.assertIn('serverInfo',replies[0]['result'])
            self.assertEqual([t['name'] for t in replies[1]['result']['tools']],['fetch_public_page'])

    def test_api_queries_history_then_submits_and_archives_exact_response(self):
        f=self.f
        f.a.backend='api';f.a._check_active=Mock();f.a._add_usage=Mock()
        f.a._create=Mock(side_effect=[SimpleNamespace(stop_reason='tool_use',content=[SimpleNamespace(type='tool_use',id='h1',name=NAME,input={'limit':1})]),
            SimpleNamespace(stop_reason='tool_use',content=[SimpleNamespace(type='tool_use',id='final',name='submit_portfolio_decisions',input=fixtures.response().model_dump())])])
        value=f.a.analyze(f.context(),'test',run_id='history-native')
        self.assertIsNotNone(value)
        self.assertEqual(f.a._create.call_count,2)
        self.assertEqual(value['_performance']['history_queries'],1)
        records=f.store.get_state('ai_history_queries:history-native:codex')
        self.assertEqual(len(records[0]['result']['items']),1)
        sent=f.a._create.call_args.kwargs['messages']
        self.assertEqual(sent[2]['content'][0]['tool_use_id'],'h1')
        self.assertEqual(f.account()['cash'],100000)

    def test_zero_budget_removes_history_backend(self):
        f=self.f;f.a.settings=replace(f.settings,ai_history_max_queries=0)
        with session(f.a,f.context(),{}) as binding:
            if binding:self.assertNotIn(NAME,binding['readers'])
        f.a.settings=replace(f.a.settings,ai_max_searches=0)
        with session(f.a,f.context(),{}) as binding:self.assertIsNone(binding)
