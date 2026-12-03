"""Recover recognized sell panels without treating draft input as available holdings."""
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from monitor.jd_desktop import DesktopReader, ORDERS_PATH, sellable_panel_grams


class DesktopRecoveryTests(unittest.TestCase):
    def test_sellable_quantity_uses_the_explicit_maximum_not_draft_digits(self):
        for label, expected in [('最多卖出360.0014克', Decimal('360.0014')),
                                ('最多可卖出 1,234.5678 克', Decimal('1234.5678')),
                                ('最多卖出0克', Decimal(0))]:
            with self.subTest(label=label):
                self.assertEqual(sellable_panel_grams(['卖出克重(克)', '1', label, '立即卖出']), expected)

    def test_unknown_invalid_or_ambiguous_maximum_is_not_a_known_quantity(self):
        for labels in (['1'], ['最多卖出--克'], ['最多卖出NaN克'], ['最多卖出-1克'],
                       ['最多卖出1,,000克'], ['最多卖出2克', '最多卖出3克']):
            with self.subTest(labels=labels):
                self.assertIsNone(sellable_panel_grams(labels))

    def test_read_available_reuses_and_closes_a_recognized_existing_sell_panel(self):
        reader = Mock()
        reader.market_panel_visible.return_value = True
        dialog = object()
        reader.market_dialog.return_value = dialog
        reader.labels.return_value = ['卖出克重(克)', '最多卖出360.0014克', '立即卖出']
        self.assertEqual(DesktopReader.read_sellable_grams(reader, 'zheshang'), Decimal('360.0014'))
        reader.open_market_panel.assert_not_called()
        reader.gram_input_labels.assert_not_called()
        reader.close_market_panel.assert_called_once_with('zheshang', 'market_sell')
        reader.invoke.assert_not_called()

    def test_available_read_failure_still_closes_the_panel(self):
        reader = Mock()
        reader.market_panel_visible.return_value = False
        reader.labels.side_effect = ValueError('rerendered')
        with self.assertRaises(ValueError):
            DesktopReader.read_sellable_grams(reader, 'zheshang')
        reader.open_market_panel.assert_called_once_with('zheshang', 'market_sell')
        reader.close_market_panel.assert_called_once_with('zheshang', 'market_sell')

    def test_recovery_leaves_unrecognized_or_other_bank_panels_alone(self):
        reader = Mock()
        reader.market_panel_visible.return_value = False
        DesktopReader.return_from_sell_panel(reader, 'zheshang')
        reader.market_panel_visible.assert_called_once_with('zheshang', 'market_sell')
        reader.close_market_panel.assert_not_called()

    def test_close_requires_observing_panel_disappearance_on_both_sides(self):
        for action in ('market_buy', 'market_sell'):
            with self.subTest(action=action):
                reader = Mock()
                close = SimpleNamespace(CurrentIsEnabled=True, CurrentIsOffscreen=False)
                reader.elements.return_value = [close]
                for visible in (False, True):
                    reader.market_panel_visible.return_value = visible
                    reader.invoke.reset_mock()
                    with patch('monitor.jd_desktop.wait_for', side_effect=lambda read, ready: read()):
                        if visible:
                            with self.assertRaisesRegex(ValueError, 'verify the market panel'):
                                DesktopReader.close_market_panel(reader, 'zheshang', action)
                        else:
                            DesktopReader.close_market_panel(reader, 'zheshang', action)
                    reader.invoke.assert_called_once_with(close)

    def test_ambiguous_close_control_does_not_click(self):
        reader = Mock()
        close = SimpleNamespace(CurrentIsEnabled=True, CurrentIsOffscreen=False)
        reader.elements.return_value = [close, close]
        with self.assertRaises(ValueError):
            DesktopReader.close_market_panel(reader, 'zheshang', 'market_sell')
        reader.invoke.assert_not_called()

    def test_refresh_recovers_stale_sell_form_then_reads_cash_and_pending_orders(self):
        reader = object.__new__(DesktopReader)
        panel = {'kind': 'market_sell'}
        steps = []

        def close_market(bank, action):
            self.assertEqual(panel['kind'], action)
            steps.append('close_' + action)
            panel['kind'] = None

        def open_panel(kind):
            self.assertIsNone(panel['kind'])
            steps.append('open_' + kind)
            panel['kind'] = kind

        def return_orders(bank):
            if panel['kind'] == 'orders':
                steps.append('close_orders')
                panel['kind'] = None

        reader.market_panel_visible = lambda bank, action: panel['kind'] == action
        reader.close_market_panel = Mock(side_effect=close_market)
        reader.close_buy_panel = lambda bank: close_market(bank, 'market_buy')
        reader.return_from_orders = Mock(side_effect=return_orders)
        reader.open_buy_panel = Mock(side_effect=lambda bank: open_panel('market_buy'))
        reader.read = Mock(return_value={'zheshang': {'cash_cny': 20000,
                                                     'component_times': {'cash_balance': 'cash_at'}}})
        reader.select_buy_weight = Mock()
        reader.gram_input_labels = Mock(return_value=['1克起购，0.0001克递增'])
        reader.products = lambda banks, path=(): [('zheshang', object())] if path == ORDERS_PATH and panel['kind'] == 'orders' else []
        reader.open_orders_panel = Mock(side_effect=lambda bank: open_panel('orders'))
        reader.open_waiting_orders = Mock()
        pending = {'records': [], 'total_count': 0, 'complete': True}
        reader.read_pending_orders = Mock(return_value=pending)

        result = reader.refresh_panels('zheshang')

        self.assertEqual(result['cash'], (20000, 'cash_at'))
        self.assertEqual(result['pending_orders'], pending)
        self.assertIn('buy_gram_rule', result)
        self.assertIsNone(panel['kind'])
        self.assertEqual(steps, ['close_market_sell', 'open_market_buy', 'close_market_buy',
                                 'open_orders', 'close_orders'])

    def test_failed_sell_recovery_does_not_open_another_form_or_claim_fresh_inputs(self):
        reader = Mock()
        reader.return_from_sell_panel.side_effect = ValueError('close not verified')
        reader.products.return_value = []
        with patch('monitor.jd_desktop.time.sleep'), self.assertLogs('monitor.jd_desktop', level='WARNING'):
            self.assertEqual(DesktopReader.refresh_panels(reader, 'zheshang'), {})
        reader.open_buy_panel.assert_not_called()
        reader.open_orders_panel.assert_not_called()


if __name__ == '__main__':
    unittest.main()
