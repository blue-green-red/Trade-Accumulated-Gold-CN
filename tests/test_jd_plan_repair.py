"""Frozen-account, mock-model repair regressions; no model or financial operations."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import Mock,patch

from monitor.ai import AIAnalyst,DailyLiveResult
from monitor.config import Settings
from monitor.controls import set_enabled
from monitor.jd_live_readonly import model_input
from monitor.jd_plan_repair import repair,feedback,preview,PlanRepairResult,run_model
from monitor.jd_live_advice import DailyLiveAdviceSet
from test_autonomous import response
from test_live_risk import scenario
from test_live_path import path
import test_live_proposals as fixtures


class PlanRepairTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveProposalTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.f.data.update(total_grams=10,sellable_grams=10)
        self.old={**self.f.proposal(kind='take_profit_stop_loss',grams=5,price_cny=900,loss_price_cny=820),
                  'order_key':'a'*24,'action':'sell','status':'pending','filled_grams':None}
        self.f.data['pending_orders'].update(records=[self.old],total_count=1)
        self.f.data['pending_order_count']=1;self.f.snapshot()
        self.settings=replace(Settings(),db_path=Path(self.f.tmp.name)/'live.db',ai_trading_mode='live_only',
            jd_live_source='desktop',ai_max_runs_per_day=20,ai_urgent_reserve=0)
        self.analyst=AIAnalyst(self.settings,self.f.s,'codex','codex');self.analyst._generation=0
        self.inputs=model_input(self.f.s.conn,fixtures.NOW)
        management=[{'order_key':self.old['order_key'],'action':'keep','reason':'保留现有保护。'}]
        self.bad=self.f.value(trade_horizon='7d',suggested_orders=[self.f.proposal(
            kind='take_profit_stop_loss',grams=5,price_cny=910,loss_price_cny=820)],
            order_management=management,downside_scenarios=[scenario(820,'risk_limit','sell')],
            limit_buy_reviews=[],position_path=path())
        self.good=deepcopy(self.bad)
        self.good['suggested_orders']=[]
        self.good['order_management']=[{'order_key':self.old['order_key'],'action':'cancel',
            'reason':'新增持仓需要保护，撤后重验合并方案。','next_orders':[self.f.proposal(
                kind='take_profit_stop_loss',grams=10,price_cny=900,loss_price_cny=820)]}]
        self.view=DailyLiveResult.model_validate({**response().model_dump(),'live_account_advice':{'zheshang':self.bad}})
        self.answer=PlanRepairResult(live_account_advice=DailyLiveAdviceSet.model_validate({'zheshang':self.good}))
        with self.f.s.conn:
            self.parent=self.f.s.conn.execute("INSERT INTO ai_runs(analyst,started_at,trigger,status) VALUES('codex',?,'test','running')",(fixtures.NOW.isoformat(),)).lastrowid
        self.usage={'input':10,'output':20,'searches':2,'cached':3,'_archive':Mock()}
        self.context={'snapshot_at':fixtures.NOW.isoformat(),'live_readonly_accounts':self.inputs,'xauusd':4000}

    def execute(self):
        return repair(self.analyst,self.f.s,self.view,self.inputs,self.context,self.usage,self.parent,clock=lambda:fixtures.NOW)

    def test_conflict_feedback_includes_both_occupied_prices_and_cannot_release_old_order(self):
        original=deepcopy(self.bad)
        data=feedback(self.bad,self.inputs['accounts']['zheshang'],fixtures.NOW)
        self.assertTrue(any('820.00' in e for e in data['errors']))
        self.assertEqual(data['occupied_orders'][0]['trigger_prices_cny'],[820,900])
        self.assertEqual(self.bad,original)
        before=deepcopy(self.good);before['suggested_orders']=[self.good['order_management'][0]['next_orders'][0]]
        self.assertTrue(preview(before,self.inputs['accounts']['zheshang'],fixtures.NOW)[1])

    def test_replace_only_is_repaired_into_executable_cancel_successor_intent(self):
        source=self.inputs['accounts']['zheshang']
        source['order_replacement_mode']='cancel_then_reanalyse'
        bad=deepcopy(self.bad);bad['suggested_orders']=[]
        bad['order_management']=[{'order_key':self.old['order_key'],'action':'replace',
            'replacement':{'price_cny':910},'reason':'目标调整。'}]
        errors=feedback(bad,source,fixtures.NOW)
        self.assertTrue(any('不支持直接改单' in e for e in errors['errors']))
        self.view.live_account_advice=DailyLiveAdviceSet.model_validate({'zheshang':bad})
        with patch('monitor.jd_plan_repair.run_model',return_value=self.answer) as model:
            view,result=self.execute()
        model.assert_called_once()
        self.assertEqual(result['zheshang']['status'],'resolved')
        management=view.live_account_advice.zheshang.order_management[0]
        self.assertEqual(management.action,'cancel')
        self.assertTrue(management.next_orders)

    def test_one_correction_preserves_market_and_produces_cancel_then_fresh_analysis_intent(self):
        def model(*args):
            args[-1].update(input=7,output=5,cached=2)
            return self.answer
        with patch('monitor.jd_plan_repair.run_model',side_effect=model) as call:
            view,result=self.execute()
        call.assert_called_once()
        self.assertEqual(result['zheshang']['status'],'resolved')
        self.assertEqual(view.live_account_advice.zheshang.order_management[0].next_orders[0].grams,10)
        self.assertEqual(view.summary,self.view.summary)
        self.assertEqual(view.public_content,self.view.public_content)
        self.assertEqual(view.live_account_advice.zheshang.suggested_orders,[])
        self.assertEqual((self.usage['input'],self.usage['output'],self.usage['cached']),(17,25,5))
        self.assertEqual(self.usage['searches'],2)
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM ai_runs').fetchone()[0],2)
        metrics=json.loads(self.f.s.conn.execute('SELECT metrics_json FROM ai_runs ORDER BY id DESC LIMIT 1').fetchone()[0])
        self.assertTrue(metrics['tokens_reported_in_parent'])
        self.assertNotIn('input_tokens',metrics)
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM jd_live_advice').fetchone()[0],0)

    def test_second_invalid_plan_stops_after_one_call_and_keeps_original_blocked(self):
        bad_answer=PlanRepairResult(live_account_advice=DailyLiveAdviceSet.model_validate({'zheshang':self.bad}))
        with patch('monitor.jd_plan_repair.run_model',return_value=bad_answer) as call:
            view,result=self.execute()
        call.assert_called_once()
        self.assertIs(view,self.view)
        self.assertEqual(result['zheshang']['status'],'unresolved')
        self.assertTrue(result['zheshang']['errors'])

    def test_valid_plan_and_missing_observations_do_not_spend_an_extra_call(self):
        self.view=self.view.model_copy(update={'live_account_advice':self.answer.live_account_advice})
        with patch('monitor.jd_plan_repair.run_model') as call:
            self.assertEqual(self.execute()[1],{})
        call.assert_not_called()
        for field in ('status','quote','pending_orders'):
            source=deepcopy(self.inputs['accounts']['zheshang'])
            if field=='status':source['status']='stale'
            else:source[field]['status']='stale'
            self.assertIsNone(feedback(self.bad,source,fixtures.NOW))

    def test_exhausted_regular_quota_does_not_use_emergency_reserve(self):
        self.analyst.settings=replace(self.settings,ai_max_runs_per_day=2,ai_urgent_reserve=1)
        with patch('monitor.jd_plan_repair.run_model') as call:
            _,result=self.execute()
        call.assert_not_called()
        self.assertEqual(result['zheshang']['attempts'],0)
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM ai_runs').fetchone()[0],1)

    def test_changed_account_or_disabled_model_skips_repair(self):
        with self.f.s.conn:self.f.s.conn.execute("UPDATE jd_live_snapshots SET revision='changed'")
        with patch('monitor.jd_plan_repair.run_model') as call:
            _,result=self.execute()
        call.assert_not_called();self.assertEqual(result['zheshang']['status'],'skipped')
        set_enabled(self.f.s.conn,'codex',False)
        with patch('monitor.jd_plan_repair.run_model') as call:
            self.execute()
        call.assert_not_called()

    def test_switch_change_during_repair_discards_result(self):
        def model(*args):
            set_enabled(self.f.s.conn,'codex',False)
            return self.answer
        with patch('monitor.jd_plan_repair.run_model',side_effect=model):
            view,result=self.execute()
        self.assertIs(view,self.view)
        self.assertEqual(result['zheshang']['status'],'discarded')
        self.assertEqual(self.f.s.conn.execute('SELECT status FROM ai_runs ORDER BY id DESC LIMIT 1').fetchone()[0],'cancelled')

    def test_account_or_price_change_during_repair_discards_result(self):
        def model(*args):
            with self.f.s.conn:self.f.s.conn.execute("UPDATE jd_live_snapshots SET revision='changed'")
            return self.answer
        with patch('monitor.jd_plan_repair.run_model',side_effect=model):
            view,result=self.execute()
        self.assertIs(view,self.view)
        self.assertEqual(result['zheshang']['status'],'discarded')
        self.f.snapshot();self.inputs=model_input(self.f.s.conn,fixtures.NOW)
        with (patch('monitor.jd_plan_repair.run_model',return_value=self.answer),
              patch('monitor.price_guard.bank_moves_during_analysis',side_effect=[{}, {'zheshang':{'change_pct':1}}])):
            view,result=self.execute()
        self.assertIs(view,self.view)
        self.assertEqual(result['zheshang']['status'],'discarded')

    def test_correction_does_not_merge_unsolicited_bank_or_change_research(self):
        answer=PlanRepairResult(live_account_advice=DailyLiveAdviceSet.model_validate(
            {'zheshang':self.good,'minsheng':self.good}))
        with patch('monitor.jd_plan_repair.run_model',return_value=answer):
            view,result=self.execute()
        self.assertEqual(set(result),{'zheshang'})
        self.assertIsNone(view.live_account_advice.minsheng)
        self.assertEqual(view.public_content,self.view.public_content)

    def test_model_failure_is_bounded_counted_and_does_not_leak_error_text(self):
        with patch('monitor.jd_plan_repair.run_model',side_effect=RuntimeError('secret-credential')) as call:
            view,result=self.execute()
        call.assert_called_once();self.assertIs(view,self.view)
        self.assertEqual(result['zheshang']['status'],'failed')
        self.assertNotIn('secret-credential',json.dumps(result))
        self.assertEqual(self.f.s.conn.execute('SELECT status FROM ai_runs ORDER BY id DESC LIMIT 1').fetchone()[0],'failed')

    def test_no_action_is_recorded_as_deferred_rather_than_successful_protection(self):
        deferred=deepcopy(self.bad);deferred['suggested_orders']=[]
        answer=PlanRepairResult(live_account_advice=DailyLiveAdviceSet.model_validate({'zheshang':deferred}))
        with patch('monitor.jd_plan_repair.run_model',return_value=answer):
            view,result=self.execute()
        self.assertEqual(result['zheshang']['status'],'deferred')
        self.assertIs(view,self.view)

    def test_correction_cannot_change_immediate_action_or_trade_horizon(self):
        for changes in ({'trade_horizon':'9d'},{'action':'buy','grams':1}):
            raw={**self.good,**changes}
            answer=PlanRepairResult(live_account_advice=DailyLiveAdviceSet.model_validate({'zheshang':raw}))
            with patch('monitor.jd_plan_repair.run_model',return_value=answer):
                view,result=self.execute()
            self.assertIs(view,self.view)
            self.assertEqual(result['zheshang']['status'],'unresolved')

    def test_account_only_cli_round_trip_has_no_search_or_evidence_tools(self):
        from types import SimpleNamespace
        reports={'zheshang':feedback(self.bad,self.inputs['accounts']['zheshang'],fixtures.NOW)}
        def process(cmd,**kwargs):
            self.assertNotIn('--search',cmd)
            self.assertFalse(any('mcp_servers.account_history' in argument for argument in cmd))
            self.assertIn('web_search="disabled"',cmd)
            self.assertIn('features.code_mode_host=false',cmd)
            Path(cmd[cmd.index('-o')+1]).write_text(self.answer.model_dump_json(),encoding='utf-8')
            return SimpleNamespace(stdout='',stderr='',returncode=0)
        from contextlib import nullcontext
        self.analyst._run_process=process
        with patch('monitor.codex_runtime.serial_execution',return_value=nullcontext(0)):
            parsed=run_model(self.analyst,self.f.s,self.inputs,reports,self.context,{'input':0,'output':0,'searches':0})
        self.assertEqual(parsed.live_account_advice.zheshang.order_management[0].next_orders[0].grams,10)

    def test_adapter_has_account_only_schema_no_tools_and_same_model(self):
        reports={'zheshang':feedback(self.bad,self.inputs['accounts']['zheshang'],fixtures.NOW)}
        def run(adapter,context,usage):
            self.assertEqual(adapter.model,self.analyst.model)
            self.assertEqual(adapter.settings.ai_max_searches,0)
            self.assertEqual(adapter.settings.ai_page_fetch_max_calls,0)
            self.assertTrue(usage['_frozen_no_tools'])
            self.assertEqual(set(adapter.result_type(context).model_json_schema()['properties']),{'live_account_advice'})
            self.assertNotIn('public_content',context)
            self.assertEqual(context['order_plan_feedback'],reports)
            return '',[],self.answer
        with patch('monitor.codex_runtime.run',side_effect=run):
            run_model(self.analyst,self.f.s,self.inputs,reports,self.context,{})

    def test_analyze_publishes_only_final_corrected_plan_and_archives_feedback(self):
        with self.f.s.conn:self.f.s.conn.execute('DELETE FROM ai_runs')
        with (patch.object(self.analyst,'_run_codex',return_value=('original research',[],self.view)) as first,
              patch('monitor.jd_plan_repair.run_model',return_value=self.answer) as correction,
              patch('monitor.ai.utc_now',return_value=fixtures.NOW)):
            result=self.analyst.analyze(self.context,'test',run_id='repair-integration')
        self.assertIsNotNone(result)
        first.assert_called_once();correction.assert_called_once()
        rows=self.f.s.conn.execute('SELECT advice_json FROM jd_live_advice').fetchall()
        self.assertEqual(len(rows),1)
        saved=json.loads(rows[0][0])
        self.assertEqual(saved['checks'],[])
        self.assertEqual(saved['order_repair']['status'],'resolved')
        self.assertEqual(saved['suggested_orders'],[])
        self.assertEqual(saved['order_management'][0]['next_orders'][0]['grams'],10)
        kinds=[row[0] for row in self.f.s.conn.execute('SELECT kind FROM ai_analysis_artifacts')]
        self.assertIn('order_plan_repair_feedback',kinds)
        self.assertIn('order_plan_repair_result',kinds)
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM ai_views').fetchone()[0],1)


if __name__=='__main__':unittest.main()
