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
    def test_zheshang_home_holdings_supply_fresh_sellable_grams_including_zero(self):
        observed = datetime.now(timezone.utc).isoformat()
        for grams in ('300.0014', '0'):
            data = parse_product(['持仓克重', grams, '浙商实时金价(元/克)', '795'], 'zheshang', observed)
            self.assertEqual(data['sellable_grams'], float(grams))
            self.assertEqual(data['component_times']['sellable_grams'], observed)
            self.assertEqual(data['coverage']['sellable_grams'], 'available')
        explicit = parse_product(['持仓克重', '3', '可卖克重', '2', '冻结克重', '1'], 'zheshang', observed)
        self.assertEqual(explicit['sellable_grams'], 2)
        other_bank = parse_product(['持仓克重', '3'], 'minsheng', observed)
        self.assertIsNone(other_bank['sellable_grams'])
        with self.assertRaises(ValueError):
            parse_product(['持仓克重', '--'], 'zheshang', observed)

    def test_order_tab_uses_navigation_before_the_identically_named_monitor_type(self):
        reader = Mock()
        page = object()
        reader.products.return_value = [("zheshang", page)]
        reader.dialogs.return_value = []
        tab = Mock(CurrentIsOffscreen=False, CurrentName="止盈止损")
        selected = Mock(CurrentIsOffscreen=False, CurrentName="止盈止损")
        parent = Mock(CurrentIsEnabled=True, CurrentIsOffscreen=False)
        reader.elements.return_value = [tab, selected]
        reader.labels.side_effect = lambda scope: (
            ["限价买入", "限价卖出", "止盈止损", "等待中", "监测类型", "止盈止损"]
            if scope is page else ["止盈止损"])
        reader.client.RawViewWalker.GetParentElement.return_value = parent

        self.assertIs(DesktopReader.order_tab(reader, "zheshang", "止盈止损"), parent)
        reader.client.RawViewWalker.GetParentElement.assert_called_once_with(tab)
        parent.CurrentIsEnabled = False
        self.assertIsNone(DesktopReader.order_tab(reader, "zheshang", "止盈止损"))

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
                reader.refresh_holdings.side_effect = lambda bank: float(grams)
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
                reader.refresh_panels.return_value = {}
                sync_desktop(store, reader)
                self.assertEqual(reader.refresh_panels.call_count, 2)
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
                reader.refresh_holdings.return_value = 10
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
                reader.refresh_holdings.return_value = 3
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
                reader.refresh_holdings.return_value = 3
                reader.refresh_panels.return_value = {"cash": (0, now), "orders": now}
                with patch("monitor.jd_desktop.time.sleep"):
                    self.assertEqual(sync_desktop(store, reader, refresh_panels=True), "completed")
                self.assertEqual([call[0] for call in reader.mock_calls],
                         ["return_from_orders", "refresh_holdings", "read", "read", "read", "refresh_panels", "read"])
                account = accounts(store.conn, include_advice=False)[0]
                self.assertEqual(account["quote"]["status"], "fresh")
                self.assertTrue(account["pending_orders"]["complete"])
                self.assertEqual(account["sellable_grams"], 3)
                reader.read_sellable_grams.assert_not_called()
                reader.read_conditional_sellable_grams.assert_not_called()
            finally:
                store.conn.close()

    def test_full_refresh_with_pending_sell_keeps_home_quantity_without_opening_sell_panels(self):
        with TemporaryDirectory() as root:
            store = Store(Path(root) / 'monitor.db')
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ['zheshang'])
                reader = Mock()
                reader.refresh_holdings.side_effect = [300.0014, 250.0014]
                observed = datetime.now(timezone.utc).isoformat()
                reader.read.return_value = {'zheshang': parse_product(
                    ['持仓克重', '300.0014', '浙商实时金价(元/克)', '795'], 'zheshang', observed)}
                pending = {'complete': True, 'total_count': 1, 'records': [{
                    'order_key': 'fixture', 'action': 'sell', 'kind': 'take_profit_stop_loss',
                    'status': 'pending', 'grams': 100, 'filled_grams': None,
                    'price_cny': 800, 'loss_price_cny': 776.02,
                    'expires_at': (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}]}
                reader.refresh_panels.return_value = {'cash': (20000, observed), 'orders': observed, 'pending_orders': pending}
                self.assertEqual(sync_desktop(store, reader, refresh_panels=True), 'completed')
                account = model_input(store.conn)['accounts']['zheshang']
                self.assertEqual(account['sellable_grams'], 300.0014)
                self.assertEqual(account['pending_orders']['records'][0]['grams'], 100)
                reader.read_sellable_grams.assert_not_called()
                reader.read_conditional_sellable_grams.assert_not_called()
                # Each passive capture replaces the old sellable timestamp along with its home holding.
                later = (datetime.fromisoformat(observed) + timedelta(seconds=60)).isoformat()
                reader.read.return_value = {'zheshang': parse_product(
                    ['持仓克重', '250.0014', '浙商实时金价(元/克)', '795'], 'zheshang', later)}
                self.assertEqual(sync_desktop(store, reader), 'completed')
                data = json.loads(store.conn.execute("SELECT data_json FROM jd_live_snapshots WHERE bank='zheshang'").fetchone()[0])
                self.assertEqual(data['sellable_grams'], 250.0014)
                self.assertEqual(data['component_times']['sellable_grams'], later)
            finally:
                store.conn.close()

    def test_refresh_marks_missing_supplemental_data_partial_without_losing_quote(self):
        with TemporaryDirectory() as root:
            store = Store(Path(root) / "monitor.db")
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ["zheshang"])
                reader = Mock()
                reader.read.side_effect = lambda banks, at: {
                    "zheshang": parse_product(["持仓克重", "0", "浙商实时金价(元/克)", "765"], "zheshang", at),
                }
                reader.refresh_panels.return_value = {}
                reader.refresh_holdings.return_value = 0
                self.assertEqual(sync_desktop(store, reader, refresh_panels=True), "partial")
                account = accounts(store.conn, include_advice=False)[0]
                self.assertEqual(account["quote"]["status"], "fresh")
                self.assertIsNone(account.get("cash_cny"))
                self.assertIsNone(account.get("pending_orders"))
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
    def test_limit_sell_plan_checks_current_price_and_reserved_quantity(self):
        from monitor.jd_desktop_limit_buy import LimitBuyError, current_plan

        now = datetime.now(timezone.utc)
        order = {"kind": "limit_sell", "price_cny": 780, "grams": 2,
                 "expires_at": (now + timedelta(days=1)).isoformat()}
        account = {"bank": "zheshang", "source": "desktop", "connected": True, "fetched_at": now.isoformat(),
                   "sellable_grams": 2, "total_grams": 3,
                   "quote": {"status": "fresh", "sell_price_cny": 765},
                   "pending_orders": {"status": "fresh", "complete": True, "records": []},
                   "advice": [{"id": 83, "validation_version": 1, "lifecycle_status": "current",
                               "suggested_orders": [order]}]}
        module = "monitor.jd_desktop_limit_buy"
        with patch(module + ".accounts", return_value=[account]), patch(module + ".review_context_current", return_value=True), \
                patch(module + ".trading_session", return_value={"is_open": True}):
            plan = current_plan(self.conn, "zheshang", 83, 0, now, kind="limit_sell")
            self.assertEqual((plan["kind"], plan["price"], plan["grams"]), ("limit_sell", "780.00", "2"))
            account["pending_orders"]["records"] = [
                {"kind": "limit_sell", "action": "sell", "price_cny": 790, "grams": 1.5,
                 "status": "pending", "filled_grams": 0},
            ]
            with self.assertRaisesRegex(LimitBuyError, "卖单占用"):
                current_plan(self.conn, "zheshang", 83, 0, now, kind="limit_sell")
            account["pending_orders"]["records"] = []
            account["quote"]["sell_price_cny"] = 780
            with self.assertRaisesRegex(LimitBuyError, "已达到"):
                current_plan(self.conn, "zheshang", 83, 0, now, kind="limit_sell")

    def test_limit_sell_confirmation_never_accepts_a_buy_draft(self):
        plan = {"kind": "limit_sell", "price": "780.00", "grams": "1",
                "deadline": "2026-11-27T23:59:59+08:00"}
        reader = Mock()
        module = "monitor.jd_desktop_limit_buy"
        with patch(module + ".current_plan", return_value=plan), patch(module + ".prepare") as prepare:
            request = request_review(self.conn, "zheshang", "prepare_limit_sell", advice_id=83, order_index=0)
            self.assertTrue(process_review(self.conn, reader))
            prepare.assert_called_once_with(reader, "zheshang", plan)
            with self.assertRaisesRegex(ValueError, "草稿"):
                request_review(self.conn, "zheshang", "confirm_limit_buy", draft_id=request["id"])
            request_review(self.conn, "zheshang", "confirm_limit_sell", draft_id=request["id"])
            result = {"order_submitted": True, "returned_home": True}
            with patch(module + ".confirm", return_value=result) as confirm:
                self.assertTrue(process_review(self.conn, reader))
                self.assertEqual(confirm.call_args.args[:3], (reader, "zheshang", plan))
            self.assertTrue(review_state(self.conn)["returned_home"])

    def test_limit_sell_returns_home_with_or_without_a_pin_prompt(self):
        from monitor.jd_desktop_limit_buy import confirm

        panel, submit, final = object(), object(), object()
        module = "monitor.jd_desktop_limit_buy"
        for needs_pin in (False, True):
            with self.subTest(needs_pin=needs_pin):
                reader, claim = Mock(), Mock()
                outcome = ("payment", None) if needs_pin else ("submitted", panel)
                with patch(module + ".verify_form"), patch(module + ".retry_enabled", return_value=True), \
                        patch(module + ".appointment_button", return_value=submit) as locate, \
                        patch(module + ".confirmation_button", return_value=final), \
                        patch(module + ".confirmation_outcome", return_value=outcome), \
                        patch(module + ".enter_payment_pin", return_value=True) as payment, \
                        patch(module + ".submitted_order_panel", return_value=panel) as submitted, \
                        patch(module + ".return_after_submission", return_value=True) as navigate:
                    plan = {"kind": "limit_sell"}
                    result = confirm(reader, "zheshang", plan, claim)
                self.assertEqual(locate.call_args.args[-1], "limit_sell")
                claim.assert_called_once()
                self.assertEqual([call.args for call in reader.invoke.call_args_list], [(submit,), (final,)])
                if needs_pin:
                    payment.assert_called_once_with(reader, "zheshang")
                    submitted.assert_called_once_with(reader, "zheshang", plan)
                else:
                    payment.assert_not_called()
                    submitted.assert_not_called()
                navigate.assert_called_once_with(reader, "zheshang", panel)
                self.assertEqual(result, {"payment_pin_entered": needs_pin, "order_submitted": True, "returned_home": True})

    def test_limit_buy_confirmation_checks_terms_from_jd_dialog(self):
        from monitor.jd_desktop_limit_buy import confirmation_button

        reader = Mock()
        dialog = Mock(CurrentClassName="jdtm-popup buy-box")
        button = object()
        page = object()
        reader.products.return_value = [("zheshang", page)]
        reader.dialogs.return_value = [dialog]
        terms = ["限价买入确认", "764.50 元/克", "152,900.00 元", "200.0000 克",
                 "26年11月27日 23:59:59", "自动重试", "已开启"]
        reader.labels.side_effect = lambda scope: terms if scope is dialog else [*terms, "1克", "元/克"]
        plan = {"price": "764.50", "grams": "200", "deadline": "2026-11-27T23:59:59+08:00"}
        with patch("monitor.jd_desktop_limit_buy.invoker", return_value=button) as invite:
            self.assertIs(confirmation_button(reader, "zheshang", plan), button)
            invite.assert_called_once_with(reader, dialog, "确认下单")
            terms[3] = "20.0000 克"
            self.assertIsNone(confirmation_button(reader, "zheshang", plan))
            invite.assert_called_once()

    def test_limit_order_waits_for_dialog_before_claiming_submission(self):
        from monitor.jd_desktop_limit_buy import confirm

        reader = Mock()
        steps = []
        reader.invoke.side_effect = steps.append
        draft, final = object(), object()
        module = "monitor.jd_desktop_limit_buy"
        with (
            patch(module + ".verify_form"), patch(module + ".retry_enabled", return_value=True),
            patch(module + ".appointment_button", return_value=draft),
            patch(module + ".confirmation_button", side_effect=[None, final]),
            patch(module + ".confirmation_outcome", return_value=("submitted", object())),
            patch(module + ".return_after_submission", return_value=True), patch("monitor.jd_desktop.time.sleep"),
        ):
            result = confirm(reader, "zheshang", {"kind": "limit_buy"}, lambda: steps.append("claim"))
        self.assertEqual(steps, [draft, "claim", final])
        self.assertTrue(result["order_submitted"])

    def test_unverified_confirmation_never_claims_or_submits(self):
        from monitor.jd_desktop_limit_buy import LimitBuyError, confirm

        reader, claim = Mock(), Mock()
        draft = object()
        module = "monitor.jd_desktop_limit_buy"
        with (
            patch(module + ".verify_form"), patch(module + ".retry_enabled", return_value=True),
            patch(module + ".appointment_button", return_value=draft),
            patch(module + ".confirmation_button", return_value=None),
            patch("monitor.jd_desktop.wait_for", side_effect=lambda read, ready, **kwargs: read()),
            patch(module + ".discard_confirmation") as discard,
        ):
            with self.assertRaises(LimitBuyError):
                confirm(reader, "zheshang", {"kind": "limit_buy"}, claim)
        claim.assert_not_called()
        reader.invoke.assert_called_once_with(draft)
        discard.assert_called_once_with(reader, "zheshang", {"kind": "limit_buy"})

    def test_reservation_uses_verified_button_class_and_exact_label_on_each_side(self):
        from monitor.jd_desktop_limit_buy import appointment_button

        for kind, base, label in (("limit_buy", "buy-button-base", "预约买入"),
                                  ("limit_sell", "sell-button-base", "预约卖出")):
            with self.subTest(kind=kind):
                page = object()
                button = SimpleNamespace(CurrentClassName=base)
                disabled = SimpleNamespace(CurrentClassName=f"{base} {base}-disabled")
                other = SimpleNamespace(CurrentClassName=base)
                reader = Mock()
                reader.labels.side_effect = lambda element: [label] if element is not other else ["其他操作"]
                reader.visible_controls.return_value = [other, disabled, button]
                self.assertIs(appointment_button(reader, page, kind), button)
                reader.visible_controls.assert_called_once_with(page, base)
                reader.visible_controls.return_value = [other, disabled]
                self.assertIsNone(appointment_button(reader, page, kind))
                reader.visible_controls.return_value = [button, button]
                self.assertIsNone(appointment_button(reader, page, kind))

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
        reader.read_pending_orders.return_value = {"records": []}

        refreshed = DesktopReader.refresh_panels(reader, "zheshang")

        self.assertEqual(refreshed["cash"], (0, "observed"))
        self.assertIn("orders", refreshed)
        reader.open_buy_panel.assert_not_called()
        reader.select_buy_weight.assert_not_called()
        self.assertEqual([call[0] for call in reader.mock_calls if call[0] in {
            "close_buy_panel", "open_orders_panel", "open_waiting_orders", "return_from_orders",
        }], ["return_from_orders", "close_buy_panel", "open_orders_panel", "open_waiting_orders", "return_from_orders"])

    def test_refresh_leaves_an_unrecognized_modal_alone(self):
        reader = Mock()
        reader.market_panel_visible.return_value = False
        reader.products.return_value = []
        reader.open_buy_panel.side_effect = ValueError("A dialog is already open")
        reader.open_orders_panel.side_effect = ValueError("A dialog is already open")

        with patch("monitor.jd_desktop.time.sleep"), self.assertLogs("monitor.jd_desktop", level="WARNING"):
            self.assertEqual(DesktopReader.refresh_panels(reader, "zheshang"), {})
        reader.close_buy_panel.assert_not_called()
        reader.close_orders_panel.assert_not_called()

    def test_transient_orders_error_rechecks_the_open_page_before_invoking_again(self):
        reader = Mock()
        reader.market_panel_visible.side_effect = [True, True, False]
        reader.read.return_value = {"zheshang": {"cash_cny": 0, "component_times": {"cash_balance": "captured"}}}
        reader.open_orders_panel.side_effect = TransientDesktopRead()
        reader.products.side_effect = [[], [object()], [object()]]
        reader.read_pending_orders.return_value = {"records": []}

        with patch("monitor.jd_desktop.UI_READ_ERRORS", (TransientDesktopRead,)), \
                patch("monitor.jd_desktop.time.sleep") as sleep, \
                self.assertLogs("monitor.jd_desktop", level="WARNING"):
            refreshed = DesktopReader.refresh_panels(reader, "zheshang")

        self.assertEqual(refreshed["cash"], (0, "captured"))
        self.assertIn("orders", refreshed)
        sleep.assert_called_once_with(1)
        reader.open_orders_panel.assert_called_once_with("zheshang")
        self.assertEqual(reader.return_from_orders.call_count, 2)

    def test_temporary_missing_buy_panel_is_retried_without_reopening_visible_form(self):
        reader = Mock()
        reader.open_buy_panel.side_effect = ValueError("Cannot identify one market panel opener")
        reader.market_panel_visible.side_effect = [False, True, True, False]
        reader.read.return_value = {"zheshang": {"cash_cny": 0, "component_times": {"cash_balance": "captured"}}}
        reader.products.side_effect = [[], [object()]]
        reader.read_pending_orders.return_value = {"records": []}

        with patch("monitor.jd_desktop.time.sleep") as sleep:
            result = DesktopReader.refresh_panels(reader, "zheshang")

        sleep.assert_called_once_with(1)
        reader.open_buy_panel.assert_called_once_with("zheshang")
        reader.close_buy_panel.assert_called_once_with("zheshang")
        self.assertEqual(result["cash"], (0, "captured"))
        self.assertIn("orders", result)

    def test_exhausted_cash_retries_still_return_the_independently_read_orders(self):
        reader = Mock()
        reader.market_panel_visible.side_effect = TransientDesktopRead()
        reader.products.side_effect = [[], [object()]]
        reader.read_pending_orders.return_value = {"records": []}

        with patch("monitor.jd_desktop.UI_READ_ERRORS", (TransientDesktopRead,)), \
                patch("monitor.jd_desktop.time.sleep") as sleep, \
                self.assertLogs("monitor.jd_desktop", level="WARNING"):
            refreshed = DesktopReader.refresh_panels(reader, "zheshang")

        self.assertEqual(set(refreshed), {"orders", "pending_orders"})
        self.assertEqual(reader.market_panel_visible.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        reader.open_orders_panel.assert_called_once_with("zheshang")

    def test_refresh_leaves_an_open_orders_tab_when_return_cannot_be_verified(self):
        reader = Mock()
        reader.return_from_orders.side_effect = ValueError("A dialog is already open")
        reader.products.return_value = [object()]
        reader.read_pending_orders.return_value = {"records": []}

        with patch("monitor.jd_desktop.time.sleep"), self.assertLogs("monitor.jd_desktop", level="WARNING"):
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

    def test_limit_buy_confirmation_claim_is_single_use_even_when_click_result_is_unknown(self):
        plan = {"price": "600.00", "grams": "1", "deadline": "2026-11-27T23:59:59+08:00", "stop": 500}
        reader = Mock()
        module = "monitor.jd_desktop_limit_buy"
        with patch(module + ".current_plan", return_value=plan), patch(module + ".prepare") as prepare:
            request = request_review(self.conn, "zheshang", "prepare_limit_buy", advice_id=83, order_index=0)
            self.assertTrue(process_review(self.conn, reader))
            self.assertEqual(review_state(self.conn)["status"], "prepared")
            prepare.assert_called_once_with(reader, "zheshang", plan)
            request_review(self.conn, "zheshang", "confirm_limit_buy", draft_id=request["id"])

            def click(_, bank, prepared, claim):
                self.assertEqual((bank, prepared), ("zheshang", plan))
                claim()
                raise OSError("unknown response")

            with patch(module + ".confirm", side_effect=click) as confirm:
                self.assertTrue(process_review(self.conn, reader))
                self.assertEqual(review_state(self.conn)["status"], "confirmation_requested")
                self.assertFalse(process_review(self.conn, reader))
                confirm.assert_called_once()
            with self.assertRaisesRegex(ValueError, "已发送过预约确认"):
                request_review(self.conn, "zheshang", "prepare_limit_buy", advice_id=83, order_index=0)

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
