"""Verify, prepare and confirm user-selected JD desktop limit orders."""
from datetime import timedelta
from decimal import Decimal
import logging
import re

from .config import BJ
from .jd_live_conditions import stamp
from .jd_live_entry import same_order
from .jd_live_proposals import ORDER_CAPACITY_MESSAGE, remaining_order_slots, trigger_conflict
from .jd_live_readonly import accounts, age, review_context_current
from .jd_live_semantics import blocking_checks
from .participation_review import bank_cash
from .trade_costs import number
from .trading_hours import trading_session
from .jd_order_types import ORDER_KINDS, MONITOR_TYPES

SIDES = {kind: "买入" if kind == "limit_buy" else "卖出" for kind in ORDER_KINDS}
APPOINTMENT_BUTTON_CLASSES = {"limit_buy": "buy-button-base", "limit_sell": "sell-button-base",
                              **{kind: "fixed-bottom-btn" for kind in MONITOR_TYPES}}
COMBO_TRIGGER = "止盈或止损满足其中一个条件时将为您卖出，卖出金价以银行成交结果为准"
TRIGGER = re.compile(r"实时金价([≤≥])([0-9.]+).*时将为您(买入|卖出)(?:[,，].*)?")
SELL_ALL = re.compile(r"持仓(?:克重\s*≤\s*|小于等于)[0-9.]+克需全部卖出")


class LimitBuyError(ValueError):
    """A verified precondition for preparing or confirming the draft failed."""


class OrderCapacityError(LimitBuyError):
    """The account has no remaining conditional-order slots."""


def one_day_deadline(now):
    return (now.astimezone(BJ) + timedelta(days=1)).replace(hour=23, minute=59, second=59, microsecond=0)


def current_plan(conn, bank, advice_id, order_index, now, *, kind="limit_buy", automatic=False):
    from .jd_desktop import gram_text
    from .jd_live_path import remaining

    account = next(iter(accounts(conn, now, selected_bank=bank)), {})
    advice = next((a for a in account.get("advice", []) if a["id"] == advice_id), {})
    context_current = bool(advice and review_context_current(conn, account, advice))
    if automatic and advice and not context_current:
        from .jd_desktop_batch import project_advice

        projected = project_advice(conn, account, advice, now)
        if projected is not None:
            advice, context_current = projected, True
    if (not advice or advice.get("validation_version") != 1 or advice.get("lifecycle_status") != "current"
            or blocking_checks(advice) or advice.get("_path_pause")
            or not context_current):
        raise LimitBuyError("建议已更新或需复核，请刷新建议页。")
    orders = advice.get("suggested_orders") or []
    if not 0 <= order_index < len(orders):
        raise LimitBuyError("没有找到这条条件单建议。")
    order = orders[order_index]
    expiry = stamp(order.get("expires_at"))
    if (kind not in SIDES or order["kind"] != kind or expiry is None or expiry <= now
            or (order.get("execution_progress") or {}).get("status") not in (None, "not_observed")):
        raise LimitBuyError("限价单已变化、存在相近委托或暂不可执行。")
    quote = account.get("quote") or {}
    pending = account.get("pending_orders") or {}
    if (account.get("source") != "desktop" or not account.get("connected") or not trading_session(now)["is_open"]
            or not 0 <= age(account.get("fetched_at"), now) <= 180 or quote.get("status") != "fresh"
            or pending.get("status") != "fresh" or not pending.get("complete")):
        raise LimitBuyError("京东报价、账户或待成交明细需刷新。")
    if not remaining_order_slots(pending):
        raise OrderCapacityError(ORDER_CAPACITY_MESSAGE)
    if order.get("checks"):
        raise LimitBuyError("限价单已变化、存在相近委托或暂不可执行。")
    grams = gram_text(order.get("grams"))
    price = Decimal(str(order["price_cny"]))
    if not grams or price <= 0 or price != price.quantize(Decimal("0.01")):
        raise LimitBuyError("京东无法按原参数填写价位或克重。")
    active_orders = [old for old in pending.get("records", []) if old.get("status") in ("pending", "partially_filled")]
    if conflict := trigger_conflict(order, active_orders + orders[:order_index] + orders[order_index+1:]):
        raise LimitBuyError(conflict)
    if any(old.get("kind") == kind and old.get("price_cny") == float(price)
           and old.get("loss_price_cny") == order.get("loss_price_cny")
           and old.get("grams") == float(grams) for old in active_orders):
        raise LimitBuyError("京东已有同参数的待成交限价单。")
    plan = {"kind": kind, "price": format(price, ".2f"), "grams": grams}
    if kind == "take_profit_stop_loss":
        if number(order.get("loss_price_cny")) is None:
            raise LimitBuyError("组合单缺少止损价。")
        loss = Decimal(str(order.get("loss_price_cny")))
        if not loss.is_finite() or loss <= 0 or loss >= price or loss != loss.quantize(Decimal("0.01")):
            raise LimitBuyError("组合单止损价须低于止盈价，且按分填写。")
        plan["loss_price"] = format(loss, ".2f")
    elif order.get("loss_price_cny") is not None:
        raise LimitBuyError("独立条件单不能附带第二个触发价。")
    if kind in ("stop_loss", "take_profit_stop_loss"):
        level = float(plan["loss_price"] if kind == "take_profit_stop_loss" else plan["price"])
        if not any(not item.get("checks") and item.get("price_cny") == level
                   and item.get("price_role") in ("thesis_invalidation", "risk_limit")
                   and item.get("preferred_action") == "sell" for item in advice.get("downside_scenarios", [])):
            raise LimitBuyError("止损腿缺少同价且选择卖出的失效或风控情景。")
    sell_price = number(quote.get("sell_price_cny"))
    if kind == "limit_buy":
        review = next((x for x in advice.get("limit_buy_reviews", [])
                       if x["decision"] == "recommend" and not x.get("checks") and same_order(x, order)), {})
        stop = number(review.get("risk_exit_cny"))
        buy_price = number(quote.get("buy_price_cny"))
        if not stop or not sell_price or sell_price <= stop or not buy_price or buy_price <= float(price):
            raise LimitBuyError("最新本行报价已触及买入或退出边界，请先复评。")
        cash = bank_cash(account)
        if cash is None or price * Decimal(grams) > Decimal(str(cash)):
            raise LimitBuyError("京东买金专户可用资金不足或待核对。")
        plan["stop"] = stop
    else:
        available, total = (number(account.get(key)) for key in ("sellable_grams", "total_grams"))
        reserved = [remaining(old) for old in active_orders if old.get("action") == "sell"]
        if kind == "stop_loss":
            if not sell_price or sell_price <= float(price):
                raise LimitBuyError("最新本行报价已触及止损价，请先复评。")
        elif not sell_price or sell_price >= float(price):
            raise LimitBuyError("最新本行报价已达到限价卖出价，请先复评。")
        if kind == "take_profit_stop_loss" and sell_price <= float(plan["loss_price"]):
            raise LimitBuyError("最新本行报价已触及组合单止损价，请先复评。")
        if (available is None or total is None or float(grams) > available + 1e-8
                or any(x is None for x in reserved) or float(grams) + sum(reserved) > total + 1e-8):
            raise LimitBuyError("京东可卖克重不足或待成交卖单占用待核对。")
    deadline = one_day_deadline(now)
    if automatic and abs((deadline - expiry).total_seconds()) >= 60:
        raise LimitBuyError("AI 委托到期时间与京东的 1 日选项不一致。")
    return {**plan, "deadline": deadline.isoformat()}


def order_page(reader, bank, kind="limit_buy"):
    from .jd_desktop import ORDERS_PATH

    pages = list(reader.products((bank,), ORDERS_PATH))
    tab = "止盈止损" if kind in MONITOR_TYPES else f"限价{SIDES[kind]}"
    if len(pages) != 1 or not reader.order_tab_active(bank, tab):
        raise LimitBuyError(f"京东{tab}页未就绪。")
    return pages[0][1]


def named(reader, scope, name, control_type=None):
    uia = reader.uia
    condition = reader.client.CreatePropertyCondition(uia.UIA_NamePropertyId, name)
    matches = [item for item in reader.elements(scope, uia.TreeScope_Descendants, condition)
               if not item.CurrentIsOffscreen and (control_type is None or item.CurrentControlType == control_type)]
    return matches[0] if len(matches) == 1 else None


def invoker(reader, scope, name):
    uia = reader.uia
    item = named(reader, scope, name, uia.UIA_TextControlTypeId)
    if item is None:
        item = named(reader, scope, name, uia.UIA_ButtonControlTypeId)
    if item is None:
        return None
    walker = reader.client.RawViewWalker
    for control in (item, walker.GetParentElement(item)):
        if (control and control.CurrentIsEnabled and not control.CurrentIsOffscreen
                and "disabled" not in control.CurrentClassName.lower()
                and control.GetCurrentPropertyValue(uia.UIA_IsInvokePatternAvailablePropertyId)):
            return control
    return None


def reveal_control(reader, page, name):
    uia = reader.uia
    condition = reader.client.CreatePropertyCondition(uia.UIA_NamePropertyId, name)
    targets = list(reader.elements(page, uia.TreeScope_Descendants, condition))
    for target in targets:
        ancestor = target
        for _ in range(10):
            if not ancestor:
                break
            if ancestor.GetCurrentPropertyValue(uia.UIA_IsScrollItemPatternAvailablePropertyId):
                ancestor.GetCurrentPattern(uia.UIA_ScrollItemPatternId).QueryInterface(
                    uia.IUIAutomationScrollItemPattern).ScrollIntoView()
                return
            ancestor = reader.client.RawViewWalker.GetParentElement(ancestor)
    scrollable = reader.client.CreatePropertyCondition(uia.UIA_IsScrollPatternAvailablePropertyId, True)
    for control in reader.elements(page, uia.TreeScope_Descendants, scrollable):
        pattern = control.GetCurrentPattern(uia.UIA_ScrollPatternId).QueryInterface(uia.IUIAutomationScrollPattern)
        if pattern.CurrentVerticallyScrollable:
            pattern.Scroll(uia.ScrollAmount_NoAmount, uia.ScrollAmount_LargeIncrement)
            return


def appointment_button(reader, page, kind):
    label = f"预约{SIDES[kind]}"
    buttons = [
        control for control in reader.visible_controls(page, APPOINTMENT_BUTTON_CLASSES[kind])
        if "disabled" not in control.CurrentClassName.lower() and reader.labels(control) == [label]
    ]
    return buttons[0] if len(buttons) == 1 else None


def form_fields(reader, bank, kind="limit_buy"):
    from .jd_desktop import field_grams

    page = order_page(reader, bank, kind)
    labels = reader.labels(page, include_offscreen=True) if kind in MONITOR_TYPES else reader.labels(page)
    side = SIDES[kind]
    price_index = labels.index("止损价" if kind == "stop_loss" else "止盈价" if kind in MONITOR_TYPES else f"预约{side}金价")
    grams_index = labels.index(f"预约{side}克重")
    price_labels = labels[price_index + 1:grams_index]
    price = next((label for label in price_labels if field_grams([label]) is not None), "")
    end_label = "到账账户" if kind in MONITOR_TYPES else {"limit_buy": "付款方式", "limit_sell": "预计手续费"}[kind]
    end_index = labels.index(end_label) if end_label in labels else len(labels)
    grams = next((label for label in labels[grams_index + 1:end_index]
                  if field_grams([label]) is not None or "克起购" in label or "克起卖" in label
                  or label.startswith("最多可卖出")), "")
    return page, labels, price, grams


def try_fields(reader, bank, kind="limit_buy"):
    try:
        return form_fields(reader, bank, kind)
    except ValueError:
        return None


def keypad(reader, page):
    uia = reader.uia
    done = named(reader, page, "完成", uia.UIA_ButtonControlTypeId)
    if done is None:
        return None
    walker = reader.client.RawViewWalker
    buttons = reader.client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_ButtonControlTypeId)
    parent = walker.GetParentElement(done)
    for _ in range(6):
        if not parent:
            break
        items = [x for x in reader.elements(parent, uia.TreeScope_Descendants, buttons)
                 if not x.CurrentIsOffscreen and "jdtm-key" in x.CurrentClassName.split()]
        names = [x.CurrentName for x in items]
        digits = {name: [item for item in items if item.CurrentName == name] for name in "0123456789."}
        deletes = [item for item in items if "jdtm-key--delete" in item.CurrentClassName.split()]
        if (all(len(matches) == 1 for matches in digits.values()) and len(deletes) == 1
                and names.count("完成") == 1 and all(name in "0123456789." or name in ("", "完成") for name in names)):
            return {**{name: matches[0] for name, matches in digits.items()}, "delete": deletes[0], "done": done}
        parent = walker.GetParentElement(parent)
    return None


def fill_number(reader, bank, index, formatted, kind="limit_buy"):
    from .jd_desktop import field_grams, wait_for

    page, labels, *fields = form_fields(reader, bank, kind)
    old = loss_field(labels) if index == 2 else fields[index]
    if field_grams([old]) == Decimal(formatted):
        return
    fields = reader.visible_controls(page, "gold-weight-input-con" if index == 1 else "stepper-con")
    expected = 2 if kind == "take_profit_stop_loss" and index != 1 else 1
    field = fields[1 if index == 2 else 0] if len(fields) == expected else None
    if kind in MONITOR_TYPES:
        field = monitor_number_control(reader, page, index, kind)
    if not fields and kind != "limit_buy" and index == 1 and old:
        field = invoker(reader, page, old)
        if field is None and kind in MONITOR_TYPES:
            reveal_control(reader, page, old)
            field = wait_for(lambda: invoker(reader, order_page(reader, bank, kind), old), bool)
    if field is None:
        raise LimitBuyError("无法定位京东价格或克重输入框。")
    reader.invoke(field)
    for key in ["delete"] * (len(old.replace(",", "")) if field_grams([old]) is not None else 0) + list(formatted):
        keys = wait_for(lambda: keypad(reader, order_page(reader, bank, kind)), bool)
        if keys is None:
            raise LimitBuyError("京东数字键盘未通过识别。")
        reader.invoke(keys[key])
    keys = keypad(reader, order_page(reader, bank, kind))
    if not keys:
        raise LimitBuyError("京东数字键盘已关闭，请核对输入。")
    reader.invoke(keys["done"])
    if not wait_for(lambda: keypad(reader, order_page(reader, bank, kind)) is None, bool):
        raise LimitBuyError("京东数字键盘仍未关闭，请核对输入。")
    def read_number():
        _, current_labels, price, grams = form_fields(reader, bank, kind)
        return field_grams([loss_field(current_labels) if index == 2 else (price, grams)[index]])

    if not wait_for(read_number,
                    lambda val: val == Decimal(formatted)):
        raise LimitBuyError("京东未接受原价位或克重，未确认预约。")


def monitor_number_control(reader, page, index, kind):
    """Address both price controls by form order, even when one is scrolled offscreen."""
    uia = reader.uia
    condition = reader.client.CreatePropertyCondition(uia.UIA_IsInvokePatternAvailablePropertyId, True)
    class_name = "gold-weight-input-con" if index == 1 else "stepper-con"
    fields = [item for item in reader.elements(page, uia.TreeScope_Descendants, condition)
              if item.CurrentIsEnabled and class_name in item.CurrentClassName.split()]
    expected = 2 if kind == "take_profit_stop_loss" and index != 1 else 1
    if len(fields) != expected:
        return None
    field = fields[1 if index == 2 else 0]
    ancestor = field
    for _ in range(14):
        if not field.CurrentIsOffscreen:
            return field
        if not ancestor:
            break
        if ancestor.GetCurrentPropertyValue(uia.UIA_IsScrollItemPatternAvailablePropertyId):
            ancestor.GetCurrentPattern(uia.UIA_ScrollItemPatternId).QueryInterface(
                uia.IUIAutomationScrollItemPattern).ScrollIntoView()
        elif ancestor.GetCurrentPropertyValue(uia.UIA_IsScrollPatternAvailablePropertyId):
            scroll = ancestor.GetCurrentPattern(uia.UIA_ScrollPatternId).QueryInterface(uia.IUIAutomationScrollPattern)
            if scroll.CurrentVerticallyScrollable:
                scroll.SetScrollPercent(-1, 0)
                for _ in range(6):
                    if not field.CurrentIsOffscreen:
                        return field
                    scroll.Scroll(uia.ScrollAmount_NoAmount, uia.ScrollAmount_LargeIncrement)
        ancestor = reader.client.RawViewWalker.GetParentElement(ancestor)
    return field if not field.CurrentIsOffscreen else None


def loss_field(labels):
    from .jd_desktop import field_grams

    start, end = labels.index("止损价"), labels.index("预约卖出克重")
    return next((label for label in labels[start + 1:end] if field_grams([label]) is not None), "")


def monitor_type_matches(labels, kind):
    return (labels.count("监测类型") == 1 and labels.count("触发条件") == 1
            and labels[labels.index("监测类型") + 1:labels.index("触发条件")] == [MONITOR_TYPES[kind]]
            and ("止盈价" in labels) == (kind != "stop_loss")
            and ("止损价" in labels) == (kind != "take_profit"))


def verify_form(reader, bank, plan):
    from .jd_desktop import field_grams

    kind = plan.get("kind", "limit_buy")
    side = SIDES[kind]
    operator = "≤" if kind in ("limit_buy", "stop_loss") else "≥"
    page, labels, price, grams = form_fields(reader, bank, kind)
    deadline = stamp(plan["deadline"]).astimezone(BJ)
    day = deadline.strftime("%y年%m月%d日")
    time = deadline.strftime("%H:%M:%S")
    deadline_matches = f"{day} {time}" in labels or {day, time} <= set(labels)
    if kind in MONITOR_TYPES and not monitor_type_matches(labels, kind):
        raise LimitBuyError("京东监测类型或价格模式与草稿不符。")
    combo = kind == "take_profit_stop_loss"
    trigger_matches = COMBO_TRIGGER in labels if combo else any(
        (match := TRIGGER.fullmatch(label)) and (match[1], match[3]) == (operator, side)
        and Decimal(match[2]) == Decimal(price) for label in labels)
    if combo and (field_grams([loss_field(labels)]) != Decimal(plan["loss_price"])
                  or not Decimal(plan["loss_price"]) < Decimal(plan["price"])):
        raise LimitBuyError("组合单止损价与草稿不符。")
    if (field_grams([price]) != Decimal(plan["price"]) or field_grams([grams]) != Decimal(plan["grams"])
            or not deadline_matches or not trigger_matches):
        raise LimitBuyError("表单的触发价、克重或截止时间与草稿不符。")
    latest = field_grams([labels[labels.index("实时金价(元/克)") + 1]])
    target = Decimal(plan["price"])
    if kind == "limit_buy":
        target = max(target, Decimal(str(plan["stop"])))
    if (latest is None or (latest <= target if operator == "≤" else latest >= target)
            or combo and latest <= Decimal(plan["loss_price"])):
        raise LimitBuyError("京东当前报价已触及挂单触发价或退出边界。")
    return page


def prepare(reader, bank, plan):
    from .jd_desktop import retry_ui

    retry_ui(lambda: prepare_form(reader, bank, plan), "限价单草稿")


def prepare_form(reader, bank, plan):
    from .jd_desktop import buy_gram_rule, wait_for

    kind = plan.get("kind", "limit_buy")
    reader.return_from_orders(bank)
    reader.open_review(bank, "take_profit_stop_loss" if kind in MONITOR_TYPES else kind)
    page = order_page(reader, bank, kind)
    if kind in MONITOR_TYPES:
        price_mode = invoker(reader, page, "按价格")
        if price_mode is None:
            raise LimitBuyError("未找到京东按价格触发选项。")
        reader.invoke(price_mode)
    labels = reader.labels(page)
    if kind in MONITOR_TYPES and not monitor_type_matches(labels, kind):
        menus = reader.visible_controls(page, "select-menu_item")
        if len(menus) != 1:
            raise LimitBuyError("无法核实京东监测类型选择器。")
        reader.invoke(menus[0])
        def selected_option():
            options = [item for item in reader.visible_controls(page, "select-menu_drop-item")
                       if reader.labels(item) == [MONITOR_TYPES[kind]]]
            return options[0] if len(options) == 1 else None

        option = wait_for(selected_option, bool)
        if option is None:
            raise LimitBuyError("未找到京东监测类型选项。")
        reader.invoke(option)
        if not wait_for(lambda: try_fields(reader, bank, kind), bool):
            raise LimitBuyError("京东监测类型表单未就绪。")
    if kind == "limit_buy" and "预约买入克重" not in reader.labels(page):
        control = invoker(reader, page, "克重")
        if control is None:
            raise LimitBuyError("找不到京东克重切换按钮。")
        reader.invoke(control)
    if kind == "limit_buy":
        fields = wait_for(lambda: try_fields(reader, bank), lambda x: x is not None and buy_gram_rule([x[3]]) is not None)
        if not fields:
            raise LimitBuyError("无法确认京东预约买入的克重规则。")
        minimum, step = buy_gram_rule([fields[3]])
        grams = Decimal(plan["grams"])
        if grams < minimum or (grams - minimum) % step:
            raise LimitBuyError("克重不符合京东预约买入规则。")
    else:
        from .jd_desktop import field_grams

        _, labels, _, initial = form_fields(reader, bank, kind)
        if any(SELL_ALL.match(label) for label in labels) and field_grams([initial]) != Decimal(plan["grams"]):
            raise LimitBuyError("京东要求小额持仓全部卖出，预约克重与可卖克重不符。")
    fill_number(reader, bank, 1, plan["grams"], kind)
    fill_number(reader, bank, 0, plan["price"], kind)
    if kind == "take_profit_stop_loss":
        fill_number(reader, bank, 2, plan["loss_price"], kind)
    page = order_page(reader, bank, kind)
    control = invoker(reader, page, "1日")
    if control is None and kind in MONITOR_TYPES:
        reveal_control(reader, page, "1日")
        control = wait_for(lambda: invoker(reader, order_page(reader, bank, kind), "1日"), bool)
    if control is None:
        raise LimitBuyError("找不到京东的 1 日截止选项。")
    reader.invoke(control)
    page = wait_for(lambda: try_verify(reader, bank, plan), bool)
    if page is None:
        page = verify_form(reader, bank, plan)
    if kind not in MONITOR_TYPES:
        switch = retry_switch(reader, page)
        uia = reader.uia
        if "creator-content-switch--checked" not in switch.CurrentClassName.split():
            switch.GetCurrentPattern(uia.UIA_TogglePatternId).QueryInterface(uia.IUIAutomationTogglePattern).Toggle()
            if not wait_for(lambda: retry_enabled(reader, verify_form(reader, bank, plan)), bool):
                raise LimitBuyError("未能开启京东自动重试。")
    agreement = invoker(reader, page, "我已阅读并同意")
    if agreement is None:
        raise LimitBuyError("未能识别京东交易规则复选框。")
    reader.invoke(agreement)


def try_verify(reader, bank, plan):
    try:
        return verify_form(reader, bank, plan)
    except ValueError:
        return None


def retry_switch(reader, page):
    uia = reader.uia
    condition = reader.client.CreatePropertyCondition(uia.UIA_IsTogglePatternAvailablePropertyId, True)
    switches = [x for x in reader.elements(page, uia.TreeScope_Descendants, condition)
                if "creator-content-switch" in x.CurrentClassName.split() and x.CurrentIsEnabled]
    if len(switches) != 1:
        raise LimitBuyError("未能识别京东自动重试开关。")
    return switches[0]


def retry_enabled(reader, page):
    return "creator-content-switch--checked" in retry_switch(reader, page).CurrentClassName.split()


def order_terms_match(labels, plan):
    from .jd_desktop import field_grams

    labels = [re.sub(r"\s+", "", label) for label in labels]
    deadline = stamp(plan["deadline"]).astimezone(BJ).strftime("%y年%m月%d日%H:%M:%S")
    if plan.get("kind") in MONITOR_TYPES:
        def following(label):
            return labels[labels.index(label)+1] if labels.count(label) == 1 and labels[-1] != label else ""

        prices = monitor_term_prices(labels)
        expected = ({"loss": Decimal(plan["price"])} if plan["kind"] == "stop_loss" else
                    {"profit": Decimal(plan["price"]), **({"loss": Decimal(plan["loss_price"])}
                     if plan["kind"] == "take_profit_stop_loss" else {})})
        return (prices == expected
                and field_grams([following("预约卖出克重").removesuffix("克")]) == Decimal(plan["grams"])
                and following("截止时间") == deadline)
    prices = [field_grams([label.removesuffix("元/克")]) for label in labels if label.endswith("元/克")]
    grams = [field_grams([label.removesuffix("克")]) for label in labels if label.endswith("克") and not label.endswith("元/克")]
    return (prices == [Decimal(plan["price"])] and grams == [Decimal(plan["grams"])]
            and {deadline, "自动重试", "已开启"} <= set(labels))


def monitor_term_prices(labels):
    """Parse the price rows in JD's confirmation, receipt or cancellation dialog."""
    from .jd_desktop import field_grams

    labels = [re.sub(r"\s+", "", label) for label in labels]
    prices = {}
    for label, leg in (("止盈价≥", "profit"), ("止损价≤", "loss")):
        if labels.count(label) > 1:
            return None
        if label in labels:
            index = labels.index(label) + 1
            raw = labels[index] if index < len(labels) else ""
            # JD omits an unused leg's value; the next field label is not a price.
            if raw.endswith("元/克"):
                value = field_grams([raw.removesuffix("元/克")])
                if value is None or value <= 0:
                    return None
                prices[leg] = value
    if "预约卖出金价" in labels:
        if prices or labels.count("预约卖出金价") != 1 or labels.count("预约卖出克重") != 1:
            return None
        start = labels.index("预约卖出金价") + 1
        end = labels.index("预约卖出金额") if "预约卖出金额" in labels else labels.index("预约卖出克重")
        raw = "".join(labels[start:end])
        terms = list(re.finditer(r"(盈≥|损≤)([0-9,.]+)元/克", raw))
        if not terms or "".join(m[0] for m in terms) != raw:
            return None
        for match in terms:
            leg = "profit" if match[1] == "盈≥" else "loss"
            value = field_grams([match[2]])
            if leg in prices or value is None or value <= 0:
                return None
            prices[leg] = value
    return prices


def confirmation_dialog(reader, bank, plan):
    from .jd_desktop import ORDERS_PATH

    pages = list(reader.products((bank,), ORDERS_PATH))
    if len(pages) != 1:
        return None
    kind = plan.get("kind", "limit_buy")
    title = "止盈止损确认" if kind in MONITOR_TYPES else f"限价{SIDES[kind]}确认"
    dialogs = reader.dialogs(pages[0][1])
    if (len(dialogs) == 1 and "jdtm-popup" in dialogs[0].CurrentClassName.split()
            and reader.labels(dialogs[0])[:1] == [title]):
        return dialogs[0]
    return None


def confirmation_button(reader, bank, plan):
    from .jd_desktop_recovery import order_rejection

    if rejection := order_rejection(reader, bank):
        raise LimitBuyError(rejection[1])
    dialog = confirmation_dialog(reader, bank, plan)
    if dialog is not None and order_terms_match(reader.labels(dialog), plan):
        return invoker(reader, dialog, "确认下单")
    return None


def discard_confirmation(reader, bank, plan):
    from .jd_desktop_recovery import dismiss_order_popup, dismiss_order_rejection

    if dismiss_order_rejection(reader, bank):
        return True
    kind = plan.get('kind', 'limit_buy')
    title = '止盈止损确认' if kind in MONITOR_TYPES else f'限价{SIDES[kind]}确认'
    return dismiss_order_popup(reader, bank, expected_title=title)


def payment_page(reader, bank):
    from .jd_desktop import ORDERS_PATH

    pages = list(reader.products((bank,), ORDERS_PATH))
    if len(pages) != 1:
        return None
    page = pages[0][1]
    uia = reader.uia
    title = named(reader, page, "支付密码验证", uia.UIA_TextControlTypeId)
    return (page, title) if title is not None else None


def payment_controls(reader, bank):
    verified = payment_page(reader, bank)
    if verified is None:
        return None
    page, title = verified
    uia = reader.uia
    walker = reader.client.RawViewWalker
    secure_id = reader.client.CreatePropertyCondition(uia.UIA_AutomationIdPropertyId, "pwdShort")
    keypads = [x for x in reader.elements(page, uia.TreeScope_Descendants, secure_id)
               if not x.CurrentIsOffscreen and "jr-aks-sec-keyboard" in x.CurrentClassName.split()
               and re.fullmatch(r"keyboard-panel-\d+", walker.GetParentElement(x).CurrentAutomationId)]
    if len(keypads) == 1:
        keys = {digit: named(reader, keypads[0], digit, uia.UIA_TextControlTypeId) for digit in "0123456789"}
        windows = list(reader.windows())
        if len(windows) == 1 and all(key is not None for key in keys.values()):
            return keys, None, windows[0]

    buttons = reader.client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_ButtonControlTypeId)
    password = reader.client.CreatePropertyCondition(uia.UIA_IsPasswordPropertyId, True)
    parent = walker.GetParentElement(title)
    for _ in range(6):
        if not parent or reader.client.CompareElements(parent, page):
            break
        digits = [x for x in reader.elements(parent, uia.TreeScope_Descendants, buttons)
                  if x.CurrentName in tuple("0123456789") and x.CurrentIsEnabled and not x.CurrentIsOffscreen
                  and x.GetCurrentPropertyValue(uia.UIA_IsInvokePatternAvailablePropertyId)]
        keys = {x.CurrentName: x for x in digits}
        if len(digits) == len(keys) == 10:
            return keys, None, None
        fields = [x for x in reader.elements(parent, uia.TreeScope_Descendants, password)
                  if x.CurrentIsEnabled and not x.CurrentIsOffscreen
                  and x.GetCurrentPropertyValue(uia.UIA_IsValuePatternAvailablePropertyId)]
        if len(fields) == 1:
            value = fields[0].GetCurrentPattern(uia.UIA_ValuePatternId).QueryInterface(uia.IUIAutomationValuePattern)
            if not value.CurrentIsReadOnly:
                return None, value, None
        parent = walker.GetParentElement(parent)
    return None


def enter_payment_pin(reader, bank):
    from .jd_desktop import UI_READ_ERRORS, wait_for
    from .jd_desktop_credentials import payment_pin
    from .jd_desktop_payment_input import click_payment_key

    try:
        pin = payment_pin(bank)
        if pin is None:
            return False
        verified = wait_for(lambda: payment_page(reader, bank), bool, timeout=6)
        if verified is None:
            return False
        controls = payment_controls(reader, bank)
        if controls is None:
            page, _ = verified
            openers = reader.visible_controls(page, "unm-lr-pwd-short-input__keyboard")
            if len(openers) != 1:
                return False
            reader.invoke(openers[0])
            controls = wait_for(lambda: payment_controls(reader, bank), bool, timeout=4)
        if controls is None:
            return False
        keys, field, window = controls
        if field is not None:
            field.SetValue(pin)
            return True
        for index, digit in enumerate(pin):
            if index:
                controls = payment_controls(reader, bank)
                if controls is None or controls[0] is None:
                    return False
                keys, _, window = controls
            if window is None:
                reader.invoke(keys[digit])
            elif not click_payment_key(reader, window, keys[digit]):
                return False
        return True
    except (OSError, *UI_READ_ERRORS):
        # A partially entered password must never be retried automatically.
        return False


def submitted_order_panel(reader, bank, plan):
    from .jd_desktop import ORDERS_PATH

    pages = list(reader.products((bank,), ORDERS_PATH))
    if len(pages) != 1:
        return None
    page = pages[0][1]
    kind = plan.get("kind", "limit_buy")
    title = named(reader, page, "止盈止损提交成功" if kind in MONITOR_TYPES else f"限价{SIDES[kind]}提交成功")
    if title is None:
        return None
    walker = reader.client.RawViewWalker
    parent = walker.GetParentElement(title)
    for _ in range(6):
        if not parent or reader.client.CompareElements(parent, page):
            break
        if order_terms_match(reader.labels(parent), plan):
            return parent
        parent = walker.GetParentElement(parent)
    return None


def return_after_submission(reader, bank, panel):
    from .jd_desktop import UI_READ_ERRORS, retry_ui, wait_for

    def landing_visible():
        try:
            reader.landing_page(bank)
        except ValueError:
            return False
        return True

    if landing_visible():
        return True
    try:
        dismiss = next((control for label in ("完成", "知道了", "关闭", "继续操作")
                        if (control := invoker(reader, panel, label)) is not None), None)
        if dismiss is not None:
            reader.invoke(dismiss)
            if wait_for(landing_visible, bool, timeout=2):
                return True
    except (ValueError, *UI_READ_ERRORS):
        # A success panel can be replaced while locating its close control.
        # Continue recovery with fresh nodes; never repeat the submitted order.
        pass
    try:
        retry_ui(lambda: reader.return_from_orders(bank), '提交成功后返回积存金首页')
    except (ValueError, *UI_READ_ERRORS) as exc:
        logging.getLogger(__name__).warning('京东已显示提交成功，但返回首页失败 (%s)', type(exc).__name__)
    return bool(wait_for(landing_visible, bool))


def confirmation_outcome(reader, bank, plan):
    if (panel := submitted_order_panel(reader, bank, plan)) is not None:
        return "submitted", panel
    if payment_page(reader, bank) is not None:
        return "payment", None
    return None


def confirm(reader, bank, plan, before_click):
    from .jd_desktop import wait_for

    page = verify_form(reader, bank, plan)
    if plan.get("kind") not in MONITOR_TYPES and not retry_enabled(reader, page):
        raise LimitBuyError("京东自动重试已关闭，请重新预填。")
    kind = plan.get("kind", "limit_buy")
    side = SIDES[kind]
    submit = wait_for(lambda: appointment_button(reader, verify_form(reader, bank, plan), kind), bool)
    if submit is None:
        raise LimitBuyError("京东的预约按钮仍不可用，请核对表单和协议。")
    try:
        reader.invoke(submit)
        final_button = wait_for(lambda: confirmation_button(reader, bank, plan), bool, timeout=8)
        if final_button is None:
            raise LimitBuyError(f"未能核实京东限价{side}确认页的触发价、克重、截止或重试状态。")
        before_click()
    except Exception:
        try:
            discard_confirmation(reader, bank, plan)
        except Exception:
            pass
        raise
    reader.invoke(final_button)
    outcome = wait_for(lambda: confirmation_outcome(reader, bank, plan), bool, timeout=8)
    result = {"payment_pin_entered": False}
    if outcome is None:
        return result
    state, panel = outcome
    if state == "payment" and enter_payment_pin(reader, bank):
        result["payment_pin_entered"] = True
        panel = wait_for(lambda: submitted_order_panel(reader, bank, plan), bool, timeout=8)
    if panel is not None:
        result["order_submitted"] = True
        result["returned_home"] = return_after_submission(reader, bank, panel)
        if not result['returned_home']:
            result['message'] = '京东已显示提交成功，但返回积存金主页未通过核实；请勿重复提交，需恢复主页并刷新待成交核实。'
    return result
