import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from monitor.jd_desktop import (
    CASH_SOURCE, SELL_COUPON_POPUP, SW_SHOWNOACTIVATE, DesktopReader, buy_gram_rule, empty_waiting_orders,
    parse_cash_panel, parse_product,
    process_review, request_review, review_state, sync_desktop, write_review,
)
from monitor.jd_live_readonly import accounts, ensure_schema, model_input, record_success, set_enabled_banks
from monitor.jd_desktop_prefill import arm, poll, trade_plan
from monitor.store import Store


class TransientDesktopRead(Exception):
    pass


class DesktopSnapshotTests(unittest.TestCase):
    def test_minimized_window_is_restored_before_reading_the_fresh_product_tree(self):
        window = SimpleNamespace(CurrentNativeWindowHandle=100)
        refreshed_window = object()
        hidden = Mock(CurrentIsOffscreen=True)
        visible = Mock(CurrentIsOffscreen=False)
        for page in (hidden, visible):
            page.GetCurrentPropertyValue.return_value = (
                "https://dingpan.jd.com/finance-gold/gold-standard/home/?productSku=1961543816")
        reader = object.__new__(DesktopReader)
        reader.user32, reader.uia, reader.client = Mock(), Mock(), Mock()
        reader.windows = Mock(return_value=[window])
        reader.user32.IsIconic.side_effect = [True, True, False, False]
        reader.user32.ShowWindowAsync.return_value = True
        reader.client.ElementFromHandle.return_value = refreshed_window
        reader.elements = Mock(side_effect=[[hidden], [visible]])

        with patch("monitor.jd_desktop.time.sleep"):
            self.assertIs(reader.product_page("zheshang"), visible)

        reader.user32.ShowWindowAsync.assert_called_once_with(100, SW_SHOWNOACTIVATE)
        self.assertEqual(reader.client.ElementFromHandle.call_count, 2)
        self.assertTrue(all(call.args[0] is refreshed_window for call in reader.elements.call_args_list))

    def test_visible_window_does_not_receive_a_restore_request(self):
        window = SimpleNamespace(CurrentNativeWindowHandle=200)
        reader = object.__new__(DesktopReader)
        reader.user32, reader.uia, reader.client = Mock(), Mock(), Mock()
        reader.windows = Mock(return_value=[window])
        reader.user32.IsIconic.return_value = False
        reader.visible_products = Mock(return_value=[("zheshang", object())])
        self.assertEqual(len(list(reader.products(("zheshang",)))), 1)
        reader.user32.ShowWindowAsync.assert_not_called()
        reader.client.ElementFromHandle.assert_not_called()

    def test_buy_weight_rule_requires_an_exact_positive_minimum_and_step(self):
        self.assertEqual(buy_gram_rule(["1.1克起购，0.01克递增"]), (Decimal("1.1"), Decimal("0.01")))
        self.assertIsNone(buy_gram_rule(["1克起购，0克递增"]))
        self.assertIsNone(buy_gram_rule(None))

    def test_zero_balance_requires_bank_and_gold_electronic_account(self):
        labels = ["买入金额", "付款账户", "浙商银行", "(余额", "¥0.00", ")", "买金专户，交易无限额", "立即买入"]
        self.assertEqual(parse_cash_panel(labels, "zheshang"), 0)
        self.assertEqual(parse_cash_panel(["买入克重", *labels[1:]], "zheshang"), 0)
        self.assertIsNone(parse_cash_panel(labels, "minsheng"))
        labels[-2] = "绑定银行卡"
        self.assertIsNone(parse_cash_panel(labels, "zheshang"))

    def test_orders_ending_or_loading_does_not_count_as_empty(self):
        labels = ["限价买入", "限价卖出", "止盈止损", "等待中",
                  "还没有限价订单哦", "查看交易单历史记录"]
        self.assertTrue(empty_waiting_orders(labels))
        self.assertFalse(empty_waiting_orders(labels[:-2] + ["加载中"]))
        self.assertFalse(empty_waiting_orders(labels + ["撤销"]))

    def test_passive_poll_preserves_component_timestamp_but_not_web_data(self):
        with TemporaryDirectory() as root:
            store = Store(Path(root) / "monitor.db")
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ["zheshang"])
                reader = Mock()
                grams = "1.0023"
                reader.read.side_effect = lambda banks, at: {
                    "zheshang": parse_product(
                        ["持仓克重", grams, "成本均价(元/克)", "600", "浙商实时金价(元/克)", "610"],
                        "zheshang", at,
                    ),
                }
                captured = datetime.now(timezone.utc).isoformat()
                buy_rule={"minimum_grams": 1.1, "step_grams": .01}
                reader.refresh_panels.return_value = {"cash": (0.0, captured), "orders": captured,
                                                     "buy_gram_rule": (buy_rule, captured)}
                self.assertEqual(sync_desktop(store, reader, refresh_panels=True), "completed")
                sync_desktop(store, reader)
                row = accounts(store.conn, include_advice=False)[0]
                self.assertEqual(row["component_times"]["cash_balance"], captured)
                self.assertEqual(row["component_times"]["buy_gram_rule"], captured)
                account=model_input(store.conn)["accounts"]["zheshang"]
                self.assertEqual(account["minimum_buy_grams"], 1.1)
                self.assertEqual(account["buy_gram_rule"], buy_rule)
                self.assertEqual(row["cash_source"], CASH_SOURCE)
                self.assertTrue(row["pending_orders"]["complete"])
                self.assertEqual(row["quote"], {
                    "buy_price_cny": 610, "sell_price_cny": 610,
                    "quoted_at": row["fetched_at"], "time_basis": "desktop_observation", "status": "fresh",
                })
                self.assertEqual(row["display_price"]["price_cny"], 610)
                grams = "2.0023"
                sync_desktop(store, reader)
                after_fill = accounts(store.conn, include_advice=False)[0]
                self.assertIsNone(after_fill.get("cash_cny"))
                self.assertEqual(after_fill["buy_gram_rule"], buy_rule)
                expired_rule_at = datetime.fromisoformat(captured) + timedelta(seconds=901)
                expired = accounts(store.conn, expired_rule_at, include_advice=False)[0]
                self.assertNotIn("buy_gram_rule", expired)
                record_success(store.conn, "zheshang", {"cash_cny": 1000, "cash_source": "jd_electronic_account_api"})
                sync_desktop(store, reader)
                row = accounts(store.conn, include_advice=False)[0]
                self.assertIsNone(row.get("cash_cny"))
                self.assertNotIn("minimum_buy_grams",row)
            finally:
                store.conn.close()

    def test_common_desktop_quote_enters_the_bank_tape_and_expires(self):
        from monitor.jd_live_sync import review_after_sync

        observed = datetime(2026, 11, 24, 6, tzinfo=timezone.utc)
        labels = ["持仓克重", "10", "浙商实时金价(元/克)", "780.50"]
        with TemporaryDirectory() as root:
            store = Store(Path(root) / "monitor.db")
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ["zheshang"])
                reader = Mock()
                reader.read.return_value = {"zheshang": parse_product(labels, "zheshang", observed.isoformat())}
                with patch("monitor.jd_desktop.datetime", wraps=datetime) as desktop_clock:
                    desktop_clock.now.return_value = observed
                    self.assertEqual(sync_desktop(store, reader), "completed")
                review_after_sync(store, observed)
                row = store.conn.execute(
                    "SELECT buy_price_cny,sell_price_cny FROM jd_live_quote_samples WHERE bank='zheshang'"
                ).fetchone()
                self.assertEqual(tuple(row), (780.50, 780.50))
                source = model_input(store.conn, observed)["accounts"]["zheshang"]
                self.assertEqual(source["quote"]["status"], "fresh")
                self.assertEqual(source["component_times"]["quote"], observed.isoformat())
                self.assertAlmostEqual(source["new_buy_break_even_sell_cny"], 783.63)
                later = accounts(store.conn, observed + timedelta(seconds=181), include_advice=False)[0]
                self.assertEqual(later["quote"]["status"], "historical")
            finally:
                store.conn.close()

    def test_core_read_retries_a_transient_error_and_an_empty_document(self):
        with TemporaryDirectory() as root:
            store = Store(Path(root) / "monitor.db")
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ["zheshang"])
                reader = Mock()
                reader.read.side_effect = [
                    TransientDesktopRead(), {},
                    {"zheshang": parse_product(["持仓克重", "3", "浙商实时金价(元/克)", "780"],
                                              "zheshang", datetime.now(timezone.utc).isoformat())},
                ]
                with patch("monitor.jd_desktop.UI_READ_ERRORS", (TransientDesktopRead,)), \
                        patch("monitor.jd_desktop.time.sleep") as sleep, \
                        self.assertLogs("monitor.jd_desktop", level="WARNING"):
                    self.assertEqual(sync_desktop(store, reader), "completed")
                self.assertEqual(reader.read.call_count, 3)
                self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
                self.assertEqual(accounts(store.conn, include_advice=False)[0]["quote"]["status"], "fresh")
            finally:
                store.conn.close()

    def test_full_refresh_rereads_core_after_a_hidden_product_page_is_uncovered(self):
        with TemporaryDirectory() as root:
            store = Store(Path(root) / "monitor.db")
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ["zheshang"])
                reader = Mock()
                now = datetime.now(timezone.utc).isoformat()
                result = {"zheshang": parse_product(
                    ["持仓克重", "3", "浙商实时金价(元/克)", "780"], "zheshang", now)}
                reader.read.side_effect = [{}, {}, {}, result]
                reader.refresh_panels.return_value = {"cash": (0, now), "orders": now}
                with patch("monitor.jd_desktop.time.sleep"):
                    self.assertEqual(sync_desktop(store, reader, refresh_panels=True), "completed")
                self.assertEqual([call[0] for call in reader.mock_calls],
                                 ["read", "read", "read", "refresh_panels", "read"])
                account = accounts(store.conn, include_advice=False)[0]
                self.assertEqual(account["quote"]["status"], "fresh")
                self.assertTrue(account["pending_orders"]["complete"])
            finally:
                store.conn.close()

    def test_missing_display_quote_and_bank_fee_override(self):
        at = datetime.now(timezone.utc).isoformat()
        labels = ["持仓克重", "10", "民生实时金价(元/克)", "780"]
        self.assertIsNone(parse_product(labels, "zheshang", at)["quote"])
        env = {"GOLD_JD_DESKTOP_MINSHENG_SELL_FEE_RATE": "0.0035"}
        with patch.dict(os.environ, env):
            row = parse_product(labels, "minsheng", at)
        self.assertEqual(row["quote"]["sell_price_cny"], 780)
        self.assertEqual(row["sell_fee_rate"], 0.0035)


class DesktopReviewTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(Path(root.name) / "monitor.db")
        self.conn = self.store.conn
        self.addCleanup(self.conn.close)
        ensure_schema(self.conn)
        set_enabled_banks(self.conn, ["zheshang"])

    def test_returns_from_the_verified_orders_page_to_the_product(self):
        from monitor.jd_desktop import ORDER_TABS, ORDERS_PATH

        reader = Mock()
        bank, page = "zheshang", object()
        reader.products.side_effect = [[(bank, page)], [], [(bank, object())]]
        reader.labels.return_value = list(ORDER_TABS.values()) + ["预约买入"]
        reader.dialogs.return_value = []

        DesktopReader.return_from_orders(reader, bank)

        reader.close_orders_panel.assert_called_once_with(bank)
        self.assertEqual(reader.products.call_args_list[0].args, ((bank,), ORDERS_PATH))
        self.assertEqual(reader.products.call_args_list[-1].args, ((bank,),))

    def test_does_not_close_an_orders_page_with_a_confirmation_dialog(self):
        from monitor.jd_desktop import ORDER_TABS

        reader = Mock()
        reader.products.return_value = [("zheshang", object())]
        reader.labels.return_value = list(ORDER_TABS.values())
        reader.dialogs.return_value = [object()]

        with self.assertRaises(ValueError):
            DesktopReader.return_from_orders(reader, "zheshang")
        reader.close_orders_panel.assert_not_called()

    def test_refresh_reads_and_closes_an_existing_buy_panel_before_reading_orders(self):
        reader = Mock()
        reader.market_panel_visible.side_effect = [True, True, False]
        reader.read.return_value = {"zheshang": {"cash_cny": 0, "component_times": {"cash_balance": "observed"}}}
        reader.products.side_effect = [[], [object()]]
        reader.read_empty_orders.return_value = True

        refreshed = DesktopReader.refresh_panels(reader, "zheshang")

        self.assertEqual(refreshed["cash"], (0, "observed"))
        self.assertIn("orders", refreshed)
        reader.open_buy_panel.assert_not_called()
        reader.select_buy_weight.assert_not_called()
        self.assertEqual([call[0] for call in reader.mock_calls if call[0] in {
            "close_buy_panel", "open_orders_panel", "open_waiting_orders", "close_orders_panel",
        }], ["close_buy_panel", "open_orders_panel", "open_waiting_orders", "close_orders_panel"])

    def test_refresh_leaves_an_unrecognized_modal_alone(self):
        reader = Mock()
        reader.market_panel_visible.return_value = False
        reader.products.return_value = []
        reader.open_buy_panel.side_effect = ValueError("A dialog is already open")
        reader.open_orders_panel.side_effect = ValueError("A dialog is already open")

        self.assertEqual(DesktopReader.refresh_panels(reader, "zheshang"), {})
        reader.close_buy_panel.assert_not_called()
        reader.close_orders_panel.assert_not_called()

    def test_transient_orders_error_rechecks_the_open_page_before_invoking_again(self):
        reader = Mock()
        reader.market_panel_visible.side_effect = [True, True, False]
        reader.read.return_value = {"zheshang": {"cash_cny": 0, "component_times": {"cash_balance": "captured"}}}
        reader.open_orders_panel.side_effect = TransientDesktopRead()
        reader.products.side_effect = [[], [object()], [object()]]
        reader.read_empty_orders.return_value = True

        with patch("monitor.jd_desktop.UI_READ_ERRORS", (TransientDesktopRead,)), \
                patch("monitor.jd_desktop.time.sleep") as sleep, \
                self.assertLogs("monitor.jd_desktop", level="WARNING"):
            refreshed = DesktopReader.refresh_panels(reader, "zheshang")

        self.assertEqual(refreshed["cash"], (0, "captured"))
        self.assertIn("orders", refreshed)
        sleep.assert_called_once_with(1)
        reader.open_orders_panel.assert_called_once_with("zheshang")
        reader.close_orders_panel.assert_called_once_with("zheshang")

    def test_exhausted_cash_retries_still_return_the_independently_read_orders(self):
        reader = Mock()
        reader.market_panel_visible.side_effect = TransientDesktopRead()
        reader.products.side_effect = [[], [object()]]
        reader.read_empty_orders.return_value = True

        with patch("monitor.jd_desktop.UI_READ_ERRORS", (TransientDesktopRead,)), \
                patch("monitor.jd_desktop.time.sleep") as sleep, \
                self.assertLogs("monitor.jd_desktop", level="WARNING"):
            refreshed = DesktopReader.refresh_panels(reader, "zheshang")

        self.assertEqual(list(refreshed), ["orders"])
        self.assertEqual(reader.market_panel_visible.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        reader.open_orders_panel.assert_called_once_with("zheshang")

    def test_refresh_leaves_an_open_orders_tab_when_return_cannot_be_verified(self):
        reader = Mock()
        reader.return_from_orders.side_effect = ValueError("A dialog is already open")
        reader.products.return_value = [object()]
        reader.read_empty_orders.return_value = True

        self.assertIn("orders", DesktopReader.refresh_panels(reader, "zheshang"))
        reader.open_orders_panel.assert_not_called()
        reader.open_waiting_orders.assert_not_called()
        reader.close_orders_panel.assert_not_called()

    def test_one_request_is_opened_once_and_only_for_an_enabled_bank(self):
        with self.assertRaises(ValueError):
            request_review(self.conn, "minsheng", "market_sell")
        with self.assertRaises(ValueError):
            request_review(self.conn, "zheshang", "submit")
        review = request_review(self.conn, "zheshang", "market_sell")
        with self.assertRaises(RuntimeError):
            request_review(self.conn, "zheshang", "limit_sell")
        reader = Mock()
        reader.open_review.return_value = "applied"
        self.assertTrue(process_review(self.conn, reader))
        self.assertFalse(process_review(self.conn, reader))
        reader.open_review.assert_called_once_with("zheshang", "market_sell")
        self.assertEqual(review_state(self.conn)["id"], review["id"])
        self.assertEqual(review_state(self.conn)["status"], "opened")
        self.assertEqual(review_state(self.conn)["coupon"], "applied")

    def test_stale_navigation_requests_expire_and_unverified_pages_are_reported(self):
        review = request_review(self.conn, "zheshang", "pending_orders")
        now = datetime.now(timezone.utc)
        with self.conn:
            write_review(self.conn, {**review, "requested_at": (now - timedelta(minutes=1)).isoformat()}, now)
        reader = Mock()
        self.assertFalse(process_review(self.conn, reader))
        self.assertEqual(review_state(self.conn)["status"], "expired")
        reader.open_review.assert_not_called()
        request_review(self.conn, "zheshang", "limit_buy")
        reader.open_review.side_effect = ValueError("form not visible")
        self.assertTrue(process_review(self.conn, reader))
        self.assertEqual(review_state(self.conn)["status"], "unverified")

    def test_sell_coupon_uses_one_verified_choice_and_checks_the_result(self):
        prefix = SELL_COUPON_POPUP
        candidate = SimpleNamespace(CurrentClassName=f"{prefix}__item")
        unused = SimpleNamespace(CurrentClassName=f"{prefix}__item {prefix}__item--selected {prefix}__unused")
        reader = object.__new__(DesktopReader)
        reader.visible_controls = Mock(return_value=[candidate, unused])
        reader.invoke = Mock()
        row = object()
        reader.sell_coupon_row = Mock(return_value=row)
        reader.labels = Mock(side_effect=lambda item: ["7折", "手续费优惠", "有效期至 2026.12.31"]
                             if item is candidate else ["优惠", "手续费7折"])
        picker = object()
        self.assertEqual(reader.apply_sell_coupon("zheshang", picker), "applied")
        reader.invoke.assert_called_once_with(candidate)
        reader.invoke.reset_mock()
        reader.visible_controls.return_value = [candidate, candidate, unused]
        self.assertEqual(reader.apply_sell_coupon("zheshang", picker), "needs_review")
        reader.invoke.assert_not_called()

    def test_auto_prefill_uses_only_current_new_immediate_advice(self):
        state = arm(self.store)
        now = datetime.now(timezone.utc)
        account = {"source": "desktop", "connected": True, "fetched_at": now.isoformat(),
                   "revision": "current", "pending_orders": {"status": "fresh", "complete": True}}
        advice = {"id": 2, "action": "buy", "action_status": "current", "validation_version": 1,
                  "snapshot_revision": "current", "expires_at": (now + timedelta(minutes=10)).isoformat(),
                  "grams": 1.0025, "price_condition": "at_or_below", "price_cny": 650}
        account["advice"] = [advice]
        reader = Mock()
        reader.prepare_market_order.return_value = {"status": "prepared"}

        def save(view, stamp, action):
            with self.conn:
                return self.conn.execute(
                    "INSERT INTO jd_live_advice(bank,analyst,view_id,created_at,expires_at,snapshot_revision,advice_json) "
                    "VALUES('zheshang','codex',?,?,?,?,?)",
                    (view, stamp, advice["expires_at"], "current", json.dumps({"action": action})),
                ).lastrowid

        save(1, (now - timedelta(minutes=5)).isoformat(), "sell")
        with patch("monitor.jd_desktop_prefill.trading_session", return_value={"is_open": True}), \
                patch("monitor.jd_desktop_prefill.accounts", return_value=[account]), \
                patch("monitor.jd_desktop_prefill.review_context_current", return_value=True):
            poll(self.store, reader, state)
            reader.prepare_market_order.assert_not_called()
            self.assertEqual(save(2, now.isoformat(), "buy"), 2)
            poll(self.store, reader, state)
            poll(self.store, reader, state)
            reader.prepare_market_order.assert_called_once_with("zheshang", {
                "action": "buy", "grams": "1.0025", "price_condition": "at_or_below", "price_cny": 650,
            })
            self.assertEqual(state["banks"]["zheshang"]["status"], "prepared")
            save(3, now.isoformat(), "hold")
            poll(self.store, reader, state)
            self.assertEqual(state["banks"]["zheshang"]["status"], "no_trade")
            self.assertEqual(reader.prepare_market_order.call_count, 1)
            self.assertEqual(trade_plan(account, {**advice, "grams": 1.00001}, now)[1], "quantity_unavailable")
            self.assertEqual(trade_plan(account, {**advice, "action_status": "review_required"}, now)[1], "advice_unavailable")

    def test_prepare_buy_writes_only_the_number_and_reads_back_each_digit(self):
        reader = object.__new__(DesktopReader)
        dialog, field = object(), object()
        reader.landing_page = Mock()
        reader.open_review = Mock(return_value="grams")
        reader.sell_coupon_picker = Mock(return_value=None)
        reader.form_price_matches = Mock(return_value=True)
        reader.gram_field = Mock(return_value=(dialog, field))
        reader.labels = Mock(side_effect=lambda value: ["1克起购，0.0001克递增"] if value is field else [
            "买入克重", "浙商实时金价(元/克)", "610", "付款账户", "浙商银行", "(余额", "¥1000",
            ")", "买金专户，交易无限额", "立即买入",
        ])
        reader.numeric_key = Mock(side_effect=lambda bank, action, character: character)
        reader.invoke = Mock()
        reader.close_market_panel = Mock()
        reader.gram_input_labels = Mock(side_effect=[["1"], ["1."], ["1.2"]])
        reader.buy_payable = Mock(return_value=Decimal("732"))
        plan = {"action": "buy", "grams": "1.2", "price_condition": "at_or_below", "price_cny": 615}
        self.assertEqual(reader.prepare_market_order("zheshang", plan), {"status": "prepared"})
        self.assertEqual([call.args[0] for call in reader.invoke.call_args_list], [field, "1", ".", "2"])
        reader.close_market_panel.assert_not_called()
