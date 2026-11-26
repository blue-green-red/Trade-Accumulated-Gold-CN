"""Offline tests for compaction, explicit session isolation and CLI metrics."""
import json
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from monitor.config import Settings
from monitor.store import Store,utc_now
from monitor.ai import AIAnalyst
from monitor.ai_inputs import compact_context
from monitor.codex_runtime import Events,choose_session,run_frozen
from monitor.controls import set_enabled
from test_autonomous import response,LABELS


class SpeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.settings=replace(Settings(),ai_trading_mode='six_account',db_path=Path(self.tmp.name)/'speed.db',
            ai_optimize=True,codex_resume_enabled=True,ai_max_searches=0,clawx_api_key='',anthropic_api_key='')
        self.store=Store(self.settings.db_path);self.a=AIAnalyst(self.settings,self.store,'codex','codex')
        self.ctx={'snapshot_at':utc_now().isoformat(),'xauusd':4000,'jin10_flash_recent':[{'time_bj':'10-19 12:00','text':'test'}],
            'trading_accounts':{'control_generation':0,'accounts':{k:{'key':'codex:'+k,'revision':1,'cash':100000.123456,
                'grams':.123456789,'stop_price':None,'target_price':1100,'recent_fills':[{'price':1000,'reason':'x'*300} for _ in range(6)]} for k in LABELS}}}
        self.calls=[]
        def process(cmd,**kwargs):
            self.calls.append((cmd,kwargs))
            self.assertNotIn('CLAWX_JR_API_KEY',kwargs['env'])
            out=Path(cmd[cmd.index('-o')+1]);out.write_text(response().model_dump_json())
            turn=len(self.calls) if 'resume' in cmd else 1
            records=[{'type':'thread.started','thread_id':'11111111-1111-1111-1111-111111111111'},
                {'type':'item.started','item':{'id':'a','type':'agent_message'}},
                {'type':'turn.completed','usage':{'input_tokens':1000*turn,'cached_input_tokens':800*turn,'output_tokens':120*turn,'reasoning_output_tokens':20*turn}}]
            stdout='\n'.join(json.dumps(r) for r in records)+'\n'
            kwargs['on_stdout'](stdout)
            return SimpleNamespace(stdout=stdout,stderr='',returncode=0)
        self.a._run_process=process
    def tearDown(self):self.store.conn.close();self.tmp.cleanup()

    def test_compaction_preserves_all_account_numbers_protections_and_trigger_facts(self):
        original=deepcopy(self.ctx);original['trigger_events']=[{'id':'news','data':{'text':'test','time_bj':'10-19 12:00','actual':0}}]
        packed=compact_context(original)
        self.assertEqual(len(packed['trading_accounts']['accounts']),6)
        for key,a in packed['trading_accounts']['accounts'].items():
            for f in ('cash','grams','stop_price','target_price','revision'):self.assertEqual(a[f],original['trading_accounts']['accounts'][key][f])
            self.assertEqual(len(a['recent_fills']),3)
        self.assertEqual(packed['trigger_events'],original['trigger_events'])
        self.assertEqual(packed['jin10_flash_recent'],[])
        self.assertEqual(len(original['trading_accounts']['accounts']['short_full']['recent_fills']),6)

    def test_live_compaction_references_only_identical_account_history(self):
        trade = {'transactionTime': '2026-11-20T02:00:00+00:00', 'orderGram': 10}
        risk = {'gross_assets_cny': 10_000, 'risk_budget_cny': 400}
        state = {'total_grams': 10, 'cash_cny': 2_000, 'recent_trade': trade}
        account = {'account_risk': risk, 'recent_trade': trade, 'previous_advice': [
            {'sizing_context': {'input_state': deepcopy(state), 'input_account_risk': risk},
             'last_trade_advice': {'input_state': deepcopy(state), 'input_account_risk': risk}},
            {'sizing_context': {'input_state': {**state, 'cash_cny': 1500}, 'input_account_risk': risk},
             'last_trade_advice': {'input_state': {**state, 'recent_trade': {**trade, 'orderGram': 15}},
                                   'input_account_risk': {**risk, 'risk_budget_cny': 300}}},
        ]}
        original = {'live_readonly_accounts': {'accounts': {'zheshang': account}}}
        packed = compact_context(original)
        result = packed['live_readonly_accounts']['accounts']['zheshang']
        self.assertEqual((result['account_risk'], result['recent_trade']), (risk, trade))
        latest, earlier = result['previous_advice']
        self.assertEqual(latest['sizing_context']['input_account_risk'], {'same_as': '本账户.account_risk'})
        self.assertEqual(latest['sizing_context']['input_state']['recent_trade'], {'same_as': '本账户.recent_trade'})
        self.assertEqual(latest['last_trade_advice']['input_state'], {'same_as': '本条.sizing_context.input_state'})
        self.assertEqual(latest['last_trade_advice']['input_account_risk'], {'same_as': '本账户.account_risk'})
        self.assertEqual(earlier['sizing_context']['input_state']['cash_cny'], 1500)
        self.assertEqual(earlier['last_trade_advice']['input_state']['recent_trade']['orderGram'], 15)
        self.assertEqual(earlier['last_trade_advice']['input_account_risk']['risk_budget_cny'], 300)
        self.assertEqual(account['previous_advice'][0]['sizing_context']['input_state'], state)
        self.assertEqual(compact_context(packed), packed)

    def test_session_resume_uses_explicit_id_stable_paths_and_counts_cache_once(self):
        first={};self.a._run_codex(self.ctx,first)
        second={};self.a._run_codex(self.ctx,second)
        a,b=self.calls
        self.assertEqual(a[1]['cwd'],b[1]['cwd']);self.assertNotIn('--ephemeral',a[0])
        self.assertIn('resume',b[0]);self.assertIn('11111111-1111-1111-1111-111111111111',b[0]);self.assertNotIn('--last',b[0])
        self.assertIn('-s',b[0]);self.assertIn('read-only',b[0]);self.assertIn('--output-schema',b[0])
        self.assertEqual(second['cached'],800);self.assertEqual(second['input'],1000)
        self.assertEqual(second['output'],120)  # reasoning is included, not added again
        self.assertEqual(second['performance']['session_turn'],2)
        self.assertIn('previously_provided',b[1]['input_text'])
        self.assertLess(second['performance']['input_chars_after'],second['performance']['input_chars_before'])

    def test_switch_generation_resets_session(self):
        self.a._run_codex(self.ctx,{})
        set_enabled(self.store.conn,'codex',False);set_enabled(self.store.conn,'codex',True)
        self.a._run_codex(self.ctx,{})
        self.assertNotIn('resume',self.calls[-1][0])

    def test_turn_limit_rebuilds_session_and_failure_clears_it(self):
        self.a.settings=replace(self.settings,codex_session_max_turns=1)
        self.a._run_codex(self.ctx,{});self.a._run_codex(self.ctx,{})
        self.assertNotIn('resume',self.calls[-1][0])
        self.a._run_process=Mock(side_effect=RuntimeError('offline'))
        with self.assertRaises(RuntimeError):self.a._run_codex(self.ctx,{})
        self.assertEqual(self.store.get_state('codex_session:codex'),{})

    def test_old_output_cannot_be_replayed_when_current_cli_does_not_write_file(self):
        self.a._run_codex(self.ctx,{})
        self.a._run_process=Mock(return_value=SimpleNamespace(stdout='',stderr='',returncode=0))
        with self.assertRaises(RuntimeError):self.a._run_codex(self.ctx,{})

    def test_reset_conditions_for_age_day_model_and_generation(self):
        now=utc_now();prev={'id':'s','fingerprint':'f','generation':0,'day':now.astimezone(__import__('monitor.config',fromlist=['BJ']).BJ).date().isoformat(),'started_at':now.isoformat(),'turns':1}
        self.assertIsNotNone(choose_session(prev,'f',0,self.settings,now)[0])
        self.assertEqual(choose_session(prev,'other',0,self.settings,now)[1],'configuration_changed')
        self.assertEqual(choose_session(prev,'f',1,self.settings,now)[1],'switch_changed')
        prev['day']='2000-01-01';self.assertEqual(choose_session(prev,'f',0,self.settings,now)[1],'new_day')
        prev['day']=now.astimezone(__import__('monitor.config',fromlist=['BJ']).BJ).date().isoformat();prev['started_at']=(now-timedelta(hours=5)).isoformat()
        self.assertEqual(choose_session(prev,'f',0,self.settings,now)[1],'session_age')

    def test_legacy_toggle_keeps_ephemeral_independent_requests(self):
        self.a.settings=replace(self.settings,ai_optimize=False)
        self.a._run_codex(self.ctx,{});self.a._run_codex(self.ctx,{})
        self.assertNotEqual(self.calls[0][1]['cwd'],self.calls[1][1]['cwd'])
        self.assertTrue(all('--ephemeral' in cmd for cmd,_ in self.calls))

    def test_analyze_persists_metrics_and_model_input_without_executing_trades(self):
        result=self.a.analyze(self.ctx,'test',run_id='speed')
        self.assertEqual(result['_performance']['cached_input_tokens'],800)
        row=self.store.conn.execute('SELECT metrics_json FROM ai_runs').fetchone()
        self.assertEqual(json.loads(row[0])['input_tokens'],1000)
        saved=self.store.get_state('ai_model_input:speed:codex')
        self.assertEqual(len(saved['trading_accounts']['accounts']),6)

    def test_events_handle_partial_utf8_and_missing_cache_usage(self):
        usage={};events=Events(usage)
        raw=(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'中文'}},ensure_ascii=False)+'\n'+json.dumps({'type':'turn.completed','usage':{'input_tokens':5,'output_tokens':2}})).encode()
        for i in range(1,len(raw)):events.feed(raw[:i])
        events.feed(raw,final=True)
        self.assertEqual(usage['input'],5);self.assertNotIn('cached',usage)

    def test_codex_reconnects_inside_the_same_analysis_attempt(self):
        original = self.a._run_process
        notice = json.dumps({'type': 'error', 'message':
            'Reconnecting... 2/5 (stream disconnected before completion: tls handshake eof)'}) + '\n'
        notice += json.dumps({'type': 'error', 'message':
            'Reconnecting... waiting for network (Connection failed: error sending request)'}) + '\n'

        def process(cmd, **kwargs):
            consume = kwargs['on_stdout']
            consume(notice)
            result = original(cmd, **{**kwargs, 'on_stdout': lambda stdout: consume(notice + stdout)})
            result.stdout = notice + result.stdout
            return result

        self.a._run_process = process
        result = self.a.analyze(self.ctx, 'test', run_id='reconnect')
        self.assertEqual(result['_performance']['reconnect_events'], 2)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([row[0] for row in self.store.conn.execute('SELECT status FROM ai_runs')], ['completed'])

    def test_codex_terminal_error_remains_fatal_after_progress_notice(self):
        events = Events({})
        notice = '{"type":"error","message":"Reconnecting... 5/5 (stream disconnected)"}\n'
        events.feed(notice)
        with self.assertRaisesRegex(RuntimeError, 'Codex turn failed'):
            events.feed(notice + '{"type":"turn.failed","error":{"message":"Connection unavailable"}}\n')
        self.assertEqual(events.reconnect_events, 1)
        with self.assertRaisesRegex(RuntimeError, 'Codex turn failed'):
            Events({}).feed('{"type":"error","message":"Invalid API request"}\n')

    def test_frozen_request_preserves_exact_context_schema_and_disables_all_tools(self):
        self.a.settings=replace(self.settings,codex_resume_enabled=False,ai_history_max_queries=0,ai_page_fetch_max_calls=0)
        original=deepcopy(self.ctx)
        req={'mode':'fresh','system':'Frozen original policy','user':'Archived exact user JSON',
             'context':self.ctx,'schema':response().model_json_schema()}
        run_frozen(self.a,req,{})
        cmd=self.calls[0][0]
        self.assertEqual(cmd[-1],'-')
        self.assertEqual(self.calls[0][1]['input_text'],req['system']+'\n\n'+req['user'])
        self.assertEqual(json.loads(Path(cmd[cmd.index('--output-schema')+1]).read_text(encoding='utf-8')),req['schema'])
        self.assertIn('--ephemeral',cmd);self.assertNotIn('resume',cmd)
        for value in ('mcp_servers={}','features.apps=false','features.shell_tool=false','features.unified_exec=false',
                      'features.multi_agent=false','web_search="disabled"'):
            self.assertIn(value,cmd)
        self.assertEqual(self.ctx,original)

    def test_live_codex_limits_local_tools_and_keeps_public_research(self):
        self.a.settings = replace(self.settings, ai_trading_mode='live_only', codex_resume_enabled=False,
                                  ai_max_searches=2, ai_page_fetch_max_calls=2, ai_history_max_queries=2)
        context = {'snapshot_at': utc_now().isoformat(), 'xauusd': 4000,
                   'live_readonly_accounts': {'accounts': {'zheshang': {'status': 'fresh'}}}}
        self.a._run_codex(context, {})
        cmd = self.calls[-1][0]
        self.assertIn('--search', cmd)
        self.assertNotIn('web_search="disabled"', cmd)
        for option in ('mcp_servers={}', 'features.code_mode_host=true', 'features.apps=false',
                       'features.multi_agent=false', 'features.shell_tool=false', 'features.unified_exec=false',
                       'features.skill_search=false', 'features.skip_host_skill_discovery=true'):
            self.assertIn(option, cmd)
        self.assertIn('mcp_servers.account_history.enabled_tools=["fetch_public_page", "query_market_history"]', cmd)


if __name__=='__main__':unittest.main()
