"""Identify pending JD desktop orders and revoke an exact, verified limit order."""
import re
from datetime import datetime
from hashlib import sha256

from .config import BJ
from .jd_desktop import ORDERS_PATH, WAITING_TAB, conditional_tabs, empty_waiting_orders, field_grams, retry_ui, wait_for
from .jd_live_conditions import advice_window_open, stamp
from .jd_live_readonly import accounts, review_context_current

ORDER_TYPES = {
    "限价买入": ("buy", "limit_buy", "≤", "at_or_below"),
    "限价卖出": ("sell", "limit_sell", "≥", "at_or_above"),
    "止盈卖出": ("sell", "take_profit", "≥", "at_or_above"),
    "止损卖出": ("sell", "stop_loss", "≤", "at_or_below"),
    "止盈/止损": ("sell", "take_profit_stop_loss", "≥", "none"),
}
ORDER_TITLES = {terms[1]: title for title, terms in ORDER_TYPES.items()}
for _title in ("止盈止损", "止盈止损卖出", "止盈/止损卖出"):
    ORDER_TYPES[_title] = ORDER_TYPES["止盈/止损"]
HEADERS = ["类型/时间", "金额/克重", "预约金价/状态"]
HISTORY = "查看交易单历史记录"
CONFIRM_TITLE = "撤销条件单确认"
ORDER_IDENTITY = ("order_key", "action", "kind", "status", "grams", "filled_grams",
                  "price_condition", "price_cny", "loss_price_cny", "expires_at")


def same_identity(order, plan):
    return all(order.get(k) == plan.get(k) for k in ORDER_IDENTITY)


def claim_key(bank, plan):
    return f"jd_desktop_cancel_claim:{bank}:{plan['order_key']}"


def claim_blocks(conn, bank, plan, advice_id):
    """Retry an uncertain cancel only after a complete observation and a new report."""
    import json
    row = conn.execute('SELECT value FROM state WHERE key=?', (claim_key(bank, plan),)).fetchone()
    if not row:
        return False
    claim = json.loads(row[0])
    row = conn.execute('SELECT value FROM state WHERE key=?', ('jd_desktop_auto_mutation:' + bank,)).fetchone()
    mutation = json.loads(row[0]) if row else {}
    if (mutation.get('id') != claim.get('request_id') or mutation.get('action') != 'cancel_limit_order'
            or mutation.get('plan') != plan or mutation.get('verification_result') != 'still_in_waiting_list'):
        return True
    row = conn.execute("SELECT id,created_at,advice_json FROM jd_live_advice WHERE bank=? AND analyst='codex' "
                       'ORDER BY id DESC LIMIT 1', (bank,)).fetchone()
    if not row or row[0] != advice_id:
        return True
    from .jd_desktop_auto_orders import advice_after_mutation

    verified = stamp(mutation.get('verified_at'))
    return verified is None or not advice_after_mutation(json.loads(row[2]), row[1], verified)


def pending_rows(labels, bank):
    """Require a complete, uniquely identifiable set of pending limit orders."""
    if empty_waiting_orders(labels):
        return []
    if (not conditional_tabs(labels) or labels[4:7] != HEADERS or labels[-1] != HISTORY):
        return None
    count = WAITING_TAB.fullmatch(labels[3])[1]
    contents = labels[7:-1]
    if not count or int(count) == 0:
        return None
    rows = []
    keys = set()
    offset = 0
    for _ in range(int(count)):
        try:
            end = contents.index("撤销", offset) + 1
        except ValueError:
            return None
        original_labels = contents[offset:end]
        offset = end
        labels = [label for label in original_labels if not re.fullmatch(r"[0-9](?:\.\d+)?折", label)]
        side = ORDER_TYPES.get(labels[0]) if labels else None
        if not side:
            return None
        action, kind, operator, condition = side
        combo = kind == "take_profit_stop_loss"
        if len(labels) != (9 if combo else 7):
            return None
        if combo:
            title, expiry, profit_amount, loss_amount, quantity, trigger, loss_trigger, status, button = labels
            amounts = [profit_amount.removeprefix("盈"), loss_amount.removeprefix("损")]
            if not profit_amount.startswith("盈") or not loss_amount.startswith("损"):
                return None
            loss_match = re.fullmatch(r"≤\s*([0-9,.]+)\s*元/克", loss_trigger)
            loss = field_grams([loss_match[1]]) if loss_match else None
        else:
            title, expiry, amount, quantity, trigger, status, button = labels
            amounts, loss = [amount], None
        if status != "等待中" or button != "撤销":
            return None
        match = re.fullmatch(rf"{operator}\s*([0-9,.]+)\s*元/克", trigger)
        price = field_grams([match[1]]) if match else None
        grams = field_grams([quantity.removesuffix("克").strip()]) if quantity.endswith("克") else None
        cash = [field_grams([amount.removesuffix("元").strip()]) if amount.endswith("元") else None for amount in amounts]
        if (price is None or price <= 0 or grams is None or grams <= 0 or any(c is None or c < 0 for c in cash)
                or combo and (loss is None or loss <= 0 or loss >= price)):
            return None
        try:
            expires_at = datetime.strptime(expiry, "%y-%m-%d %H:%M").replace(tzinfo=BJ).isoformat()
        except ValueError:
            return None
        identity = f"jd-desktop:{bank}:{kind}:{price.normalize()}:{grams.normalize()}:{expires_at}"
        if combo:
            identity += f":{loss.normalize()}"
        key = sha256(identity.encode()).hexdigest()[:24]
        if key in keys:
            return None
        keys.add(key)
        rows.append(({"order_key": key, "action": action, "kind": kind, "status": "pending",
                      "grams": float(grams), "filled_grams": None, "price_condition": condition,
                      "price_cny": float(price), "loss_price_cny": float(loss) if combo else None,
                      "expires_at": expires_at, "expires_at_precision": "minute"}, original_labels))
    return rows if offset == len(contents) else None


def pending_orders(labels, bank):
    rows = pending_rows(labels, bank)
    if rows is None:
        return None
    return {"records": [order for order, _ in rows], "total_count": len(rows),
            "complete": True, "scope": "bank_pending_conditional_orders"}


def cancellation_plan(conn, bank, advice_id, order_index, now):
    account = next(iter(accounts(conn, now, selected_bank=bank)), {})
    advice = next((a for a in account.get("advice", []) if a["id"] == advice_id), {})
    if (not advice or advice.get("validation_version") != 1 or advice.get("analyst") != "codex"
            or not advice_window_open(advice.get("expires_at"), now)
            or not review_context_current(conn, account, advice)):
        raise ValueError("撤单建议已更新或需复核。")
    items = advice.get("order_management") or []
    if not 0 <= order_index < len(items):
        raise ValueError("没有找到该撤单建议。")
    item = items[order_index]
    if item.get("action") != "cancel" or item.get("checks") or item.get("state") != "current":
        raise ValueError("该委托暂不可自动撤销。")
    pending = account.get("pending_orders") or {}
    if (account.get("source") != "desktop" or not account.get("connected")
            or pending.get("status") != "fresh" or not pending.get("complete")):
        raise ValueError("京东待成交明细需刷新。")
    order = next((o for o in pending.get("records", []) if o["order_key"] == item["order_key"]), {})
    expected = item.get("input_order") or {}
    expiry = stamp(order.get("expires_at"))
    if (order.get("kind") not in ORDER_TITLES or order.get("status") != "pending"
            or expiry is None or expiry <= now
            or any(order.get(k) != expected.get(k) for k in ORDER_IDENTITY)):
        raise ValueError("该委托与分析时的参数不一致。")
    return {key: order[key] for key in ORDER_IDENTITY}


def row_cancel_button(reader, page, row):
    uia = reader.uia
    name = reader.client.CreatePropertyCondition(uia.UIA_NamePropertyId, "撤销")
    walker = reader.client.RawViewWalker
    matches = []
    for label in reader.elements(page, uia.TreeScope_Descendants, name):
        if label.CurrentControlType != uia.UIA_TextControlTypeId or label.CurrentIsOffscreen:
            continue
        parent = walker.GetParentElement(label)
        button = next((control for control in (label, parent)
                       if control and control.CurrentIsEnabled and not control.CurrentIsOffscreen
                       and control.GetCurrentPropertyValue(uia.UIA_IsInvokePatternAvailablePropertyId)
                       and (control is label or reader.labels(control) == ["撤销"])), None)
        if button is None:
            continue
        ancestor = button
        for _ in range(6):
            ancestor = walker.GetParentElement(ancestor)
            if not ancestor:
                break
            labels = reader.labels(ancestor)
            if labels == row:
                matches.append(button)
                break
            if len(labels) >= len(row):
                break
    return matches[0] if len(matches) == 1 else None


def cancellation_dialog(reader, bank):
    pages = list(reader.products((bank,), ORDERS_PATH))
    if len(pages) != 1:
        return None
    page = pages[0][1]
    dialogs = reader.dialogs(page)
    if (len(dialogs) == 1 and {"jdtm-popup", "buy-box"} <= set(dialogs[0].CurrentClassName.split())
            and reader.labels(dialogs[0])[:1] == [CONFIRM_TITLE]):
        return page, dialogs[0]
    return None


def cancellation_confirmation(reader, bank, plan):
    from .jd_desktop_limit_buy import named, monitor_term_prices
    from .jd_order_types import MONITOR_TYPES

    confirmed = cancellation_dialog(reader, bank)
    if confirmed is None:
        return None
    page, dialog = confirmed
    page_labels = reader.labels(page)
    if page_labels.count(CONFIRM_TITLE) != 1:
        return None
    rows = pending_rows(page_labels[:page_labels.index(CONFIRM_TITLE)], bank)
    if not any(same_identity(order, plan) for order, _ in rows or ()):
        return None
    labels = reader.labels(dialog)
    title = ORDER_TITLES[plan["kind"]]
    action, _, sign, _ = ORDER_TYPES[title]
    side = "买入" if action == "buy" else "卖出"
    price_label = "止损价" if plan["kind"] == "stop_loss" else f"预约{side}金价"

    def following(label):
        return labels[labels.index(label)+1] if labels.count(label) == 1 and labels[-1] != label else ""

    price = field_grams([following(f"{price_label} {sign}").removesuffix("元/克").strip()])
    prices_match = price is not None and float(price) == plan["price_cny"]
    if plan["kind"] in MONITOR_TYPES:
        from decimal import Decimal

        expected_prices = ({"loss": Decimal(str(plan["price_cny"]))} if plan["kind"] == "stop_loss" else
                           {"profit": Decimal(str(plan["price_cny"])), **({"loss": Decimal(str(plan["loss_price_cny"]))}
                            if plan["kind"] == "take_profit_stop_loss" else {})})
        prices_match = monitor_term_prices(labels) == expected_prices
    quantity = field_grams([following(f"预约{side}克重").removesuffix("克").strip()])
    deadline_text = following("截止时间")
    expiry = stamp(plan["expires_at"]).astimezone(BJ)
    if (labels[:1] != [CONFIRM_TITLE] or following("条件单类型") != title
            or not prices_match
            or quantity is None or float(quantity) != plan["grams"]
            or not re.fullmatch(expiry.strftime("%y年%m月%d日%H:%M:") + r"[0-5]\d", deadline_text)):
        return None
    uia = reader.uia
    button = named(reader, dialog, "确认撤销", uia.UIA_ButtonControlTypeId)
    if (button and button.CurrentIsEnabled and "confirm-button-right" in button.CurrentClassName.split()
            and button.GetCurrentPropertyValue(uia.UIA_IsInvokePatternAvailablePropertyId)):
        return button
    return None


def discard_cancellation_confirmation(reader, bank):
    confirmed = cancellation_dialog(reader, bank)
    if confirmed is None:
        return False
    page, dialog = confirmed
    closes = reader.visible_controls(dialog, "jdtm-popup__close-icon")
    if not closes:
        closes = reader.visible_controls(page, "jdtm-overlay")
    if len(closes) != 1:
        return False
    reader.invoke(closes[0])
    return bool(wait_for(lambda: cancellation_dialog(reader, bank) is None, bool))


def cancellation_payment(reader, bank, plan):
    from .jd_desktop_limit_buy import payment_page

    verified = payment_page(reader, bank)
    if not verified:
        return False
    page, _ = verified
    labels = reader.labels(page)
    if labels.count("支付密码验证") != 1:
        return False
    rows = pending_rows(labels[:labels.index("支付密码验证")], bank)
    return any(same_identity(order, plan) for order, _ in rows or ())


def cancellation_success(reader, bank, plan):
    pages = list(reader.products((bank,), ORDERS_PATH))
    if len(pages) != 1:
        return None
    page = pages[0][1]
    dialogs = reader.dialogs(page)
    success_name = {"take_profit": "止盈", "stop_loss": "止损"}.get(plan["kind"], ORDER_TITLES[plan["kind"]])
    title = f"{success_name}订单撤销成功"
    if (len(dialogs) != 1 or "cancel-success-popup" not in dialogs[0].CurrentClassName.split()
            or reader.labels(dialogs[0])[:1] != [title]):
        return None
    labels = reader.labels(page)
    if labels.count(title) != 1:
        return None
    rows = pending_rows(labels[:labels.index(title)], bank)
    if rows is None or any(order["order_key"] == plan["order_key"] for order, _ in rows):
        return None
    closes = reader.visible_controls(dialogs[0], "jdtm-popup__close-icon")
    return closes[0] if len(closes) == 1 else None


def cancel(reader, bank, plan, before_click):
    def open_waiting():
        if not list(reader.products((bank,), ORDERS_PATH)):
            reader.open_orders_panel(bank)
        reader.open_waiting_orders(bank)

    retry_ui(open_waiting, "撤单页面")
    def verified_button():
        page = reader.waiting_page(bank)
        rows = pending_rows(reader.labels(page), bank) if page is not None else None
        match = next((row for order, row in rows or () if same_identity(order, plan)), None)
        return row_cancel_button(reader, page, match) if match is not None else None

    button = wait_for(verified_button, bool)
    if button is None:
        raise ValueError("在京东找不到唯一匹配的待成交委托。")
    reader.invoke(button)
    return finish_cancel(reader, bank, plan, before_confirmation=before_click)


def finish_cancel(reader, bank, plan, *, confirmation_sent=False, before_confirmation=None):
    from .jd_desktop_limit_buy import enter_payment_pin

    def removed_from_pending():
        pending = reader.read_pending_orders(bank)
        return pending is not None and all(o["order_key"] != plan["order_key"] for o in pending["records"])

    def observe():
        if removed_from_pending():
            return "absent", None
        if close := cancellation_success(reader, bank, plan):
            return "success", close
        if confirmation_sent:
            if cancellation_payment(reader, bank, plan):
                return "payment", None
        elif confirmation := cancellation_confirmation(reader, bank, plan):
            return "confirm", confirmation
        return None

    outcome = wait_for(observe, bool, timeout=8)
    if outcome and outcome[0] == "confirm":
        if before_confirmation is not None:
            before_confirmation()
        reader.invoke(outcome[1])
        confirmation_sent = True
        outcome = wait_for(observe, bool, timeout=8)
    elif outcome is None and not confirmation_sent:
        raise ValueError("未能核实京东撤销确认页，尚未点击确认撤销。")
    entered = bool(outcome and outcome[0] == "payment" and enter_payment_pin(reader, bank))
    if entered:
        def completed():
            current = observe()
            return current if current and current[0] in ("absent", "success") else None

        outcome = wait_for(completed, bool, timeout=8)
    if outcome and outcome[0] == "success":
        reader.invoke(outcome[1])
        removed = bool(wait_for(removed_from_pending, bool))
    else:
        removed = bool(outcome and outcome[0] == "absent")
    returned = False
    if removed:
        try:
            retry_ui(lambda: reader.return_from_orders(bank), "撤单后返回首页")
            returned = True
        except Exception:
            pass
    return {"order_removed_from_pending": removed, "payment_pin_entered": entered, "returned_home": returned,
            "cancellation_receipt_confirmed": bool(outcome and outcome[0] == 'success' and removed)}
