"""Offline regressions for replacement continuity, tranche exits, precision and evidence."""
from copy import deepcopy
from datetime import timedelta
import gzip
import json
import unittest

from monitor import jd_execution_journal as journal, jd_replacement_intents as intents
from monitor.jd_desktop_cancel import same_identity
from monitor.jd_desktop_trade import parse_recent_trade
from monitor.jd_live_readonly import model_input
from monitor.jd_order_terms import same_expiry, same_order
from scripts.jd_execution_history import backfill, report
import test_live_path as paths
from test_live_risk import scenario
import test_live_proposals as fixtures


class ReplacementTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.LiveProposalTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.old = {**self.f.proposal(), 'order_key':'a'*24, 'action':'sell',
                    'status':'pending', 'expires_at_precision':'minute'}
        self.f.data['pending_orders'].update(records=[self.old],total_count=1)
        self.f.data['pending_order_count'] = 1
        self.f.snapshot()

    def cancel(self, orders):
        return self.f.value(suggested_orders=[],order_management=[{
            'order_key':self.old['order_key'], 'action':'cancel', 'next_orders':orders,
            'reason':'新依据支持较高止盈价，保留原拟换规模。'}])

    def test_minute_precision_does_not_change_identity_or_extend_order(self):
        old = {**self.old,'expires_at':'2026-12-08T23:59:00+08:00'}
        new = {**old,'expires_at':'2026-12-08T15:59:59+00:00'}
        self.assertTrue(same_expiry(old,new))
        self.assertTrue(same_identity(self.old,{k:v for k,v in self.old.items() if k!='expires_at_precision'}))
        self.assertEqual(old['expires_at'],'2026-12-08T23:59:00+08:00')
        self.assertFalse(same_expiry(old,{**new,'expires_at':'2026-12-09T00:00:00+08:00'}))
        self.assertFalse(same_expiry({**old,'expires_at_precision':'second'},new))

    def test_noop_cancel_successor_is_flagged_but_pure_cancel_is_allowed(self):
        expiry = self.old['expires_at']
        self.f.saved(self.cancel([self.f.proposal(expires_at=expiry)]))
        self.assertTrue(any('无需撤换' in c for c in self.f.latest()['order_management'][0]['checks']))
        self.assertEqual(intents.pending(self.f.s.conn,'zheshang'),[])
        self.f.saved(self.cancel([]))
        self.assertEqual(self.f.latest()['order_management'][0]['checks'],[])

    def test_same_terms_with_a_new_day_is_a_valid_renewal_intent_only(self):
        later = (fixtures.NOW + timedelta(days=2)).isoformat()
        self.f.saved(self.cancel([self.f.proposal(expires_at=later)]))
        latest = self.f.latest()
        self.assertEqual(latest['order_management'][0]['checks'], [])
        self.assertEqual(latest['suggested_orders'], [])
        self.assertEqual(intents.pending(self.f.s.conn, 'zheshang'), [])
        self.assertEqual(self.f.s.conn.execute('SELECT status FROM jd_replacement_intents').fetchone()[0],
                         'awaiting_cancel')

    def test_partially_filled_noop_uses_remaining_quantity(self):
        old = {**self.old,'status':'partially_filled','grams':5,'filled_grams':2}
        self.assertTrue(same_order(old,self.f.proposal(grams=3)))
        self.assertFalse(same_order(old,self.f.proposal(grams=5)))
        self.assertFalse(same_order({**old,'filled_grams':None},self.f.proposal(grams=3)))

    def test_cancel_intent_survives_until_fresh_analysis_and_records_changed_size(self):
        conn = self.f.s.conn
        successor = self.f.proposal(price_cny=880,grams=4)
        self.f.saved(self.cancel([successor]))
        advice_id = conn.execute('SELECT MAX(id) FROM jd_live_advice').fetchone()[0]
        self.assertEqual(self.f.latest()['order_management'][0]['checks'],[])
        self.assertEqual(intents.pending(conn,'zheshang'),[])
        mutation = {'advice_id':advice_id,'plan':{'order_key':self.old['order_key']},
                    'verification_result':'removed_from_waiting_list','verified_at':fixtures.NOW.isoformat()}
        intents.cancellation_observed(conn,'zheshang',{**mutation,'advice_id':advice_id+100})
        self.assertEqual(intents.pending(conn,'zheshang'),[])
        intents.cancellation_observed(conn,'zheshang',mutation)
        source = model_input(conn,fixtures.NOW)['accounts']['zheshang']
        self.assertEqual(source['replacement_intents'][0]['orders'][0]['grams'],4)
        self.assertEqual(source['replacement_intents'][0]['from_advice_id'],advice_id)
        # Context not sent, or stale quote, cannot consume the intent.
        value = self.f.value(suggested_orders=[successor])
        intents.review(conn,'zheshang','codex',999,value,{**source,'replacement_intents':[]},fixtures.NOW.isoformat())
        intents.review(conn,'zheshang','codex',999,value,{**source,'quote':{'status':'stale'}},fixtures.NOW.isoformat())
        self.assertEqual(len(intents.pending(conn,'zheshang')),1)
        # A fresh model may change its proposal; record the reason instead of auto-playing the old order.
        revised = self.f.value(suggested_orders=[{**successor,'grams':3}])
        intents.review(conn,'zheshang','codex',1000,revised,source,fixtures.NOW.isoformat())
        self.assertEqual(revised['replacement_review'][0]['resolution'],'revised')
        saved = json.loads(conn.execute('SELECT payload FROM jd_replacement_intents').fetchone()[0])
        self.assertEqual(saved['orders'][0]['grams'],4)
        self.assertEqual(saved['new_orders'][0]['grams'],3)
        self.assertEqual(saved['change_basis'],revised['reassessment']['change_summary'])
        self.assertEqual(intents.pending(conn,'zheshang'),[])
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM jd_live_orders').fetchone()[0],0)

    def test_successor_is_validated_after_releasing_cancelled_capacity(self):
        self.f.saved(self.cancel([self.f.proposal(grams=12.5,price_cny=880)]))
        self.assertEqual(self.f.latest()['order_management'][0]['checks'],[])
        self.f.saved(self.cancel([self.f.proposal(grams=100,price_cny=880)]))
        self.assertTrue(self.f.latest()['order_management'][0]['checks'])


class LayerTests(unittest.TestCase):
    def setUp(self):
        self.case = paths.LivePathTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.f = self.case.f

    def layered(self, entry=830, grams=5):
        candidate = self.case.candidate(entry)
        candidate['grams'] = grams
        value = self.case.value(limit_buy_reviews=[candidate],
            suggested_orders=[self.case.value()['suggested_orders'][0],self.case.buy_order(candidate)],
            downside_scenarios=[scenario(820,'risk_limit','sell'),scenario(800,'thesis_invalidation','sell')],
            position_path=paths.path(boundary_scenario_index=1,exit_layers=[
                {'scope':'existing','grams':10,'boundary_scenario_index':0},
                {'scope':'new','grams':grams,'boundary_scenario_index':1}]))
        return value

    def test_distinct_old_new_exits_allow_add_and_watch_both_boundaries(self):
        value = self.layered()
        flat = deepcopy(value)
        flat['position_path']['exit_layers'] = []
        self.f.saved(flat)
        self.assertTrue(self.f.latest()['position_path']['checks'])
        self.f.saved(value)
        saved = self.f.latest()
        self.assertEqual(saved['checks'],[])
        self.assertEqual(saved['suggested_orders'][1]['checks'],[])
        self.assertEqual({c['price_cny'] for c in saved['review_conditions']},{800,820})
        self.assertEqual(saved['position_path']['coverage']['suggested_protected_grams'],10)
        self.assertEqual(saved['position_path']['coverage']['uncovered_after_buys_grams'],5)

    def retained(self, *, held=10.0006, partial=False, protection='draft'):
        value = self.layered(entry=810)
        value['position_path']['boundary_scenario_index'] = 0
        value['suggested_orders'].pop()
        buy = {**self.case.pending_buy(), 'price_condition':'at_or_below'}
        if partial:
            buy.update(status='partially_filled', grams=8, filled_grams=3)
        records = [buy]
        value['order_management'] = [{'order_key':buy['order_key'], 'action':'keep', 'reason':'保留低位买单。'}]
        if protection != 'draft':
            stop = value['suggested_orders'].pop()
            old = {**stop, 'action':'sell', 'order_key':'a'*24, 'status':'pending'}
            item = {'order_key':old['order_key'], 'action':'keep', 'reason':'现仓独立保护。'}
            if protection == 'switch':
                old['loss_price_cny'] = 800
                item.update(action='cancel', next_orders=[stop])
            records.append(old)
            value['order_management'].append(item)
        self.f.data.update(total_grams=held, sellable_grams=held, pending_order_count=len(records))
        self.f.data['pending_orders'].update(records=records, total_count=len(records))
        self.f.snapshot()
        return value

    def test_independent_kept_buy_counts_only_remaining_once_and_keeps_tail_visible(self):
        for state in ('draft', 'keep', 'switch'):
            with self.subTest(state=state):
                self.f.saved(self.retained(partial=True, protection=state))
                saved = self.f.latest()
                self.assertEqual(saved['checks'], [])
                path = saved['position_path']
                self.assertFalse(path['manual_resolution_required'])
                self.assertEqual(path['unallocated_existing_grams'], .0006)
                self.assertIn('0.0006克', path['execution_note'])
                self.assertEqual({c['price_cny'] for c in saved['review_conditions']}, {800,820})
                coverage = path['coverage']
                self.assertEqual(coverage['additional_buy_grams'], 5)
                self.assertAlmostEqual(coverage['after_all_buys_grams'], 15.0006)
                self.assertAlmostEqual(coverage['uncovered_after_buys_grams'], 5.0006)
                self.assertEqual(coverage['confirmed_protected_grams'], 0 if state == 'draft' else 10)
                self.assertEqual(coverage['suggested_protected_grams'], 10 if state == 'draft' else 0)
                if state == 'switch':
                    item = saved['order_management'][1]
                    self.assertEqual(item['input_order']['loss_price_cny'], 800)
                    self.assertEqual(item['next_orders'][0]['loss_price_cny'], 820)
                    self.assertEqual(saved['suggested_orders'], [])

    def test_tail_never_allows_overallocation_or_a_full_milligram_gap(self):
        for held in (9.9999, 10.001, 11):
            self.f.saved(self.retained(held=held))
            path = self.f.latest()['position_path']
            self.assertTrue(any('已知持仓' in c for c in path['checks']))
            self.assertNotIn('unallocated_existing_grams', path)
            self.assertTrue(path['manual_resolution_required'])

    def test_independent_buy_requires_unique_matching_review_and_full_tranche_plan(self):
        for case in ('duplicate', 'missing', 'wrong_exit', 'wrong_quantity', 'plan', 'short', 'expired'):
            with self.subTest(case=case):
                value = self.retained()
                reviews = value['limit_buy_reviews']
                if case == 'duplicate': reviews.append(deepcopy(reviews[0]))
                if case == 'missing': reviews.clear()
                if case == 'wrong_exit': reviews[0]['risk_exit_cny'] = 799
                if case == 'wrong_quantity': value['position_path']['exit_layers'][1]['grams'] = 4
                if case == 'plan': value['position_path']['exit_scope'] = 'plan'
                if case == 'short': value['suggested_orders'][0]['grams'] = 9
                if case == 'expired': reviews[0]['expires_at'] = (fixtures.NOW-timedelta(minutes=1)).isoformat()
                self.f.saved(value)
                path = self.f.latest()['position_path']
                self.assertTrue(path['manual_resolution_required'])
                self.assertTrue(any('已有买单' in c for c in path['checks']))

    def test_only_valid_equal_size_stop_successor_can_change_the_planned_level(self):
        for changes in (None, {'grams':9}, {'grams':11}, {'kind':'limit_sell', 'loss_price_cny':None},
                        {'expires_at':(fixtures.NOW-timedelta(minutes=1)).isoformat()}):
            with self.subTest(changes=changes):
                value = self.retained(protection='switch')
                successors = value['order_management'][1]['next_orders']
                if changes: successors[0].update(changes)
                else: successors.clear()
                self.f.saved(value)
                path = self.f.latest()['position_path']
                self.assertTrue(any('未归属' in c for c in path['checks']))
                self.assertTrue(path['manual_resolution_required'])
                self.assertEqual(path['coverage']['confirmed_protected_grams'], 10)

    def test_reaching_existing_stop_still_pauses_independent_kept_buy(self):
        value = self.retained(protection='keep')
        self.f.saved(value)
        self.f.data['quote'].update(buy_price_cny=820, sell_price_cny=820)
        self.f.snapshot()
        self.assertEqual(self.f.latest()['position_path']['state'], 'boundary_reached')
        self.f.saved(value)
        self.assertTrue(self.f.latest()['position_path']['manual_resolution_required'])

    def test_retained_buy_does_not_authorize_a_duplicate_or_a_new_entry(self):
        for entry in (810, 830):
            value = self.retained()
            candidate = self.case.candidate(entry)
            value['suggested_orders'] = [self.case.buy_order(candidate)]
            if entry != 810:
                value['limit_buy_reviews'].append(candidate)
                value['position_path']['exit_layers'][1]['grams'] = 10
            self.f.saved(value)
            saved = self.f.latest()
            self.assertTrue(saved['position_path']['manual_resolution_required'])
            self.assertTrue(saved['suggested_orders'][0]['checks'])

    def test_wrong_allocation_and_crossing_protection_are_rejected(self):
        for field, new in [('grams',9),('boundary_scenario_index',1)]:
            value = self.layered()
            value['position_path']['exit_layers'][0][field] = new
            self.f.saved(value)
            self.assertTrue(self.f.latest()['position_path']['checks'])
        value = self.layered()
        value['position_path']['exit_layers'][1]['grams'] = 4
        self.f.saved(value)
        self.assertTrue(self.f.latest()['suggested_orders'][1]['checks'])
        self.f.saved(self.layered(entry=810))
        self.assertTrue(self.f.latest()['suggested_orders'][1]['checks'])

    def test_higher_layer_boundary_counts_even_before_a_protection_order_exists(self):
        value = self.layered(entry=810)
        value['suggested_orders'] = value['suggested_orders'][1:]
        self.f.saved(value)
        self.assertTrue(self.f.latest()['suggested_orders'][0]['checks'])

    def test_large_new_position_has_no_added_small_first_trade_gate(self):
        self.f.data['cash_cny'] = 850000
        self.f.snapshot()
        self.f.saved(self.layered(grams=500))
        self.assertEqual(self.f.latest()['checks'],[])
        self.assertEqual(self.f.latest()['suggested_orders'][1]['grams'],500)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.LiveProposalTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.conn = self.f.s.conn
        self.old = {**self.f.proposal(),'order_key':'a'*24,'action':'sell','status':'pending'}
        self.at = fixtures.NOW.isoformat()

    def snapshot(self, records, at=None):
        return journal.snapshot(self.conn,'zheshang',{'pending_orders':{'complete':True,'records':records},
            'coverage':{'pending_orders':'available'},'component_times':{'pending_orders':at or self.at}},at or self.at)

    def history(self):
        return json.loads(self.conn.execute('SELECT data_json FROM jd_live_orders').fetchone()[0])

    def test_append_states_are_deduplicated_and_credentials_are_excluded(self):
        request = {'id':'r1','bank':'zheshang','advice_id':20,'status':'queued',
                   'payment_pin':'secret','plan':{'grams':'5','price':'880','password':'secret'}}
        with self.conn:
            for status in ('queued','queued','opening','order_submitted'):
                journal.request_event(self.conn,{**request,'status':status},self.at)
        events = report(self.conn,'zheshang','1970-01-01T00:00:00+00:00')['events']
        self.assertEqual(len(events),3)
        self.assertNotIn('secret',json.dumps(events))
        self.assertTrue(all(e['advice_id']==20 for e in events))

    def test_absence_is_unknown_and_out_of_order_snapshot_cannot_resurrect(self):
        with self.conn:
            self.snapshot([self.old])
            self.snapshot([], (fixtures.NOW+timedelta(seconds=1)).isoformat())
            self.assertEqual(self.history()['status'],'unknown')
            self.snapshot([self.old])
            self.assertEqual(self.history()['status'],'unknown')
        self.assertEqual(self.history()['last_observation'],'absent_from_waiting_list')

    def test_only_matching_explicit_receipt_proves_cancelled(self):
        mutation = {'id':'r1','action':'cancel_limit_order','verification_result':'removed_from_waiting_list',
                    'plan':{'order_key':self.old['order_key']},'verified_at':self.at}
        with self.conn:
            self.snapshot([self.old])
            journal.verified_cancellation(self.conn,'zheshang',mutation,{'id':'r2','cancellation_receipt_confirmed':True})
            self.assertEqual(self.history()['status'],'pending')
            journal.verified_cancellation(self.conn,'zheshang',mutation,{'id':'r1','cancellation_receipt_confirmed':True})
        self.assertEqual(self.history()['status'],'cancelled')

    def test_history_record_does_not_commit_callers_transaction(self):
        journal.ensure(self.conn)
        self.conn.commit()
        try:
            with self.conn:
                self.snapshot([self.old])
                raise ValueError('rollback')
        except ValueError:
            pass
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM jd_execution_journal').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM jd_live_orders').fetchone()[0],0)

    def test_explicit_home_trade_evidence_leaves_price_and_fees_unknown(self):
        labels = ['12-04 22:11 条件单卖出','¥80,008.00（100.0000g）','成功']
        at = '2026-12-07T09:00:00+08:00'
        trade = parse_recent_trade(labels,'zheshang',at)
        self.assertEqual(trade['grams'],100)
        self.assertEqual(trade['executed_at'],'2026-12-04T22:11:00+08:00')
        self.assertIsNone(trade['execution_price_cny'])
        self.assertIsNone(trade['fee_cny'])
        self.assertIsNone(parse_recent_trade(labels*2,'zheshang',at))
        self.assertIsNone(parse_recent_trade([*labels[:2],'失败'],'zheshang',at))
        utc = parse_recent_trade(labels,'zheshang','2026-12-07T01:00:00+00:00')
        self.assertEqual(utc['executed_at'],trade['executed_at'])
        self.assertEqual(utc['trade_id'],trade['trade_id'])
        self.assertTrue(utc['year_inferred'])
        with self.conn:
            for _ in range(2):
                journal.snapshot(self.conn,'zheshang',{'recent_trade':trade},at)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM jd_execution_journal').fetchone()[0],1)

    def test_backfill_is_idempotent_and_does_not_change_trading_state_or_orders(self):
        self.conn.execute('CREATE TABLE ai_analysis_archives(id INTEGER PRIMARY KEY,started_at TEXT)')
        self.conn.execute('CREATE TABLE ai_analysis_artifacts(id INTEGER PRIMARY KEY,archive_id INTEGER,kind TEXT,payload BLOB)')
        source = {'pending_orders':{'status':'fresh','complete':True,'records':[self.old]},
                  'component_times':{'pending_orders':self.at}}
        raw = gzip.compress(json.dumps({'live_readonly_accounts':{'accounts':{'zheshang':source}}}).encode())
        with self.conn:
            self.conn.execute('INSERT INTO ai_analysis_archives VALUES(1,?)',(self.at,))
            self.conn.execute("INSERT INTO ai_analysis_artifacts VALUES(1,1,'input_context',?)",(raw,))
        before = self.conn.execute('SELECT * FROM state').fetchall()
        with self.conn:
            backfill(self.conn,'zheshang','1970-01-01T00:00:00+00:00')
            backfill(self.conn,'zheshang','1970-01-01T00:00:00+00:00')
        self.assertEqual(self.conn.execute('SELECT * FROM state').fetchall(),before)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM jd_live_orders').fetchone()[0],0)
        self.assertEqual(len(report(self.conn,'zheshang','1970-01-01T00:00:00+00:00')['events']),1)


if __name__ == '__main__': unittest.main()
