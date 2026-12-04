"""Reproduce JD's same-trigger rejection without calling the client or trading APIs."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch

from monitor import jd_desktop_limit_buy as writer
from monitor import jd_desktop_recovery as recovery
from monitor.jd_desktop import DesktopReader, ORDER_TABS, ORDERS_PATH, PRODUCT_PATH
from monitor.jd_live_proposals import trigger_conflict, trigger_prices, validate_proposals

NOW = datetime(2026, 12, 4, 2, 40, tzinfo=timezone.utc)
MESSAGE = '单个价格只能设置一笔订单，建议重设价格后再试。'


def order(kind='take_profit_stop_loss', price=800, **changes):
    return {'kind': kind, 'price_cny': price, 'loss_price_cny': 776.02 if kind == 'take_profit_stop_loss' else None,
            'grams': 100, 'expires_at': (NOW + timedelta(days=1)).isoformat(), 'reason': '复现同价保护单冲突。', **changes}


class TriggerConflictTests(unittest.TestCase):
    def test_both_legs_reserve_prices_across_all_five_order_types(self):
        combo = order()
        self.assertEqual({str(p) for p in trigger_prices(combo)}, {'800.0', '776.02'})
        for kind in ('limit_buy', 'limit_sell', 'take_profit', 'stop_loss', 'take_profit_stop_loss'):
            for price in (800, 776.02):
                with self.subTest(kind=kind, price=price):
                    other = order(kind, price, grams=1, loss_price_cny=750 if kind == 'take_profit_stop_loss' else None)
                    self.assertIn(f'{price:.2f}', trigger_conflict(other, [combo]))
        self.assertIsNone(trigger_conflict(order('stop_loss', 775), [combo]))
        self.assertEqual(trigger_prices({'price_cny': None}), set())

    def test_same_batch_rejects_both_conflicting_proposals_without_modifying_terms(self):
        proposals = [order(), order('stop_loss', 776.02, grams=200.0014)]
        original = deepcopy(proposals)
        value = {'action': 'hold', 'order_management': [], 'suggested_orders': proposals}
        source = {'status': 'fresh', 'sellable_grams': 300.0014, 'total_grams': 300.0014,
                  'quote': {'status': 'fresh', 'sell_price_cny': 795.3},
                  'pending_orders': {'status': 'fresh', 'complete': True, 'records': [], 'total_count': 0}}
        warnings = validate_proposals(value, source, NOW)
        self.assertEqual(len(warnings), 2)
        for item, before in zip(proposals, original):
            self.assertIn('776.02', item['checks'][0])
            self.assertEqual({k:v for k,v in item.items() if k != 'checks'}, before)
        # The planner may choose a distinct, independently supported level; the validator never invents one.
        proposals[1]['price_cny'] = 775
        self.assertEqual(validate_proposals(value, source, NOW), [])

    def test_pending_partial_order_still_occupies_both_prices_but_closed_orders_do_not(self):
        source = {'status': 'fresh', 'sellable_grams': 1000, 'total_grams': 1000,
                  'quote': {'status': 'fresh', 'sell_price_cny': 795.3},
                  'pending_orders': {'status': 'fresh', 'complete': True, 'total_count': 1,
                                     'records': [order(status='partially_filled', action='sell', filled_grams=20, order_key='old')]}}
        value = {'action': 'hold', 'order_management': [], 'suggested_orders': [order('stop_loss', 776.02)]}
        self.assertTrue(any('单个触发价' in x for x in validate_proposals(value, source, NOW)))
        source['pending_orders']['records'][0]['status'] = 'cancelled'
        self.assertEqual(validate_proposals(value, source, NOW), [])

    def test_current_plan_rechecks_old_published_advice_against_the_latest_pending_orders(self):
        candidate = order('stop_loss', 776.02, grams=200.0014)
        advice = {'id': 1, 'validation_version': 1, 'lifecycle_status': 'current',
                  'suggested_orders': [candidate], 'checks': []}
        account = {'advice': [advice], 'source': 'desktop', 'connected': True, 'fetched_at': NOW.isoformat(),
                   'quote': {'status': 'fresh'}, 'pending_orders': {'status': 'fresh', 'complete': True,
                   'records': [order(status='pending', action='sell')], 'total_count': 1}}
        with patch.object(writer, 'accounts', return_value=[account]), \
             patch.object(writer, 'review_context_current', return_value=True), \
             patch.object(writer, 'trading_session', return_value={'is_open': True}):
            with self.assertRaisesRegex(writer.LimitBuyError, '776.02'):
                writer.current_plan(object(), 'zheshang', 1, 0, NOW, kind='stop_loss', automatic=True)

    def test_shared_desktop_prompt_contains_the_price_reservation_rule(self):
        from monitor.jd_live_advice import DESKTOP_ORDER_OUTPUT_RULES
        self.assertIn('组合单两腿均占用价位', DESKTOP_ORDER_OUTPUT_RULES)


class RejectionRecoveryTests(unittest.TestCase):
    def reader(self, labels=None):
        reader = Mock()
        page, dialog, button = object(), object(), object()
        state = {'open': True}
        reader.products.return_value = [('zheshang', page)]
        reader.labels.side_effect = lambda scope: list(ORDER_TABS.values()) if scope is page else (
            labels if labels is not None else ['交易提示', MESSAGE])
        reader.dialogs.side_effect = lambda _: [dialog] if state['open'] else []
        reader.invoke.side_effect = lambda _: state.update(open=False)
        return reader, page, dialog, button, state

    def test_recognized_business_rejection_is_reported_before_any_final_confirmation(self):
        for kind in ('limit_buy', 'limit_sell', 'take_profit', 'stop_loss', 'take_profit_stop_loss'):
            with self.subTest(kind=kind):
                reader, _, dialog, button, state = self.reader()
                draft, claim = object(), Mock()
                reader.invoke.side_effect = lambda target: state.update(open=target is draft)
                with patch.object(writer, 'verify_form'), patch.object(writer, 'retry_enabled', return_value=True), \
                     patch.object(writer, 'appointment_button', return_value=draft), \
                     patch.object(writer, 'invoker', return_value=button) as locate, \
                     patch.object(writer, 'enter_payment_pin') as pin:
                    with self.assertRaisesRegex(writer.LimitBuyError, MESSAGE):
                        writer.confirm(reader, 'zheshang', {'kind': kind}, claim)
                self.assertEqual([call.args[0] for call in reader.invoke.call_args_list], [draft, button])
                locate.assert_called_once_with(reader, dialog, '我知道了')
                claim.assert_not_called(); pin.assert_not_called()
                self.assertFalse(state['open'])

    def test_recovery_acknowledges_only_the_known_message_and_returns_home(self):
        reader, page, dialog, button, state = self.reader(['交易提示', MESSAGE, '我知道了'])
        state['orders'] = True
        reader.products.side_effect = lambda banks, path=PRODUCT_PATH: [('zheshang', page)] if path == PRODUCT_PATH or state['orders'] else []
        reader.close_orders_panel.side_effect = lambda _: state.update(orders=False)
        with patch.object(writer, 'invoker', return_value=button):
            DesktopReader.return_from_orders(reader, 'zheshang')
        reader.invoke.assert_called_once_with(button)
        reader.close_orders_panel.assert_called_once_with('zheshang')

    def test_unknown_extra_auth_or_ambiguous_dialog_never_clicks(self):
        for labels in (['交易提示', '未知错误'], ['支付密码验证', MESSAGE],
                       ['交易提示', MESSAGE, '请输入支付密码'], ['交易提示', MESSAGE, '我知道了', '确认下单']):
            reader, *_ = self.reader(labels)
            with patch.object(writer, 'invoker') as locate:
                self.assertFalse(recovery.dismiss_order_rejection(reader, 'zheshang'))
            locate.assert_not_called(); reader.invoke.assert_not_called()
        reader, *_ = self.reader()
        reader.dialogs.return_value = [object(), object()]; reader.dialogs.side_effect = None
        self.assertIsNone(recovery.order_rejection(reader, 'zheshang'))
        reader.invoke.assert_not_called()

    def test_dismissal_is_not_success_until_the_dialog_is_gone(self):
        reader, _, _, button, _ = self.reader()
        reader.invoke.side_effect = None
        with patch.object(writer, 'invoker', return_value=button), \
             patch('monitor.jd_desktop.wait_for', side_effect=lambda read, ready: read()):
            self.assertFalse(recovery.dismiss_order_rejection(reader, 'zheshang'))


if __name__ == '__main__':
    unittest.main()
