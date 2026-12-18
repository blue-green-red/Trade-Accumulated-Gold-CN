"""Recover stacked JD order documents using mocked navigation, never submit orders."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from monitor.jd_desktop import DesktopReader, ORDERS_PATH, PRODUCT_PATH, ORDER_TABS, parse_product, sync_desktop
from monitor.jd_live_readonly import ensure_schema, set_enabled_banks, accounts
from monitor.store import Store


def immediate_wait(read, ready, **kwargs):
    value = read()
    return value if ready(value) else None


class OrderStackTests(unittest.TestCase):
    def reader(self, count=2):
        reader = object.__new__(DesktopReader)
        state = {'pages': [('zheshang', object()) for _ in range(count)], 'home': True}
        reader.uia = SimpleNamespace(UIA_NamePropertyId=1, UIA_ButtonControlTypeId=2, TreeScope_Descendants=3)
        reader.client = Mock()
        reader.products = lambda banks, path=PRODUCT_PATH: (
            [item for item in state['pages'] if item[0] in banks] if path == ORDERS_PATH else
            [('zheshang', object())] if state['home'] else [])
        reader.labels = Mock(return_value=list(ORDER_TABS.values()) + ['预约买入'])
        reader.dialogs = Mock(return_value=[])
        back = SimpleNamespace(CurrentControlType=2, CurrentIsEnabled=True, CurrentIsOffscreen=False)
        reader.windows = Mock(return_value=[object()])
        reader.elements = Mock(return_value=[back])
        reader.invoke = Mock(side_effect=lambda _: state['pages'].pop())
        return reader, state, back

    def test_two_or_more_same_bank_pages_return_one_layer_at_a_time(self):
        for count in (1, 2, 3, 8):
            with self.subTest(count=count):
                reader, state, back = self.reader(count)
                reader.return_from_orders('zheshang')
                self.assertEqual(state['pages'], [])
                self.assertEqual(reader.invoke.call_count, count)
                self.assertTrue(all(call.args == (back,) for call in reader.invoke.call_args_list))

    def test_one_back_can_close_the_whole_stack(self):
        reader, state, back = self.reader()
        reader.invoke.side_effect = lambda _: state['pages'].clear()
        reader.return_from_orders('zheshang')
        reader.invoke.assert_called_once_with(back)

    def test_no_progress_does_not_blindly_press_back_again(self):
        reader, state, back = self.reader()
        reader.invoke.side_effect = None
        with patch('monitor.jd_desktop.wait_for', side_effect=immediate_wait):
            with self.assertRaisesRegex(ValueError, 'did not reduce'):
                reader.return_from_orders('zheshang')
        reader.invoke.assert_called_once_with(back)
        self.assertEqual(len(state['pages']), 2)

    def test_ambiguous_back_controls_do_not_click_anything(self):
        reader, _, back = self.reader()
        reader.elements.return_value = [back, back]
        with self.assertRaisesRegex(ValueError, 'one back control'):
            reader.return_from_orders('zheshang')
        reader.invoke.assert_not_called()

    def test_foreign_bank_unknown_page_or_multilayer_popup_blocks_navigation(self):
        for case in ('bank', 'labels', 'popup'):
            with self.subTest(case=case):
                reader, state, _ = self.reader()
                if case == 'bank': state['pages'][0] = ('minsheng', state['pages'][0][1])
                elif case == 'labels': reader.labels.return_value = ['未知页面']
                else: reader.dialogs.return_value = [object()]
                with self.assertRaises(ValueError): reader.return_from_orders('zheshang')
                reader.invoke.assert_not_called()

    def test_limit_and_missing_home_never_report_recovery_success(self):
        reader, state, _ = self.reader(9)
        with self.assertRaisesRegex(ValueError, 'stack limit'): reader.return_from_orders('zheshang')
        self.assertEqual(len(state['pages']), 1)
        self.assertEqual(reader.invoke.call_count, 8)
        reader, state, _ = self.reader()
        state['home'] = False
        with patch('monitor.jd_desktop.wait_for', side_effect=immediate_wait):
            with self.assertRaisesRegex(ValueError, 'gold product page'): reader.return_from_orders('zheshang')

    def test_core_collection_recovers_the_stack_before_recording_fresh_home_data(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'test.db')
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ['zheshang'])
                reader, state, _ = self.reader()
                def read(banks, at):
                    self.assertFalse(state['pages'])
                    return {'zheshang': parse_product(['持仓克重', '200.0019', '浙商实时金价(元/克)', '805.22'], 'zheshang', at)}
                reader.read = Mock(side_effect=read)
                reader.refresh_holdings = Mock(return_value=200.0019)
                self.assertEqual(sync_desktop(store, reader), 'completed')
                account = accounts(store.conn, include_advice=False)[0]
                self.assertTrue(account['connected'])
                self.assertEqual(account['sellable_grams'], 200.0019)
                reader.invoke.assert_any_call(reader.elements.return_value[0])
            finally:
                store.conn.close()


if __name__ == '__main__': unittest.main()
