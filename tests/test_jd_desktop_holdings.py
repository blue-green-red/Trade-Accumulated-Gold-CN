"""Offline JD desktop detail navigation and account synchronization."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from monitor.jd_desktop import (DesktopReader, HOLDINGS_PATH, ORDERS_PATH, PRODUCT_PATH,
                                parse_product, product_matches, sync_desktop)
from monitor.jd_live_readonly import accounts, ensure_schema, set_enabled_banks
from monitor.store import Store


def immediate(read, ready, **kwargs):
    result = read()
    return result if ready(result) else None


class DetailNavigationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("monitor.jd_desktop.wait_for", side_effect=immediate))
        reader = self.reader = object.__new__(DesktopReader)
        reader.uia = SimpleNamespace(UIA_NamePropertyId=1, UIA_ButtonControlTypeId=2,
                                     TreeScope_Descendants=3, UIA_TextControlTypeId=4,
                                     UIA_IsInvokePatternAvailablePropertyId=5)
        reader.client = Mock()
        reader.client.CompareElements.side_effect = lambda x, y: x is y
        reader.client.CreatePropertyCondition.side_effect = lambda key, name: name
        home, detail, window = object(), object(), object()
        reader.windows = Mock(return_value=[window])
        self.pages = []
        reader.products = lambda banks, path=PRODUCT_PATH: {
            PRODUCT_PATH: [('zheshang', home)], HOLDINGS_PATH: self.pages, ORDERS_PATH: []
        }[path]
        self.home = ['持仓克重', '0.0008', '明细', '浙商实时金价(元/克)', '788']
        self.detail = ['浙商持仓克重', '100.0008', '≈', '78,900.63', '元', '单笔均价', '787.96']
        reader.labels = lambda page: self.home if page is home else self.detail
        reader.dialogs = Mock(return_value=[])
        def item(kind):
            return Mock(CurrentControlType=kind, CurrentIsEnabled=True, CurrentIsOffscreen=False,
                        CurrentClassName='')
        self.entry, self.outer, inner = item(4), item(2), item(2)
        self.buttons = [inner, self.outer]
        def controls(scope, tree, name):
            if name == '明细' and scope is home:
                return [self.entry]
            if name == '返回':
                return [inner] if scope is detail else self.buttons
            return []
        reader.elements = controls
        def navigate(item):
            if item is self.entry:
                self.assertFalse(self.pages)
                self.pages.append(('zheshang', detail))
            elif item is self.outer:
                self.pages.clear()
            else:
                self.fail("unexpected control")
        reader.invoke = Mock(side_effect=navigate)

    def test_verified_bank_detail_and_only_the_outer_back_control(self):
        url = 'https://dingpan.jd.com/fg/revision/hold-detail/?productSku=1961543816'
        self.assertTrue(product_matches(url, 'zheshang', HOLDINGS_PATH))
        self.assertFalse(product_matches(url, 'minsheng', HOLDINGS_PATH))
        self.assertEqual(self.reader.refresh_holdings('zheshang'), 100.0008)
        self.assertEqual([c.args[0] for c in self.reader.invoke.call_args_list], [self.entry, self.outer])
        self.assertFalse(self.pages)

    def test_leftover_detail_is_closed_before_fresh_zero_read(self):
        self.reader.invoke(self.entry)
        with self.assertRaises(ValueError):
            self.reader.landing_page('zheshang')
        self.detail[1] = '0.0000'
        self.assertEqual(self.reader.refresh_holdings('zheshang'), 0)
        self.assertFalse(self.pages)
        self.assertEqual(self.reader.invoke.call_count, 4)

    def test_unreadable_detail_returns_home_and_does_not_use_old_total(self):
        for labels in (['浙商持仓克重', '--'], ['民生持仓克重', '100'],
                       ['浙商持仓克重', '1', '浙商持仓克重', '2']):
            self.detail = labels
            with self.assertRaises(ValueError):
                self.reader.refresh_holdings('zheshang')
            self.assertFalse(self.pages)

    def test_wrong_product_or_ambiguous_back_never_clicks_random_controls(self):
        self.pages.append(('minsheng', object()))
        with self.assertRaises(ValueError):
            self.reader.refresh_holdings('zheshang')
        self.reader.invoke.assert_not_called()
        self.pages.clear()
        self.buttons.append(self.outer)
        with self.assertRaises(ValueError):
            self.reader.refresh_holdings('zheshang')
        self.reader.invoke.assert_called_once_with(self.entry)

    def test_stuck_navigation_does_not_accept_underlying_home(self):
        self.reader.invoke(self.entry)
        self.reader.invoke.side_effect = None
        with self.assertRaisesRegex(ValueError, '未退出'):
            self.reader.refresh_holdings('zheshang')
        self.assertEqual(self.reader.invoke.call_count, 2)

    def test_unknown_overlay_or_unrelated_detail_link_blocks_navigation(self):
        self.reader.dialogs.return_value = [object()]
        with self.assertRaises(ValueError):
            self.reader.refresh_holdings('zheshang')
        self.reader.dialogs.return_value = []
        self.home.insert(2, '其他业务')
        with self.assertRaises(ValueError):
            self.reader.refresh_holdings('zheshang')
        self.reader.invoke.assert_not_called()

    def test_ignored_invoke_relocates_verified_entry_before_click(self):
        navigate = self.reader.invoke.side_effect
        self.reader.invoke.side_effect = lambda item: None if item is self.entry else navigate(item)
        with patch('monitor.jd_desktop_input.click_element',
                   side_effect=lambda reader, window, entry: navigate(entry) or True) as click:
            self.assertEqual(self.reader.refresh_holdings('zheshang'), 100.0008)
            click.assert_called_once()
        self.assertFalse(self.pages)


class HoldingSyncTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.store = Store(Path(root) / 'monitor.db')
        self.addCleanup(self.store.conn.close)
        ensure_schema(self.store.conn)
        set_enabled_banks(self.store.conn, ['zheshang'])
        self.reader = Mock()
        self.reader.refresh_holdings.return_value = 0.0008
        self.reader.read.side_effect = lambda banks, at: self.home('0.0008', at)
        self.enterContext(patch('monitor.jd_desktop.time.sleep'))
        self.assertEqual(sync_desktop(self.store, self.reader), 'completed')
        self.reader.reset_mock()

    @staticmethod
    def home(grams, at):
        return {'zheshang': parse_product(['持仓克重', grams, '浙商实时金价(元/克)', '788'],
                                          'zheshang', at)}

    def account(self):
        return accounts(self.store.conn, include_advice=False)[0]

    def test_stale_home_after_fill_retries_only_home_and_collects_panels_once(self):
        at = datetime.now(timezone.utc).isoformat()
        self.reader.refresh_holdings.return_value = 100.0008
        sequence = iter(['0.0008', '100.0008', '100.0008'])
        self.reader.read.side_effect = lambda banks, stamp: self.home(next(sequence), stamp)
        self.reader.refresh_panels.return_value = {'cash': (1000, at), 'orders': at}
        self.assertEqual(sync_desktop(self.store, self.reader), 'completed')
        self.assertEqual([call[0] for call in self.reader.mock_calls],
                         ['return_from_orders', 'refresh_holdings', 'read', 'read', 'refresh_panels', 'read'])
        account = self.account()
        self.assertEqual(account['total_grams'], 100.0008)
        self.assertEqual(account['cash_cny'], 1000)
        self.assertEqual(account['pending_order_count'], 0)

    def test_stale_home_or_failed_detail_never_advances_snapshot(self):
        previous = self.account()['fetched_at']
        self.reader.refresh_holdings.return_value = 100.0008
        with self.assertLogs('monitor.jd_desktop', level='WARNING'):
            self.assertEqual(sync_desktop(self.store, self.reader, refresh_panels=True), 'unavailable')
            self.assertEqual(self.reader.read.call_count, 3)
            self.reader.refresh_holdings.side_effect = ValueError('unverified')
            self.assertEqual(sync_desktop(self.store, self.reader), 'unavailable')
        self.assertEqual(self.account()['fetched_at'], previous)
        self.assertFalse(self.account()['connected'])
        self.reader.refresh_panels.assert_not_called()

    def test_unchanged_holdings_do_not_collect_supplemental_panels(self):
        self.assertEqual(sync_desktop(self.store, self.reader), 'completed')
        self.reader.refresh_holdings.assert_called_once_with('zheshang')
        self.reader.refresh_panels.assert_not_called()

    def test_exit_to_zero_refreshes_panels_then_queues_one_account_review(self):
        from monitor.ai_events import read
        from monitor.jd_live_advice import save
        from monitor.jd_live_readonly import model_input
        from monitor.jd_live_sync import review_after_sync

        conn = self.store.conn
        self.store.set_state('ai_status:codex', {'available': True})
        advice = {'action': 'hold', 'reason': 'test', 'risk_note': 'test'}
        save(conn, 'codex', 1, {'zheshang': advice}, model_input(conn))
        conn.commit()
        self.reader.refresh_holdings.return_value = 0
        self.reader.read.side_effect = lambda banks, stamp: self.home('0.0000', stamp)
        at = datetime.now(timezone.utc).isoformat()
        self.reader.refresh_panels.return_value = {'cash': (1000, at), 'orders': at}
        with patch('monitor.trading_hours.trading_session', return_value={'is_open': True}):
            for _ in range(2):
                self.assertEqual(sync_desktop(self.store, self.reader), 'completed')
                review_after_sync(self.store)
        self.reader.refresh_panels.assert_called_once_with('zheshang')
        self.assertEqual(self.account()['total_grams'], 0)
        events = [e for e in read(conn, 'codex')['pending'] if e['id'].startswith('live-account:')]
        self.assertEqual(len(events), 1)
        self.assertIn('total_grams', events[0]['data']['changes'])


if __name__ == '__main__':
    unittest.main()
