"""Synthetic staged paths: boundary precedence, real-order reservations, and coverage after adds."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from datetime import timedelta
import unittest
from unittest.mock import patch

from monitor.ai import ensure_schema as ensure_ai_schema
from monitor.ai_events import read
from monitor.cadence import allowed
from monitor.config import Settings
from monitor.jd_live_advice import LiveAdvice
from monitor.jd_live_path import PositionPath,format_path
from monitor.jd_live_readonly import model_input,accounts
from monitor.jd_live_review import request_reviews
from monitor.jd_live_semantics import notification_parts,blocking_checks
from monitor.public_ai import privacy_ok
from test_live_entry import review
from test_live_risk import scenario
import test_live_proposals as fixtures


def path(**changes):
    v={'target_position_pct':100,'boundary_scenario_index':0,'exit_scope':'tranche',
       'continuation':'合成路径：原假设仍有效时独立比较追加；本批到边界退出后先核对成交和旧单，再用新快照重评，不机械续买。'}
    v.update(changes);return v


class LivePathTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveProposalTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.f.data.update(total_grams=10,sellable_grams=10,frozen_grams=0,average_cost_cny=860)
        self.f.snapshot()
    def value(self,**changes):
        stop=self.f.proposal(kind='take_profit_stop_loss',grams=10,price_cny=900,loss_price_cny=820)
        v=self.f.value(position_path=path(),downside_scenarios=[scenario(820,'risk_limit','sell')],
            suggested_orders=[stop],limit_buy_reviews=[],review_conditions=[])
        v.update(changes);return v
    def saved(self,**changes):
        self.f.saved(self.value(**changes));return self.f.latest()
    def candidate(self,entry=830):return review(entry_price_cny=entry,target_price_cny=900,risk_exit_cny=800,grams=5)
    def buy_order(self,r):return self.f.proposal(kind='limit_buy',price_cny=r['entry_price_cny'],grams=r['grams'],expires_at=r['expires_at'])
    def pending_buy(self,entry=810):
        return {**self.buy_order(self.candidate(entry)),'order_key':'b'*24,'action':'buy','status':'pending','filled_grams':None}

    def test_path_reuses_boundary_and_installs_one_existing_review_watcher_without_forcing_adds(self):
        v=self.saved()
        self.assertEqual(v['schema_version'],6);self.assertEqual(v['checks'],[]);self.assertEqual(v['action'],'hold')
        self.assertEqual(v['position_path']['boundary_role'],'risk_limit')
        self.assertEqual(len(v['review_conditions']),1);self.assertEqual(v['review_conditions'][0]['price_cny'],820)
        self.assertEqual(v['position_path']['coverage']['confirmed_protected_grams'],0)
        self.assertEqual(v['position_path']['coverage']['additional_buy_grams'],0)
        self.assertIn('目标黄金仓位100%',format_path(v))
        self.assertIn('非本轮追加指令',format_path(v))
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM jd_live_orders').fetchone()[0],0)

    def test_large_immediate_add_round_trips_with_a_full_position_target(self):
        self.f.data['cash_cny'] = 850_000
        self.f.snapshot()
        value = self.saved(action='buy', grams=500, price_condition='reference', price_cny=850, suggested_orders=[])
        self.assertEqual(blocking_checks(value), [])
        self.assertEqual(value['grams'], 500)
        self.assertEqual(value['position_path']['target_position_pct'], 100)
        sizing, = value['buy_sizing_at_input']
        self.assertEqual(sizing['position_after_pct'], 50.495)
        self.assertEqual(sizing['remaining_after_batch_grams'], 500)
        self.assertEqual(notification_parts(value)['grams'], 500)
        full = self.saved(action='buy', grams=1000, price_condition='reference', price_cny=850, suggested_orders=[])
        self.assertEqual(blocking_checks(full), [])
        self.assertEqual(full['buy_sizing_at_input'][0]['position_after_pct'], 100.)
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM jd_live_orders').fetchone()[0], 0)

    def test_exit_review_has_a_slot_and_can_use_the_protection_reserve(self):
        ensure_ai_schema(self.f.s)
        ordinary = [{'condition': 'at_or_above', 'price_cny': price, 'quote_side': 'sell', 'reason': '普通行情观察。'}
                    for price in (790, 800, 810, 815)]
        self.f.s.set_state('ai_status:codex', {'available': True})
        advice = self.saved(review_conditions=ordinary)
        conditions = advice['review_conditions']
        self.assertEqual(len(conditions), 5)
        self.assertEqual((conditions[-1]['condition'], conditions[-1]['quote_side'], conditions[-1]['price_cny']),
                         ('at_or_below', 'sell', 820))
        self.assertEqual(advice['position_path']['checks'], [])

        now = fixtures.NOW + timedelta(seconds=1)
        self.f.data['quote'].update(buy_price_cny=819, sell_price_cny=819, quoted_at=now.isoformat())
        self.f.snapshot()
        settings = replace(Settings(), ai_max_runs_per_day=2, ai_urgent_reserve=1, ai_short_review_minutes=-1)
        with patch('monitor.trading_hours.trading_session', return_value={'is_open': True}):
            request_reviews(self.f.s, now, settings=settings)
        conn = self.f.s.conn
        events = [event for event in read(conn, 'codex')['pending'] if event['id'].startswith('live-price:')]
        exit_id, = [event['id'] for event in events if event['data']['threshold_cny'] == 820]
        normal_ids = [event['id'] for event in events if event['id'] != exit_id]
        self.assertTrue(normal_ids)
        with conn:
            conn.execute("INSERT INTO ai_runs(analyst,started_at,status) VALUES(?,?,'completed')", ('codex', now.isoformat()))
        self.assertFalse(allowed(settings, conn, 'codex', now, normal_ids))
        self.assertFalse(allowed(settings, conn, 'codex', now, ['live-buy-confirmed:codex:zheshang:test']))
        self.assertTrue(allowed(settings, conn, 'codex', now, normal_ids + [exit_id]))

        with conn:
            conn.execute("INSERT INTO ai_runs(analyst,started_at,status) VALUES(?,?,'completed')", ('codex', now.isoformat()))
        self.assertFalse(allowed(settings, conn, 'codex', now, [exit_id]))

    def test_exit_boundary_at_the_same_buy_observation_price_is_monitored_on_sell_quote(self):
        condition = {'condition': 'at_or_below', 'quote_side': 'buy', 'price_cny': 820, 'reason': '核对退出边界。'}
        advice = self.saved(review_conditions=[condition])
        converted, = advice['review_conditions']
        self.assertEqual(converted['quote_side'], 'sell')

    def test_actual_add_above_boundary_is_allowed_but_protection_does_not_expand_to_unfilled_buys(self):
        v=self.saved(action='buy',grams=5,price_condition='reference',price_cny=850)
        self.assertEqual(v['checks'],[])
        c=v['position_path']['coverage']
        self.assertEqual(c['after_all_buys_grams'],15);self.assertEqual(c['suggested_protected_grams'],10)
        self.assertEqual(c['uncovered_after_buys_grams'],5)
        self.assertEqual(c['cash_after_all_buys_cny'],15750)
        self.assertEqual(c['buy_first_committed_pct'],round(12750/28500*100,4))
        self.assertIn('44.74%',format_path(v))
        self.assertIn('保护不自动扩量',format_path(v))

    def test_lower_buy_within_valid_path_is_allowed_with_gap_ordering_note(self):
        r=self.candidate();v=self.saved(limit_buy_reviews=[r],suggested_orders=[self.value()['suggested_orders'][0],self.buy_order(r)])
        self.assertEqual(v['checks'],[]);self.assertIn('跳价同时触发',v['position_path']['execution_note'])
        self.assertEqual(v['position_path']['coverage']['after_all_buys_grams'],15)
        self.assertEqual(v['position_path']['coverage']['cash_after_all_buys_cny'],15850)
        self.assertEqual(v['position_path']['coverage']['buy_first_committed_pct'],round(12650/28500*100,4))

    def test_cancel_does_not_release_cash_or_add_the_proposed_successor(self):
        old={**self.pending_buy(830),'grams':8,'status':'partially_filled','filled_grams':3}
        self.f.data['pending_orders'].update(records=[old],total_count=1)
        self.f.data['pending_order_count']=1
        self.f.snapshot()
        v=self.saved(suggested_orders=[],position_path=path(target_position_pct=12),
            order_management=[{'order_key':old['order_key'],'action':'cancel','reason':'核实后重定价。',
                               'next_orders':[self.buy_order(self.candidate(835))]}])
        c=v['position_path']['coverage']
        self.assertEqual(c['after_all_buys_grams'],15)
        self.assertEqual(c['cash_after_all_buys_cny'],15850)
        self.assertEqual(c['buy_first_committed_pct'],round(12650/28500*100,4))
        self.assertEqual(v['position_path']['target_position_pct'],12)

    def test_daily_horizon_rejection_is_applied_before_counting_buy_commitments(self):
        from monitor.jd_live_advice import save
        r=self.candidate()
        v=self.value(limit_buy_reviews=[r],suggested_orders=[self.buy_order(r)])
        save(self.f.s.conn,'codex',1,{'zheshang':v},model_input(self.f.s.conn,fixtures.NOW),
             fixtures.NOW,require_daily_horizon=True)
        saved=self.f.latest()
        self.assertTrue(saved['suggested_orders'][0]['checks'])
        c=saved['position_path']['coverage']
        self.assertEqual(c['after_all_buys_grams'],10)
        self.assertNotIn('buy_first_committed_pct',c)

    def test_buy_at_or_below_exit_is_not_actionable_while_independent_protection_remains_visible(self):
        r=self.candidate(810)
        v=self.saved(limit_buy_reviews=[r],suggested_orders=[self.value()['suggested_orders'][0],self.buy_order(r)])
        self.assertTrue(v['suggested_orders'][1]['checks']);self.assertTrue(v['limit_buy_reviews'][0]['checks'])
        self.assertEqual(blocking_checks(v),[])
        safe=notification_parts(v);self.assertEqual([o['kind'] for o in safe['suggested_orders']],['take_profit_stop_loss'])
        v=self.saved(action='buy',grams=5,price_condition='at_or_below',price_cny=810)
        self.assertIsNone(notification_parts(v));self.assertTrue(blocking_checks(v))

    def test_bad_boundary_or_unexplained_protection_change_blocks_new_buy_not_safe_standalone_protection(self):
        for p in (path(boundary_scenario_index=1),path(boundary_scenario_index=None)):
            v=self.saved(action='buy',grams=1,price_cny=850,position_path=p)
            self.assertIsNone(notification_parts(v))
        v=self.saved(position_path=path(boundary_scenario_index=1))
        self.assertTrue(v['position_path']['checks']);self.assertIsNotNone(notification_parts(v))

    def test_stress_only_wait_keeps_comparison_without_installing_an_exit_or_trigger(self):
        low={'condition':'at_or_below','price_cny':830,'quote_side':'buy','reason':'低位回收后复评。'}
        pressure={**low,'price_cny':800,'reason':'下破损失测算。'}
        changes={'suggested_orders':[],'downside_scenarios':[scenario(830,'entry_reference','reassess'),
                    scenario(800,'stress_test','reassess')], 'review_conditions':[low,pressure],
                 'position_path':path(boundary_scenario_index=1)}
        v=self.saved(action='wait',**changes)
        self.assertEqual(v['checks'],[])
        self.assertIsNone(v['position_path']['boundary_price_cny'])
        self.assertEqual([c['price_cny'] for c in v['review_conditions']],[830])
        self.assertEqual(v['downside_scenarios'][1]['price_cny'],800)
        v=self.saved(action='buy',grams=10,price_cny=850,**changes)
        self.assertIsNone(v['position_path']['boundary_price_cny'])
        self.assertIsNone(notification_parts(v))

    def test_buy_review_preserves_cap_and_confirmation_and_rejects_impossible_band(self):
        from monitor.jd_live_readonly import BUY_MINIMUMS_KEY
        from monitor.jd_live_notice import follow_up
        self.f.s.set_state(BUY_MINIMUMS_KEY,{'zheshang':10})
        review={'grams':10,'recovery_price_cny':838,'hold_minutes':4,'max_buy_price_cny':845}
        condition={'condition':'at_or_below','price_cny':835,'quote_side':'buy','reason':'失守继续等待。','buy_review':review}
        v=self.saved(review_conditions=[condition],valid_for_minutes=15)
        self.assertEqual(v['action'],'hold')
        self.assertEqual(v['checks'],[])
        self.assertEqual(v['review_conditions'][0]['buy_review'],review)
        model_previous=model_input(self.f.s.conn,fixtures.NOW)['accounts']['zheshang']['previous_advice'][0]
        self.assertEqual(model_previous['review_conditions'][0]['buy_review'],review)
        self.assertIn('买价≤845元/克时复评10克',follow_up(v))
        v=self.saved(review_conditions=[{**condition,'buy_review':{**review,'grams':None}}],valid_for_minutes=15)
        self.assertEqual(v['checks'],[])
        self.assertIsNone(v['review_conditions'][0]['buy_review']['grams'])
        self.assertIn('买价≤845元/克时复评是否加仓及数量',follow_up(v))
        for changes in ({'max_buy_price_cny':837},{'hold_minutes':15},{'grams':9}):
            bad={**condition,'buy_review':{**review,**changes}}
            v=self.saved(review_conditions=[bad],valid_for_minutes=15)
            self.assertTrue(v['review_conditions'][0]['checks'])
            self.assertEqual([c['price_cny'] for c in notification_parts(v)['review_conditions']],[820])

    def test_cancel_proposal_does_not_confirm_old_buy_is_gone_or_authorize_new_adds(self):
        old=self.pending_buy();self.f.data['pending_orders'].update(records=[old],total_count=1)
        self.f.data['pending_order_count']=1;self.f.snapshot()
        management=[{'order_key':old['order_key'],'action':'cancel','reason':'旧单进入边界，先人工撤单。'}]
        v=self.saved(order_management=management,action='buy',grams=1,price_cny=850)
        self.assertTrue(v['position_path']['manual_resolution_required']);self.assertIsNone(notification_parts(v))
        r=self.candidate();v=self.saved(order_management=management,limit_buy_reviews=[r],
            suggested_orders=[self.value()['suggested_orders'][0],self.buy_order(r)])
        safe=notification_parts(v);self.assertEqual([o['kind'] for o in safe['suggested_orders']],['take_profit_stop_loss'])
        self.assertEqual(safe['order_management'][0]['action'],'cancel')

    def test_boundary_review_deduplicates_and_reaching_it_queues_only_existing_review_event(self):
        from monitor.jd_live_review import request_reviews
        from monitor.ai_events import read
        from monitor.config import Settings
        from dataclasses import replace
        from unittest.mock import patch
        condition={'condition':'at_or_below','price_cny':820,'quote_side':'sell','order_key':None,'reason':'同一边界。'}
        self.f.s.set_state('ai_status:codex',{'available':True})
        v=self.saved(review_conditions=[condition])
        self.assertEqual(len(v['review_conditions']),1)
        self.f.data['quote'].update(buy_price_cny=819,sell_price_cny=819,
            quoted_at=(fixtures.NOW+timedelta(seconds=1)).isoformat());self.f.snapshot()
        with patch('monitor.trading_hours.trading_session',return_value={'is_open':True}):
            request_reviews(self.f.s,fixtures.NOW+timedelta(seconds=1),settings=replace(Settings(),db_path=Path(self.f.tmp.name)/'live.db',ai_short_review_minutes=-1))
        events=[e for e in read(self.f.s.conn,'codex')['pending'] if e['id'].startswith('live-price:')]
        self.assertEqual(len(events),1)
        paused=accounts(self.f.s.conn,fixtures.NOW+timedelta(seconds=1))[0]['advice'][0]
        self.assertEqual(paused['position_path']['state'],'boundary_reached')
        self.assertTrue(paused['suggested_orders'][0]['checks'])
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM jd_live_orders').fetchone()[0],0)

    def test_protection_recovers_the_intermediate_sell_touch_before_rebound(self):
        from monitor.jd_live_buy_watch import record
        from monitor.jd_live_path import queued_exit_protection

        self.f.s.set_state('ai_status:codex', {'available': True})
        self.saved(action='buy', grams=5, price_cny=850)
        conn = self.f.s.conn
        old = fixtures.NOW - timedelta(seconds=1)
        touch = fixtures.NOW + timedelta(seconds=1)
        record(conn, 'zheshang', (old, old, 825, 817))
        record(conn, 'minsheng', (touch, touch, 825, 818))

        def update(now):
            self.f.data['quote'].update(buy_price_cny=830, sell_price_cny=829, quoted_at=now.isoformat())
            self.f.snapshot()
            with patch('monitor.trading_hours.trading_session', return_value={'is_open': True}):
                request_reviews(self.f.s, now)
                request_reviews(self.f.s, now)
            return [event for event in read(conn, 'codex')['pending'] if event['id'].startswith('live-price:')]

        self.assertEqual(update(fixtures.NOW + timedelta(milliseconds=500)), [])
        record(conn, 'zheshang', (touch, touch, 825, 819))
        now = fixtures.NOW + timedelta(seconds=2)
        event, = update(now)
        self.assertEqual(event['data']['quoted_at'], touch.isoformat())
        self.assertEqual(event['data']['price_cny'], 819)
        self.assertIn('随后回升至829', event['reason'])
        self.assertTrue(queued_exit_protection(conn, 'codex', [event['id']], now))
        advice = accounts(conn, now)[0]['advice'][0]
        self.assertEqual(advice['position_path']['state'], 'boundary_reached')
        self.assertEqual(advice['action_status'], 'review_required')

    def test_boundary_pauses_an_existing_buy_but_still_queues_review_and_keeps_the_archive_unchanged(self):
        from monitor.jd_live_review import request_reviews
        from monitor.ai_events import read
        from monitor.config import Settings
        from dataclasses import replace
        from unittest.mock import patch
        import json
        self.f.s.set_state('ai_status:codex',{'available':True})
        v=self.saved(action='buy',grams=5,price_cny=850)
        stored=self.f.s.conn.execute('SELECT advice_json FROM jd_live_advice WHERE id=?',(v['id'],)).fetchone()[0]
        self.f.data['quote'].update(buy_price_cny=819,sell_price_cny=819,
            quoted_at=(fixtures.NOW+timedelta(seconds=1)).isoformat());self.f.snapshot()
        now=fixtures.NOW+timedelta(seconds=1)
        live=accounts(self.f.s.conn,now)[0]['advice'][0]
        self.assertEqual(live['action_status'],'review_required')
        self.assertIsNone(notification_parts(live))
        with patch('monitor.trading_hours.trading_session',return_value={'is_open':True}):
            request_reviews(self.f.s,now,settings=replace(Settings(),db_path=Path(self.f.tmp.name)/'live.db',ai_short_review_minutes=-1))
            request_reviews(self.f.s,now,settings=replace(Settings(),db_path=Path(self.f.tmp.name)/'live.db',ai_short_review_minutes=-1))
        events=[e for e in read(self.f.s.conn,'codex')['pending'] if e['id'].startswith('live-price:')]
        self.assertEqual(len(events),1)
        self.assertEqual(self.f.s.conn.execute('SELECT advice_json FROM jd_live_advice WHERE id=?',(v['id'],)).fetchone()[0],stored)
        self.f.data['quote'].update(buy_price_cny=830,sell_price_cny=830,quoted_at=(fixtures.NOW+timedelta(seconds=2)).isoformat());self.f.snapshot()
        rebound=accounts(self.f.s.conn,fixtures.NOW+timedelta(seconds=2))[0]['advice'][0]
        self.assertEqual(rebound['position_path']['state'],'boundary_reached')
        self.assertEqual(rebound['action_status'],'review_required')
        self.assertIsNotNone(rebound['position_path']['boundary_triggered_at'])
        renewed=self.saved(action='buy',grams=5,price_cny=830)
        self.assertEqual(renewed['position_path']['state'],'current')
        self.assertEqual(renewed['action_status'],'current')

    def test_notice_shows_the_path_and_scope_but_drops_it_when_other_parts_are_unsafe(self):
        from monitor.jd_live_notice import body
        v=self.saved()
        a=accounts(self.f.s.conn,fixtures.NOW)[0]
        text=body(a,v,notification_parts(v))
        self.assertIn('之后怎么做：',text);self.assertNotIn('目标黄金仓位100%',text)
        self.assertIn('处理本批持仓',text);self.assertIn('成交后更新账户',text)
        bad=self.candidate(810)
        v=self.saved(limit_buy_reviews=[bad],suggested_orders=[self.value()['suggested_orders'][0],self.buy_order(bad)])
        text=body(a,v,notification_parts(v))
        self.assertIn('已通过独立校验',text);self.assertNotIn('之后怎么做：',text)

    def test_queued_notice_is_cancelled_if_its_buy_path_crosses_boundary_before_retry(self):
        from monitor.notification_control import set_subscription
        from monitor.notification_outbox import dispatch
        from monitor.jd_live_advice import notification_events
        from unittest.mock import Mock
        set_subscription(self.f.s.conn,'codex:live_zheshang',True)
        r=self.candidate();v=self.saved(limit_buy_reviews=[r],suggested_orders=[self.value()['suggested_orders'][0],self.buy_order(r)])
        view_id=self.f.s.conn.execute('SELECT view_id FROM jd_live_advice WHERE id=?',(v['id'],)).fetchone()[0]
        events=notification_events(self.f.s.conn,'codex',view_id)
        self.assertEqual(len(events),1)
        n=Mock();n.send.return_value=False;n.last_receipt={'status':'failed','channel':'pushplus'}
        dispatch(self.f.s,n,events,fixtures.NOW)
        self.f.data['quote'].update(buy_price_cny=819,sell_price_cny=819,quoted_at=(fixtures.NOW+timedelta(seconds=1)).isoformat());self.f.snapshot()
        dispatch(self.f.s,n,[],fixtures.NOW+timedelta(seconds=61))
        self.assertEqual(n.send.call_count,1)
        status=self.f.s.conn.execute('SELECT status FROM notification_outbox WHERE event_key=?',(events[0]['key'],)).fetchone()[0]
        self.assertEqual(status,'cancelled')

    def test_unknown_partial_fill_and_incomplete_orders_do_not_invent_protection_coverage(self):
        stop={**self.value()['suggested_orders'][0],'order_key':'c'*24,'action':'sell','status':'partially_filled','filled_grams':None}
        self.f.data['pending_orders'].update(records=[stop],total_count=1);self.f.data['pending_order_count']=1;self.f.snapshot()
        v=self.saved(suggested_orders=[],order_management=[{'order_key':stop['order_key'],'action':'keep','reason':'核对部分成交。'}])
        self.assertIsNone(v['position_path']['coverage']['confirmed_protected_grams'])
        self.f.data['pending_orders']['complete']=False;self.f.snapshot()
        v=self.saved(suggested_orders=[],order_management=[{'order_key':stop['order_key'],'action':'keep','reason':'需补全。'}])
        self.assertIsNone(v['position_path']['coverage']['after_all_buys_grams'])

    def test_bank_reported_pending_order_is_not_assumed_released_by_local_expiry(self):
        old=self.pending_buy();old['expires_at']=(fixtures.NOW-timedelta(minutes=1)).isoformat()
        self.f.data['pending_orders'].update(records=[old],total_count=1);self.f.data['pending_order_count']=1;self.f.snapshot()
        v=self.saved(order_management=[{'order_key':old['order_key'],'action':'cancel','reason':'需核对实际撤单状态。'}],
            action='buy',grams=1,price_cny=850)
        self.assertTrue(v['position_path']['manual_resolution_required'])
        self.assertIsNone(v['position_path']['coverage']['confirmed_protected_grams'])
        self.assertIsNone(notification_parts(v))

    def test_position_change_invalidates_old_path_and_new_input_carries_a_compact_previous_path(self):
        v=self.saved();before=deepcopy(v['position_path']);before.pop('state',None)
        prior=model_input(self.f.s.conn,fixtures.NOW)['accounts']['zheshang']['previous_advice'][0]
        self.assertEqual(prior['position_path']['target_position_pct'],100)
        self.assertNotIn('coverage',prior['position_path'])
        self.f.data.update(total_grams=15,sellable_grams=15,cash_cny=15750);self.f.snapshot()
        stale=self.f.latest();self.assertEqual(stale['action_status'],'account_changed')
        old_path=deepcopy(stale['position_path']);old_path.pop('state',None);self.assertEqual(old_path,before)
        v=self.saved();self.assertEqual(v['position_path']['input_grams'],15)

    def test_fresh_sell_at_an_already_crossed_boundary_is_not_blocked_as_a_stale_buy(self):
        self.f.data['quote'].update(buy_price_cny=810,sell_price_cny=810);self.f.snapshot()
        v=self.saved(action='sell',grams=5,price_condition='reference',price_cny=810,suggested_orders=[])
        self.assertEqual(v['position_path']['state'],'exit_reassessment')
        safe=notification_parts(v);self.assertIsNotNone(safe);self.assertEqual(safe['action'],'sell')

    def test_legacy_advice_remains_readable_but_new_protocol_cannot_omit_path(self):
        self.f.saved(self.f.value());self.assertIsNone(self.f.latest()['position_path'])
        v=self.saved(position_path=None);self.assertTrue(blocking_checks(v))
        with self.assertRaises(ValueError):PositionPath.model_validate(path(target_position_pct=101))
        with self.assertRaises(ValueError):PositionPath.model_validate(path(boundary_scenario_index=True))
        self.assertFalse(privacy_ok({'text':'边界845.67元/克'},
            {'live_readonly_accounts':{'accounts':{'bank':{'position_path':{'boundary_price_cny':845.67}}}}}))
