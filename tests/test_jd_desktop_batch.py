"""Serial multi-order batches with real advice/account validation and mocked JD mutations."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from monitor import jd_desktop_auto_orders as auto
from monitor import jd_desktop_batch as batch
from monitor import jd_desktop_limit_buy as writer
from monitor import jd_desktop as desktop
from monitor.ai_events import read as events
from monitor.jd_desktop_cancel import pending_orders
from monitor.jd_live_advice import save
from monitor.jd_live_readonly import accounts, ensure_schema, model_input, record_success, set_enabled_banks
from monitor.jd_live_review import request_reviews
from monitor.store import Store
from test_live_risk import scenario

BANK = 'zheshang'
TABS = ['限价买入', '限价卖出', '止盈止损']
HEADERS = ['类型/时间', '金额/克重', '预约金价/状态']
HISTORY = '查看交易单历史记录'


class DesktopBatchTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Store(Path(work.name)/'monitor.db')
        self.conn = self.store.conn
        self.addCleanup(self.conn.close)
        ensure_schema(self.conn)
        set_enabled_banks(self.conn, [BANK])
        self.now = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
        for module in (auto, desktop):
            mocked = self.enterContext(patch.object(module, 'datetime'))
            mocked.now.side_effect = lambda *args: self.now
        self.enterContext(patch.object(auto, 'payment_pin', return_value=True))
        self.enterContext(patch.object(writer, 'trading_session', return_value={'is_open': True}))
        self.deadline = writer.one_day_deadline(self.now)
        self.snapshot = desktop.parse_product([
            '持仓克重', '12', '可卖克重', '12', '冻结克重', '0',
            '成本均价(元/克)', '750', '浙商实时金价(元/克)', '765'], BANK, self.now.isoformat(), cash=20000)
        self.refresh([])
        self.reader = Mock()
        self.state = auto.arm(self.store)

    def refresh(self, records, **changes):
        self.snapshot.update(changes)
        self.snapshot.update(pending_orders={'records': deepcopy(records), 'total_count': len(records),
                                            'complete': True, 'scope': 'bank_pending_conditional_orders'},
                             pending_order_count=len(records))
        for component in ('account', 'quote', 'cash_balance', 'pending_orders', 'sellable_grams'):
            self.snapshot['component_times'][component] = self.now.isoformat()
        self.snapshot['coverage']['pending_orders'] = 'available'
        self.snapshot['quote']['quoted_at'] = self.now.isoformat()
        record_success(self.conn, BANK, self.snapshot, self.now.isoformat())

    def publish(self, *, two_buys=False):
        self.now += timedelta(seconds=1)
        base = {'grams': 2, 'expires_at': self.deadline.isoformat(), 'reason': '测试同轮两笔独立委托。'}
        buy = {**base, 'kind': 'limit_buy', 'price_cny': 763}
        other = ({**base, 'kind': 'limit_buy', 'grams': 1, 'price_cny': 762} if two_buys else
                 {**base, 'kind': 'take_profit_stop_loss', 'price_cny': 800, 'loss_price_cny': 755})
        reviews = [{'decision': 'recommend', 'entry_price_cny': order['price_cny'], 'target_price_cny': 800,
                    'risk_exit_cny': 755, 'grams': order['grams'], 'expires_at': self.deadline.isoformat(),
                    'basis': '日线目标与风险边界。', 'reason': '到价可直接入场。'}
                   for order in (buy, other) if order['kind'] == 'limit_buy']
        value = {'action': 'hold', 'trade_horizon': '3d', 'reason': '按本行报价分配持仓。', 'risk_note': '失效即复评。',
                 'suggested_orders': [buy, other], 'limit_buy_reviews': reviews,
                 'downside_scenarios': [scenario(755, 'risk_limit', 'sell')]}
        with self.conn:
            save(self.conn, 'codex', 1, {BANK: value}, model_input(self.conn, self.now), self.now)
        row = self.conn.execute('SELECT id,advice_json FROM jd_live_advice ORDER BY id DESC LIMIT 1').fetchone()
        self.advice_id, self.raw = row[0], json.loads(row[1])
        self.assertEqual(self.raw['checks'], [])

    def queued(self):
        auto.poll(self.store, self.reader, self.state)
        return desktop.review_state(self.conn)

    def submit(self):
        def confirm(reader, bank, plan, claim):
            claim()
            return {'order_submitted': True, 'returned_home': True}

        with (patch.object(auto, 'verify_waiting_list'), patch.object(writer, 'prepare'),
              patch.object(writer, 'confirm', side_effect=confirm)):
            self.assertTrue(desktop.process_review(self.conn, self.reader, auto_limit_orders=True))
        self.assertTrue(desktop.review_state(self.conn)['mutation_claimed'])

    def observed(self, request):
        plan = request['plan']
        expires = self.deadline.strftime('%y-%m-%d %H:%M')
        if plan['kind'] == 'take_profit_stop_loss':
            row = ['止盈止损卖出', expires, '盈1600.00元', '损1510.00元', plan['grams']+'克',
                   '≥ '+plan['price']+'元/克', '≤ '+plan['loss_price']+'元/克', '等待中', '撤销']
        else:
            row = ['限价买入', expires, '1526.00元', plan['grams']+'克',
                   '≤ '+plan['price']+'元/克', '等待中', '撤销']
        return pending_orders([*TABS, '等待中(1)', *HEADERS, *row, HISTORY], BANK)['records'][0]

    def first_verified(self, *, two_buys=False):
        self.publish(two_buys=two_buys)
        first = self.queued()
        self.assertEqual(first['order_index'], 0 if two_buys else 1)
        self.assertIn('batch_id', first)
        self.submit()
        self.now += timedelta(seconds=2)
        self.first_order = self.observed(first)
        self.refresh([self.first_order])
        self.assertTrue(auto.reconcile(self.store, BANK, self.now))
        self.assertEqual(len(batch.read(self.conn, BANK)['completed']), 1)
        return first

    def test_combo_then_buy_complete_same_advice_before_requesting_reassessment(self):
        first = self.first_verified()
        original_revision = batch.read(self.conn, BANK)['revision']
        account = accounts(self.conn, self.now, selected_bank=BANK)[0]
        self.assertEqual(account['advice'][0]['lifecycle_status'], 'account_changed')
        self.assertTrue(batch.intermediate_update(self.conn, account, self.advice_id))
        self.store.set_state('ai_status:codex', {'available': True})
        with patch('monitor.trading_hours.trading_session', return_value={'is_open': True}):
            request_reviews(self.store, self.now, after_sync=True)
        self.assertFalse(any(e['id'].startswith('live-account:') for e in events(self.conn, 'codex')['pending']))

        second = self.queued()
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual((second['advice_id'], second['order_index'], second['action']),
                         (self.advice_id, 0, 'execute_limit_buy'))
        self.assertEqual(first['batch_id'], second['batch_id'])
        self.assertFalse(any(e['id'].startswith('live-desktop-order-reconciled:')
                             for e in events(self.conn, 'codex')['pending']))
        self.submit()
        self.now += timedelta(seconds=2)
        self.refresh([self.first_order, self.observed(second)])
        auto.poll(self.store, self.reader, self.state)
        completed = batch.read(self.conn, BANK)
        self.assertEqual(completed['status'], 'completed')
        self.assertEqual({item['index'] for item in completed['completed']}, {0, 1})
        self.assertEqual(self.state['banks'][BANK]['status'], 'awaiting_fresh_analysis')
        self.assertEqual(self.conn.execute('SELECT snapshot_revision FROM jd_live_advice WHERE id=?',
                                          (self.advice_id,)).fetchone()[0], original_revision)
        auto.poll(self.store, self.reader, self.state)
        self.assertEqual(desktop.review_state(self.conn)['id'], second['id'])

    def test_two_buy_orders_recheck_reserved_cash_and_do_not_repeat_the_first(self):
        from monitor.participation_review import bank_cash

        first = self.first_verified(two_buys=True)
        self.assertEqual(bank_cash(accounts(self.conn, self.now, selected_bank=BANK)[0]), 20000 - 763 * 2)
        second = self.queued()
        self.assertEqual((first['order_index'], second['order_index']), (0, 1))
        self.assertEqual(second['plan']['price'], '762.00')
        self.submit()

    def test_external_changes_do_not_authorize_continuing_an_old_batch(self):
        self.first_verified()
        baseline = deepcopy(self.snapshot)
        cases = [{'total_grams': 11}, {'cash_cny': 19000}, {'sell_fee_rate': .005}]
        for changes in cases:
            with self.subTest(changes=changes):
                self.snapshot = deepcopy(baseline)
                self.refresh([self.first_order], **changes)
                account = accounts(self.conn, self.now, selected_bank=BANK)[0]
                self.assertFalse(batch.context_matches(self.conn, BANK, batch.read(self.conn, BANK), account))
                with self.assertRaises(ValueError):
                    writer.current_plan(self.conn, BANK, self.advice_id, 0, self.now, automatic=True)

    def test_missing_modified_or_additional_pending_orders_stop_continuation(self):
        self.first_verified()
        for records in ([], [{**self.first_order, 'filled_grams': 1, 'status': 'partially_filled'}],
                        [{**self.first_order, 'loss_price_cny': 754}],
                        [self.first_order, {**self.first_order, 'order_key': 'f'*24}]):
            with self.subTest(records=records):
                self.refresh(records)
                self.assertFalse(batch.continuing(self.conn, BANK, self.advice_id, self.now))

    def test_a_new_report_supersedes_the_unsubmitted_second_order(self):
        first = self.first_verified()
        self.now += timedelta(seconds=1)
        with self.conn:
            save(self.conn, 'codex', 2, {BANK: {'action': 'hold', 'reason': '新一轮暂不买入。',
                 'risk_note': '', 'order_management': [{'order_key': self.first_order['order_key'],
                 'action': 'keep', 'reason': '保留已核实保护。'}]}}, model_input(self.conn, self.now), self.now)
        self.assertFalse(batch.continuing(self.conn, BANK, self.advice_id, self.now))
        with patch.object(auto, 'current_plan') as plan:
            auto.poll(self.store, self.reader, self.state)
            plan.assert_not_called()
        self.assertEqual(desktop.review_state(self.conn)['id'], first['id'])

    def test_revalidates_before_opening_the_next_order(self):
        self.first_verified()
        self.queued()
        self.refresh([self.first_order], cash_cny=100)
        with patch.object(writer, 'confirm') as confirm:
            desktop.process_review(self.conn, self.reader, auto_limit_orders=True)
        confirm.assert_not_called()
        self.assertFalse(desktop.review_state(self.conn)['mutation_claimed'])

    def test_revalidates_at_final_confirmation_if_cash_changes_during_prefill(self):
        self.first_verified()
        self.queued()
        submitted = []

        def confirm(reader, bank, plan, claim):
            claim()
            submitted.append(plan)

        with (patch.object(auto, 'verify_waiting_list'),
              patch.object(writer, 'prepare', side_effect=lambda *args: self.refresh([self.first_order], cash_cny=100)),
              patch.object(writer, 'confirm', side_effect=confirm) as attempted):
            desktop.process_review(self.conn, self.reader, auto_limit_orders=True)
        attempted.assert_called_once()
        self.assertEqual(submitted, [])
        self.assertFalse(desktop.review_state(self.conn)['mutation_claimed'])

    def test_incomplete_order_list_or_model_generation_change_prevents_continuation(self):
        from monitor.controls import set_enabled

        self.first_verified()
        self.snapshot['pending_orders']['complete'] = False
        record_success(self.conn, BANK, self.snapshot, self.now.isoformat())
        self.assertFalse(batch.continuing(self.conn, BANK, self.advice_id, self.now))
        self.refresh([self.first_order])
        self.assertTrue(batch.continuing(self.conn, BANK, self.advice_id, self.now))
        set_enabled(self.conn, 'codex', False)
        set_enabled(self.conn, 'codex', True)
        self.assertFalse(batch.continuing(self.conn, BANK, self.advice_id, self.now))

    def test_reached_buy_price_stops_batch_and_requests_new_analysis(self):
        first = self.first_verified()
        self.snapshot['quote'].update(buy_price_cny=762, sell_price_cny=762)
        self.refresh([self.first_order])
        auto.poll(self.store, self.reader, self.state)
        self.assertEqual(batch.read(self.conn, BANK)['status'], 'stopped')
        auto.poll(self.store, self.reader, self.state)
        self.assertEqual(self.state['banks'][BANK]['status'], 'awaiting_fresh_analysis')
        self.assertEqual(desktop.review_state(self.conn)['id'], first['id'])

    def test_restart_does_not_replay_unfinished_batch(self):
        first = self.first_verified()
        self.now += timedelta(seconds=1)
        state = auto.arm(self.store)
        self.assertEqual(batch.read(self.conn, BANK)['status'], 'stopped')
        auto.poll(self.store, self.reader, state)
        self.assertEqual(desktop.review_state(self.conn)['id'], first['id'])
        self.assertEqual(state['banks'][BANK]['status'], 'awaiting_fresh_analysis')
