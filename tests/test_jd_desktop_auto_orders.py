import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from monitor import jd_desktop_auto_orders as auto
from monitor import jd_desktop_cancel as cancellation
from monitor.ai_events import read as read_events
from monitor.jd_desktop import parse_product, process_review, review_state
from monitor.jd_desktop_limit_buy import OrderCapacityError, one_day_deadline, order_terms_match, verify_form
from monitor.jd_live_advice import save
from monitor.jd_live_readonly import ensure_schema, model_input, record_success, set_enabled_banks
from monitor.store import Store

TABS = ["限价买入", "限价卖出", "止盈止损"]
HEADERS = ["类型/时间", "金额/克重", "预约金价/状态"]
ROW = ["限价卖出", "26-11-27 23:59", "0.08元", "0.0001克", "≥ 800.00元/克", "等待中", "撤销"]
HISTORY = ["查看交易单历史记录"]
WAITING = [*TABS, "等待中(1)", *HEADERS, *ROW, *HISTORY]
BANK = "zheshang"


class DesktopAutoOrdersTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Store(Path(work.name) / "monitor.db")
        self.conn = self.store.conn
        self.addCleanup(self.conn.close)
        ensure_schema(self.conn)
        set_enabled_banks(self.conn, [BANK])
        self.plan = cancellation.pending_orders(WAITING, BANK)["records"][0]

    def advice(self, data, created_at):
        with self.conn:
            return self.conn.execute(
                "INSERT INTO jd_live_advice(bank,analyst,view_id,created_at,snapshot_revision,advice_json) "
                "VALUES(?, 'codex', ?, ?, 'r1', ?) RETURNING id",
                (BANK, created_at.isoformat(), created_at.isoformat(), json.dumps(data)),
            ).fetchone()[0]

    def test_requires_complete_unique_pending_rows(self):
        self.assertEqual(self.plan["price_cny"], 800)
        self.assertEqual(self.plan["grams"], 0.0001)
        self.assertIsNone(cancellation.pending_orders(WAITING[:3] + ["等待中(2)"] + WAITING[4:], BANK))
        self.assertIsNone(cancellation.pending_orders(
            [*TABS, "等待中(2)", *HEADERS, *ROW, *ROW, *HISTORY], BANK))
        self.assertNotEqual(self.plan["order_key"], cancellation.pending_orders(WAITING, "minsheng")["records"][0]["order_key"])
        discounted = ["止损卖出", ROW[1], "153382.00元", "200.0000克", "8.5折", "≤ 766.91元/克", "等待中", "撤销"]
        parsed = cancellation.pending_orders([*TABS, "等待中(1)", *HEADERS, *discounted, *HISTORY], BANK)
        self.assertEqual((parsed["records"][0]["kind"], parsed["records"][0]["grams"]), ("stop_loss", 200))
        self.assertEqual(cancellation.pending_rows([*TABS, "等待中(1)", *HEADERS, *discounted, *HISTORY], BANK)[0][1], discounted)

    def test_clicks_only_unique_matching_row_and_observes_it_has_left_pending(self):
        reader = Mock()
        page, button = object(), object()
        reader.products.return_value = []
        reader.waiting_page.return_value = page
        reader.labels.return_value = WAITING
        reader.read_pending_orders.return_value = {"records": []}
        claim = Mock()
        with patch.object(cancellation, "row_cancel_button", return_value=button) as lookup:
            result = cancellation.cancel(reader, BANK, self.plan, claim)
            lookup.assert_called_once_with(reader, page, ROW)
            claim.assert_not_called()
            reader.invoke.assert_called_once_with(button)
            self.assertTrue(result["order_removed_from_pending"])
        reader.invoke.reset_mock()
        broken = {**self.plan, "price_cny": 799}
        with patch.object(cancellation, "wait_for", side_effect=lambda read, _: read()):
            with self.assertRaisesRegex(ValueError, "找不到唯一"):
                cancellation.cancel(reader, BANK, broken, claim)
        reader.invoke.assert_not_called()

    def test_clicks_the_cancellation_confirmation_only_once(self):
        reader = Mock()
        reader.products.return_value = []
        reader.labels.return_value = WAITING
        reader.read_pending_orders.side_effect = [None, None, {"records": []}]
        row_button, confirm_button = object(), object()
        steps = []
        reader.invoke.side_effect = steps.append
        with (
            patch.object(cancellation, "row_cancel_button", return_value=row_button),
            patch.object(cancellation, "cancellation_confirmation", side_effect=[None, confirm_button]),
            patch("monitor.jd_desktop.time.sleep"),
        ):
            result = cancellation.cancel(reader, BANK, self.plan, lambda: steps.append("claim"))
        self.assertEqual(steps, [row_button, "claim", confirm_button])
        self.assertTrue(result["order_removed_from_pending"])

    def test_unverified_cancellation_dialog_never_claims_or_confirms(self):
        reader, claim = Mock(), Mock()
        reader.products.return_value = []
        reader.labels.return_value = WAITING
        reader.read_pending_orders.return_value = None
        row_button = object()
        with (
            patch.object(cancellation, "row_cancel_button", return_value=row_button),
            patch.object(cancellation, "wait_for", side_effect=lambda read, ready, **kwargs: read()),
        ):
            with self.assertRaisesRegex(ValueError, "尚未点击确认撤销"):
                cancellation.cancel(reader, BANK, self.plan, claim)
        claim.assert_not_called()
        reader.invoke.assert_called_once_with(row_button)

    def test_payment_is_entered_only_after_cancel_dialog_confirmation(self):
        reader = Mock()
        reader.products.return_value = []
        reader.read_pending_orders.side_effect = [None, None, {"records": []}]
        confirm_button = object()
        with patch.object(cancellation, "cancellation_confirmation", return_value=confirm_button), \
                patch.object(cancellation, "cancellation_payment", return_value=True) as payment, \
                patch("monitor.jd_desktop_limit_buy.enter_payment_pin", return_value=True) as enter:
            result = cancellation.finish_cancel(reader, BANK, self.plan)
        reader.invoke.assert_called_once_with(confirm_button)
        payment.assert_called_once_with(reader, BANK, self.plan)
        enter.assert_called_once_with(reader, BANK)
        self.assertTrue(result["payment_pin_entered"])
        self.assertTrue(result["order_removed_from_pending"])

    def test_closes_success_before_returning_to_the_product_home(self):
        reader = Mock()
        close_button = object()
        reader.read_pending_orders.side_effect = [None, {"records": []}]
        with patch.object(cancellation, "cancellation_success", return_value=close_button):
            result = cancellation.finish_cancel(reader, BANK, self.plan, confirmation_sent=True)
        self.assertTrue(result["returned_home"])
        calls = [call[0] for call in reader.mock_calls if call[0] in ("invoke", "return_from_orders")]
        self.assertEqual(calls, ["invoke", "return_from_orders"])

    def test_buy_cancel_success_accepts_funds_message_only_after_order_disappears(self):
        canceled = ["限价买入", ROW[1], "193750.00元", "250.0000克", "≤ 775.00元/克", "等待中", "撤销"]
        remaining = ["限价买入", ROW[1], "229200.00元", "300.0000克", "≤ 764.00元/克", "等待中", "撤销"]
        both = [*TABS, "等待中(2)", *HEADERS, *canceled, *remaining, *HISTORY]
        plan = cancellation.pending_orders(both, BANK)["records"][0]
        popup = ["限价买入订单撤销成功", "资金留在浙商买金专户，可前往账户管理查看"]
        dialog = Mock(CurrentClassName="jdtm-popup cancel-success-popup")
        page, close = object(), object()
        reader = Mock()
        reader.products.return_value = [(BANK, page)]
        reader.dialogs.return_value = [dialog]
        reader.visible_controls.return_value = [close]
        page_labels = [*TABS, "等待中(1)", *HEADERS, *remaining, *HISTORY, *popup]
        reader.labels.side_effect = lambda scope: popup if scope is dialog else page_labels

        self.assertIs(cancellation.cancellation_success(reader, BANK, plan), close)
        page_labels = [*both, *popup]
        self.assertIsNone(cancellation.cancellation_success(reader, BANK, plan))

    def test_reconciliation_requires_an_observation_newer_than_the_click(self):
        now = datetime.now(timezone.utc)
        request = {"id": "once", "bank": BANK, "action": "cancel_limit_order", "plan": self.plan}
        with self.conn:
            auto.record_mutation(self.conn, request, now)
        account = {"pending_orders": {"status": "fresh", "complete": True, "records": []},
                   "component_times": {"pending_orders": now.isoformat()}}
        with patch.object(auto, "accounts", return_value=[account]):
            self.assertFalse(auto.reconcile(self.store, BANK, now))
            next_read = now + timedelta(seconds=1)
            account["component_times"]["pending_orders"] = next_read.isoformat()
            self.assertTrue(auto.reconcile(self.store, BANK, next_read))
        self.assertEqual(self.store.get_state(auto.MUTATION_PREFIX + BANK)["verified_at"], next_read.isoformat())

    def test_unconfirmed_order_uses_a_fresh_complete_observation_before_expiry(self):
        now = datetime.now(timezone.utc)
        request = {"id": "unknown", "bank": BANK, "action": "execute_limit_buy",
                   "plan": {"kind": "limit_buy", "price": "781.40", "grams": "100",
                            "deadline": one_day_deadline(now).isoformat()}}
        claimed_at = now - timedelta(minutes=2)
        with self.conn:
            auto.record_mutation(self.conn, request, claimed_at)
        pending = {"status": "fresh", "complete": True, "records": []}
        times = {"pending_orders": claimed_at.isoformat()}
        account = {"pending_orders": pending, "component_times": times}
        with patch.object(auto, "accounts", return_value=[account]):
            self.assertFalse(auto.reconcile(self.store, BANK, now))
            times["pending_orders"] = now.isoformat()
            pending["complete"] = False
            self.assertFalse(auto.reconcile(self.store, BANK, now))
            pending["complete"], pending["status"] = True, "stale"
            self.assertFalse(auto.reconcile(self.store, BANK, now))
            pending["status"] = "fresh"
            self.assertTrue(auto.reconcile(self.store, BANK, now))
        mutation = self.store.get_state(auto.MUTATION_PREFIX + BANK)
        self.assertEqual(mutation["verification_result"], "absent_from_waiting_list")
        self.assertEqual(mutation["verified_at"], now.isoformat())

    def test_cancel_still_present_uses_fresh_observation_and_requires_new_analysis_before_retry(self):
        now = datetime.now(timezone.utc)
        requested = now - timedelta(seconds=10)
        request = {'id': 'uncertain-cancel', 'bank': BANK, 'action': 'cancel_limit_order', 'plan': self.plan}
        old_advice = self.advice({'action': 'hold'}, requested)
        from monitor.jd_desktop import write_review
        with self.conn:
            write_review(self.conn, {'plan': self.plan, 'request_id': request['id']}, requested,
                         cancellation.claim_key(BANK, self.plan))
            auto.record_mutation(self.conn, request, requested)
        account = {'pending_orders': {'status': 'fresh', 'complete': True, 'records': [self.plan]},
                   'component_times': {'pending_orders': now.isoformat()}}
        with patch.object(auto, 'accounts', return_value=[account]):
            self.assertTrue(auto.reconcile(self.store, BANK, now))
        self.assertEqual(self.store.get_state(auto.MUTATION_PREFIX+BANK)['verification_result'],
                         'still_in_waiting_list')
        self.assertTrue(cancellation.claim_blocks(self.conn, BANK, self.plan, old_advice))
        data = {'action': 'hold', 'order_management': [{'action': 'cancel'}],
                'input_data_status': {'orders': 'fresh', 'orders_complete': True, 'orders_at': now.isoformat()}}
        fresh_advice = self.advice(data, now+timedelta(seconds=1))
        self.assertFalse(cancellation.claim_blocks(self.conn, BANK, self.plan, fresh_advice))
        with patch.object(auto, 'cancellation_plan', return_value=self.plan), patch.object(auto, 'payment_pin', return_value=True):
            self.assertEqual(auto.select_plan(self.conn, BANK, fresh_advice, data, now)[0][0], 'cancel_limit_order')
        stale_input = {**data, 'input_data_status': {**data['input_data_status'], 'orders_at': requested.isoformat()}}
        latest = self.advice(stale_input, now+timedelta(seconds=2))
        self.assertTrue(cancellation.claim_blocks(self.conn, BANK, self.plan, latest))
        self.assertTrue(cancellation.claim_blocks(self.conn, BANK, self.plan, fresh_advice))

    def test_cancellation_recovery_rejects_incomplete_observations_and_unrelated_receipts(self):
        now = datetime.now(timezone.utc)
        request = {'id': 'cancel', 'bank': BANK, 'action': 'cancel_limit_order', 'plan': self.plan}
        with self.conn:
            auto.record_mutation(self.conn, request, now-timedelta(seconds=2))
        account = {'pending_orders': {'status': 'fresh', 'complete': False, 'records': [self.plan]},
                   'component_times': {'pending_orders': now.isoformat()}}
        with patch.object(auto, 'accounts', return_value=[account]):
            self.assertFalse(auto.reconcile(self.store, BANK, now))
        self.assertNotIn('verified_at', self.store.get_state(auto.MUTATION_PREFIX+BANK))
        from monitor.jd_desktop import write_review
        with self.conn:
            write_review(self.conn, {'request_id': 'different'}, now, cancellation.claim_key(BANK, self.plan))
        self.store.set_state(auto.MUTATION_PREFIX+BANK, {**request, 'verified_at': now.isoformat(),
                             'verification_result': 'still_in_waiting_list'})
        advice = self.advice({'action': 'hold'}, now+timedelta(seconds=1))
        self.assertTrue(cancellation.claim_blocks(self.conn, BANK, self.plan, advice))

    def test_resumed_automation_requires_analysis_using_the_verified_order_list(self):
        state = auto.arm(self.store)
        now = datetime.now(timezone.utc)
        verified = now - timedelta(seconds=1)
        self.store.set_state(auto.MUTATION_PREFIX + BANK, {"id": "old-order", "verified_at": verified.isoformat()})
        previous_orders = (verified - timedelta(seconds=1)).isoformat()
        orders = {"orders": "fresh", "orders_complete": True, "orders_at": previous_orders}
        data = {"action": "hold", "input_data_status": orders}
        self.advice(data, now)
        reader = Mock()
        with patch.object(auto, "select_plan", return_value=(None, "no_order")) as select:
            auto.poll(self.store, reader, state)
            auto.poll(self.store, reader, state)
            select.assert_not_called()
            self.assertEqual(state["banks"][BANK]["status"], "awaiting_fresh_analysis")
            self.assertEqual([event["id"] for event in read_events(self.conn, "codex")["pending"]],
                             [f"live-desktop-order-reconciled:{BANK}:old-order"])
            orders["orders_at"] = verified.isoformat()
            new_advice = self.advice(data, now + timedelta(seconds=1))
            auto.poll(self.store, reader, state)
        self.assertEqual(select.call_args.args[2], new_advice)
        self.assertEqual(state["banks"][BANK]["status"], "no_order")

    def test_cancel_takes_priority_and_unknown_click_result_is_not_retried(self):
        state = auto.arm(self.store)
        now = datetime.now(timezone.utc)
        reader = Mock()
        data = {"action": "sell", "order_management": [{"action": "cancel"}],
                "suggested_orders": [{"kind": "limit_sell"}]}
        self.advice(data, now - timedelta(minutes=1))
        with patch.object(auto, "cancellation_plan", return_value=self.plan), \
                patch.object(auto, "payment_pin", return_value=True), \
                patch.object(auto, "current_plan") as place:
            auto.poll(self.store, reader, state)
            self.assertEqual(review_state(self.conn), {})
            self.advice(data, now)
            auto.poll(self.store, reader, state)
            self.assertEqual(review_state(self.conn)["action"], "cancel_limit_order")
            place.assert_not_called()

        def interrupted(_, bank, plan, claim):
            claim()
            raise OSError("response unknown")

        with patch.object(cancellation, "cancellation_plan", return_value=self.plan), \
                patch.object(cancellation, "cancel", side_effect=interrupted) as cancel:
            self.assertTrue(process_review(self.conn, reader, auto_limit_orders=True))
            self.assertTrue(review_state(self.conn)["mutation_claimed"])
            auto.poll(self.store, reader, state)
            self.assertEqual(state["banks"][BANK]["status"], "awaiting_verification")
            self.assertFalse(process_review(self.conn, reader, auto_limit_orders=True))
            self.advice(data, datetime.now(timezone.utc))
            auto.poll(self.store, reader, state)
            cancel.assert_called_once()

    def test_structured_orders_use_the_existing_confirm_flow(self):
        for kind in ("limit_buy", "limit_sell", "take_profit", "stop_loss", "take_profit_stop_loss"):
            with self.subTest(kind=kind):
                state = auto.arm(self.store)
                now = datetime.now(timezone.utc)
                self.advice({"action": "hold", "suggested_orders": [{"kind": kind}]}, now)
                plan = {"kind": kind, "price": "800.00", "grams": "0.0001",
                        "deadline": "2026-11-27T23:59:59+08:00"}
                reader = Mock()
                with patch.object(auto, "current_plan", return_value=plan) as check, \
                        patch.object(auto, "payment_pin", return_value=True):
                    auto.poll(self.store, reader, state)
                    self.assertTrue(check.call_args.kwargs["automatic"])
                    self.assertEqual(review_state(self.conn)["action"], "execute_" + kind)
                module = "monitor.jd_desktop_limit_buy"
                with patch(module + ".current_plan", return_value=plan), patch(module + ".prepare") as prepare, \
                        patch(module + ".confirm", return_value={"order_submitted": True, "returned_home": True}) as confirm, \
                        patch.object(auto, "verify_waiting_list"):
                    self.assertTrue(process_review(self.conn, reader, auto_limit_orders=True))
                    prepare.assert_called_once_with(reader, BANK, plan)
                    confirm.assert_called_once()
                    self.assertTrue(review_state(self.conn)["order_submitted"])

    def test_published_limit_buy_sell_and_cancellation_reach_desktop_plan_validation(self):
        now = datetime.now(timezone.utc)
        deadline = one_day_deadline(now)
        snapshot = parse_product(["持仓克重", "12", "可卖克重", "12", "冻结克重", "0",
                                  "成本均价(元/克)", "750", "浙商实时金价(元/克)", "765"], BANK, now.isoformat(), cash=20000)

        def record_waiting(labels):
            pending = cancellation.pending_orders(labels, BANK)
            snapshot.update(pending_orders=pending, pending_order_count=pending["total_count"])
            snapshot["coverage"]["pending_orders"] = "available"
            snapshot["component_times"]["pending_orders"] = now.isoformat()
            record_success(self.conn, BANK, snapshot, now.isoformat())
            return pending["records"]

        def publish(view, **fields):
            value = {"action": "hold", "trade_horizon": "3d", "reason": "按本行报价分配持仓。",
                     "risk_note": "日线反弹逻辑失效时复评。", **fields}
            with self.conn:
                save(self.conn, "codex", view, {BANK: value}, model_input(self.conn, now), now)
            row = self.conn.execute("SELECT id,advice_json FROM jd_live_advice WHERE view_id=?", (view,)).fetchone()
            with patch.object(auto, "payment_pin", return_value=True), \
                    patch("monitor.jd_desktop_limit_buy.trading_session", return_value={"is_open": True}):
                return auto.select_plan(self.conn, BANK, row[0], json.loads(row[1]), now)

        record_waiting([*TABS, "等待中", "还没有限价订单哦", *HISTORY])
        sell = {"kind": "limit_sell", "grams": 2, "price_cny": 800,
                "expires_at": deadline.isoformat(), "reason": "到反弹目标价分批兑现。"}
        candidate, _ = publish(1, suggested_orders=[sell])
        self.assertEqual(candidate, ("execute_limit_sell", 0, {
            "kind": "limit_sell", "price": "800.00", "grams": "2", "deadline": deadline.isoformat(),
        }))

        buy = {**sell, "kind": "limit_buy", "price_cny": 763, "reason": "到浅回调支撑位可入场。"}
        buy_review = {"decision": "recommend", "entry_price_cny": 763, "target_price_cny": 800,
                      "risk_exit_cny": 752, "grams": 2, "expires_at": deadline.isoformat(),
                      "basis": "浅回调有分时承接，反弹目标来自日线。", "reason": "仅当浅回调到价时入场。"}
        candidate, _ = publish(2, suggested_orders=[buy], limit_buy_reviews=[buy_review])
        self.assertEqual(candidate, ("execute_limit_buy", 0, {
            "kind": "limit_buy", "price": "763.00", "grams": "2", "stop": 752.0, "deadline": deadline.isoformat(),
        }))

        row = [ROW[0], deadline.strftime("%y-%m-%d %H:%M"), *ROW[2:]]
        other_row = [*row[:4], "≥ 810.00元/克", *row[5:]]
        old, other = record_waiting([*TABS, "等待中(2)", *HEADERS, *row, *other_row, *HISTORY])
        keep_other = {"action": "keep", "order_key": other["order_key"], "reason": "保留另一笔目标兑现委托。"}
        cancel = {"action": "cancel", "order_key": old["order_key"], "reason": "原兑现目标不再适用。"}
        self.assertEqual(publish(3, suggested_orders=[sell], order_management=[{**cancel, "action": "keep"}, keep_other]),
                         (None, "order_capacity_reached"))
        candidate, _ = publish(4, suggested_orders=[sell], order_management=[cancel, keep_other])
        self.assertEqual(candidate, ("cancel_limit_order", 0, {k:v for k,v in old.items() if k != 'expires_at_precision'}))
        self.assertEqual(publish(5, order_management=[{**cancel, "order_key": "0"*24}, keep_other]),
                         (None, "cancellation_unverified"))
        record_waiting([*TABS, "等待中(1)", *HEADERS, *other_row, *HISTORY])
        candidate, _ = publish(6, suggested_orders=[sell], order_management=[keep_other])
        self.assertEqual(candidate[0], "execute_limit_sell")

        from test_live_risk import scenario

        record_waiting([*TABS, "等待中", "还没有限价订单哦", *HISTORY])
        stop = {**sell, "kind": "stop_loss", "price_cny": 755, "reason": "跌破日线边界减仓。"}
        self.assertEqual(publish(7, suggested_orders=[stop]), (None, "plan_unverified"))
        candidate, _ = publish(8, suggested_orders=[stop],
                               downside_scenarios=[scenario(755, "risk_limit", "sell")])
        self.assertEqual(candidate, ("execute_stop_loss", 0, {
            "kind": "stop_loss", "price": "755.00", "grams": "2", "deadline": deadline.isoformat(),
        }))
        stop_row = ["止损卖出", row[1], "1510.00元", "2.0000克", "≤ 755.00元/克", "等待中", "撤销"]
        confirmed, = record_waiting([*TABS, "等待中(1)", *HEADERS, *stop_row, *HISTORY])
        self.assertTrue(auto.matches_pending({"action": "execute_stop_loss", "plan": candidate[2]}, [confirmed]))
        cancel = {"action": "cancel", "order_key": confirmed["order_key"], "reason": "保护边界已更新。"}
        self.assertEqual(publish(9, order_management=[cancel])[0], ("cancel_limit_order", 0, {k:v for k,v in confirmed.items() if k != 'expires_at_precision'}))

        record_waiting([*TABS, "等待中", "还没有限价订单哦", *HISTORY])
        candidate, _ = publish(10, suggested_orders=[{**sell, "kind": "take_profit"}])
        self.assertEqual(candidate[0], "execute_take_profit")
        combo = {**sell, "kind": "take_profit_stop_loss", "loss_price_cny": 755}
        candidate, _ = publish(11, suggested_orders=[combo], downside_scenarios=[scenario(755, "risk_limit", "sell")])
        self.assertEqual(candidate, ("execute_take_profit_stop_loss", 0, {
            "kind": "take_profit_stop_loss", "price": "800.00", "loss_price": "755.00",
            "grams": "2", "deadline": deadline.isoformat(),
        }))
        combo_row = ["止盈止损卖出", row[1], "盈1600.00元", "损1510.00元", "2.0000克", "8.5折",
                     "≥ 800.00元/克", "≤ 755.00元/克", "等待中", "撤销"]
        combined, = record_waiting([*TABS, "等待中(1)", *HEADERS, *combo_row, *HISTORY])
        request = {"action": candidate[0], "plan": candidate[2]}
        self.assertTrue(auto.matches_pending(request, [combined]))
        self.assertFalse(auto.matches_pending(request, [{**combined, "loss_price_cny": 754}]))
        cancel = {"action": "cancel", "order_key": combined["order_key"], "reason": "双向退出边界需要更新。"}
        self.assertEqual(publish(12, order_management=[cancel])[0], ("cancel_limit_order", 0, {k:v for k,v in combined.items() if k != 'expires_at_precision'}))

    def test_combination_waiting_rows_require_both_prices_and_distinguish_stop_changes(self):
        row = ["止盈止损卖出", ROW[1], "盈1600.00元", "损1510.00元", "2.0000克",
               "≥ 800.00元/克", "≤ 755.00元/克", "等待中", "撤销"]
        labels = lambda r: [*TABS, "等待中(1)", *HEADERS, *r, *HISTORY]
        parsed = cancellation.pending_orders(labels(row), BANK)
        self.assertEqual(parsed["total_count"], 1)
        self.assertEqual(parsed["records"][0]["loss_price_cny"], 755)
        changed = [*row[:6], "≤ 754.00元/克", *row[7:]]
        self.assertNotEqual(parsed["records"][0]["order_key"],
                            cancellation.pending_orders(labels(changed), BANK)["records"][0]["order_key"])
        for broken in (row[:6] + row[7:], [*row[:6], "≤ 801.00元/克", *row[7:]]):
            self.assertIsNone(cancellation.pending_orders(labels(broken), BANK))

    def test_monitor_confirmation_and_receipt_match_exactly_one_or_both_legs(self):
        deadline = one_day_deadline(datetime.now(timezone.utc))
        date = deadline.strftime("%y年%m月%d日%H:%M:%S")
        for kind, expected, rows in (
            ("take_profit", {}, ["止盈价 ≥", "800.00元/克"]),
            ("stop_loss", {}, ["止损价 ≤", "755.00元/克"]),
            ("take_profit_stop_loss", {"loss_price": "755.00"},
             ["止盈价 ≥", "800.00元/克", "止损价 ≤", "755.00元/克"]),
        ):
            plan = {"kind": kind, "price": "755.00" if kind == "stop_loss" else "800.00",
                    "grams": "2", "deadline": deadline.isoformat(), **expected}
            base = ["预约卖出克重", "2.0000克", "截止时间", date]
            self.assertTrue(order_terms_match([*rows, *base], plan))
            condensed = (["损≤755.00元/克"] if kind == "stop_loss" else
                         ["损≤755.00元/克", "盈≥800.00元/克"] if expected else ["盈≥800.00元/克"])
            receipt = ["预约卖出金价", *condensed, "预约卖出金额", "1510 - 1600元", *base]
            self.assertTrue(order_terms_match(receipt, plan))
            if expected:
                self.assertFalse(order_terms_match([*rows[:3], "754.00元/克", *base], plan))
                self.assertFalse(order_terms_match([*rows[:2], *base], plan))
            else:
                other = ["止盈价 ≥", "800.00元/克"] if kind == "stop_loss" else ["止损价 ≤", "755.00元/克"]
                self.assertFalse(order_terms_match([*rows, *other, *base], plan))

    def test_combination_cancellation_checks_both_legs_before_confirming(self):
        row = ["止盈止损卖出", ROW[1], "盈1600.00元", "损1510.00元", "2.0000克",
               "≥ 800.00元/克", "≤ 755.00元/克", "等待中", "撤销"]
        waiting = [*TABS, "等待中(1)", *HEADERS, *row, *HISTORY]
        plan = cancellation.pending_orders(waiting, BANK)["records"][0]
        terms = ["撤销条件单确认", "条件单类型", "止盈/止损", "止盈价  ≥", "800.00元/克",
                 "止损价  ≤", "755.00元/克", "预约卖出克重", "2.0000克", "截止时间", "26年11月27日23:59:59"]
        page, dialog = object(), object()
        reader = Mock()
        reader.labels.side_effect = lambda scope: terms if scope is dialog else [*waiting, *terms]
        button = Mock(CurrentIsEnabled=True, CurrentClassName="confirm-button-right")
        with patch.object(cancellation, "cancellation_dialog", return_value=(page, dialog)), \
                patch("monitor.jd_desktop_limit_buy.named", return_value=button):
            self.assertIs(cancellation.cancellation_confirmation(reader, BANK, plan), button)
            terms[6] = "754.00元/克"
            self.assertIsNone(cancellation.cancellation_confirmation(reader, BANK, plan))

    def test_combination_claim_checks_the_stop_price(self):
        from monitor.jd_desktop import limit_claim_key, limit_confirmed, write_review

        plan = {"kind": "take_profit_stop_loss", "price": "800.00", "loss_price": "755.00",
                "grams": "2", "deadline": "2026-12-03T23:59:59+08:00"}
        with self.conn:
            write_review(self.conn, {"plan": plan}, datetime.now(timezone.utc), limit_claim_key(BANK, plan))
        self.assertTrue(limit_confirmed(self.conn, BANK, plan))
        self.assertFalse(limit_confirmed(self.conn, BANK, {**plan, "loss_price": "754.00"}))

    def test_combination_form_rejects_wrong_monitor_type_or_either_trigger_already_crossed(self):
        from monitor.jd_desktop_limit_buy import COMBO_TRIGGER

        deadline = one_day_deadline(datetime.now(timezone.utc))
        plan = {"kind": "take_profit_stop_loss", "price": "800.00", "loss_price": "755.00",
                "grams": "2", "deadline": deadline.isoformat()}
        labels = ["实时金价(元/克)", "775", "监测类型", "止盈止损", "触发条件", "按价格", "按涨跌幅",
                  "止盈价", "800", "止损价", "755", COMBO_TRIGGER, "预约卖出克重",
                  deadline.strftime("%y年%m月%d日"), deadline.strftime("%H:%M:%S")]
        page = object()
        with patch("monitor.jd_desktop_limit_buy.form_fields", return_value=(page, labels, "800", "2")):
            self.assertIs(verify_form(Mock(), BANK, plan), page)
            for crossed in ("755", "800"):
                labels[1] = crossed
                with self.assertRaisesRegex(ValueError, "已触及"):
                    verify_form(Mock(), BANK, plan)
            labels[1], labels[3] = "775", "止盈"
            with self.assertRaisesRegex(ValueError, "监测类型"):
                verify_form(Mock(), BANK, plan)

    def test_stop_loss_reads_the_downward_trigger_and_exact_terms(self):
        deadline = one_day_deadline(datetime.now(timezone.utc))
        date, time = deadline.strftime("%y年%m月%d日"), deadline.strftime("%H:%M:%S")
        plan = {"kind": "stop_loss", "price": "755.00", "grams": "2", "deadline": deadline.isoformat()}
        fields = ["实时金价(元/克)", "768.40", "监测类型", "止损", "触发条件", "按价格",
                  "按涨跌幅", "止损价", "实时金价≤755.00(下跌1.74%)时将为您卖出",
                  "预约卖出克重", date, time]
        page = object()
        with patch("monitor.jd_desktop_limit_buy.form_fields", return_value=(page, fields, "755", "2")):
            self.assertIs(verify_form(Mock(), BANK, plan), page)
            fields[1] = "755"
            with self.assertRaisesRegex(ValueError, "已触及"):
                verify_form(Mock(), BANK, plan)
        for label, price in (("止损价 ≤", "755.00元/克"), ("预约卖出金价", "损≤755.00元/克")):
            receipt = [label, price, "预约卖出克重", "2.0000克", "截止时间", date + time]
            self.assertTrue(order_terms_match(receipt, plan))
            self.assertFalse(order_terms_match(receipt + ["止盈价 ≥", "780.00元/克"], plan))
            receipt[3] = "3克"
            self.assertFalse(order_terms_match(receipt, plan))

    def test_numeric_keyboard_accepts_both_jd_layouts_and_rejects_duplicate_digits(self):
        from monitor.jd_desktop_limit_buy import keypad

        reader = Mock()
        page, parent = object(), object()
        reader.client.RawViewWalker.GetParentElement.return_value = parent
        module = "monitor.jd_desktop_limit_buy"
        for layout in ("123456789.0||完成", "1234567890.|完成"):
            names = list(layout.split("完成")[0].replace("|", "")) + [""] * layout.count("|") + ["完成"]
            items = [Mock(CurrentName=name, CurrentIsOffscreen=False, CurrentClassName="jdtm-key") for name in names]
            next(item for item in items if item.CurrentName == "").CurrentClassName = "jdtm-key jdtm-key--delete"
            done = items[-1]
            reader.elements.return_value = items + [Mock(CurrentName="整仓", CurrentIsOffscreen=False, CurrentClassName="active")]
            with patch(module + ".named", return_value=done):
                result = keypad(reader, page)
                self.assertIs(result["0"], next(item for item in items if item.CurrentName == "0"))
                reader.elements.return_value = items + [Mock(CurrentName="0", CurrentIsOffscreen=False, CurrentClassName="jdtm-key")]
                self.assertIsNone(keypad(reader, page))

    def test_retry_is_limited_to_unsubmitted_failures_after_returning_home(self):
        from monitor.jd_desktop import write_review

        state = auto.arm(self.store)
        now = datetime.now(timezone.utc)
        advice_id = self.advice({"action": "hold", "suggested_orders": [{"kind": "stop_loss"}]}, now)
        failed_at = now - timedelta(seconds=65)
        previous = {"advice_id": advice_id, "status": "unverified", "at": failed_at.isoformat(),
                    "request_id": "failed-draft"}
        state["banks"][BANK] = previous
        review = {"id": "failed-draft", "status": "unverified", "finished_at": failed_at.isoformat(),
                  "mutation_claimed": False, "returned_home": True}
        with self.conn:
            write_review(self.conn, review, failed_at)
        with patch.object(auto, "select_plan", return_value=(None, "plan_unverified")) as select:
            auto.poll(self.store, Mock(), state)
            self.assertEqual(select.call_count, 1)
            for changed in ({"mutation_claimed": True}, {"returned_home": False}):
                state["banks"][BANK] = previous.copy()
                with self.conn:
                    write_review(self.conn, {**review, **changed}, failed_at)
                auto.poll(self.store, Mock(), state)
                self.assertEqual(select.call_count, 1)

    def test_live_waiting_list_blocks_on_two_before_placing_any_order(self):
        reader = Mock()
        reader.read_pending_orders.return_value = {"complete": True, "total_count": 2, "records": [
            self.plan, {**self.plan, "order_key": "f" * 24, "kind": "limit_buy", "action": "buy"},
        ]}
        cached = {"pending_orders": {"records": [self.plan]}}
        with patch.object(auto, "accounts", return_value=[cached]), self.assertRaises(OrderCapacityError):
            auto.verify_waiting_list(self.conn, reader, BANK, datetime.now(timezone.utc))
        reader.return_from_orders.assert_called_once_with(BANK)
