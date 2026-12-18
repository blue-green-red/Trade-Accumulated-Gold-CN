"""Read and navigate the signed-in JD Finance desktop app on Windows."""
import ctypes
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import PureWindowsPath
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .jd_live_readonly import PRODUCTS, age, enabled_banks, number, record_failure, record_success
from .jd_order_types import ORDER_KINDS
from .trade_costs import number as fee_number

log = logging.getLogger(__name__)

try:
    from _ctypes import COMError
except ImportError:
    UI_READ_ERRORS = ()
else:
    UI_READ_ERRORS = (COMError,)

UI_RETRY_DELAYS = (0, 1, 2)
WINDOW_NAME = "京东金融"
SW_SHOWNOACTIVATE = 4
SOURCE = "desktop"
PROVIDER = "https://dingpan.jd.com"
PRODUCT_PATH = "/finance-gold/gold-standard/home/"
DISPLAY_PRICE = {"zheshang": "浙商实时金价", "minsheng": "民生实时金价"}
PAYMENT_BANK = {"zheshang": "浙商银行", "minsheng": "民生银行"}
CASH_SOURCE = "jd_desktop_gold_account"
STANDARD_SELL_FEE_RATE = 0.004
ORDERS_PATH = "/fg/limit-trade/home/"
HOLDINGS_PATH = "/fg/revision/hold-detail/"
MARKET_PANELS = {
    "market_buy": ("买入", "bottom-view-wrap-btngroup__btn--buy", "立即买入"),
    "market_sell": ("卖出", "bottom-view-wrap-btngroup__btn--sell", "立即卖出"),
}
BUY_UNIT_MARKERS = ("买入金额", "买入克重")
MARKET_CLOSE_CONTROLS = {
    "market_buy": (BUY_UNIT_MARKERS, "cf-gold-sd-buy-index__close"),
    "market_sell": (("卖出克重(克)",), "cf-gold-citic-sell-index__close"),
}
GRAM_INPUTS = {
    "market_buy": ("cf-gold-sd-buy-index-money__input", "gold-sd-buy"),
    "market_sell": ("cf-gold-citic-sell-index-money__input", "gold-sd-sell"),
}
BUY_GRAM_RULE = re.compile(r"([0-9]+(?:\.[0-9]+)?)克起购，([0-9]+(?:\.[0-9]+)?)克递增")
SELL_WHOLE_RULE = re.compile(r"持仓小于等于([0-9]+(?:\.[0-9]+)?)克需全部卖出")
SELL_COUPON_ROW = "cf-gold-citic-sell-index-coupon"
SELL_COUPON_POPUP = f"{SELL_COUPON_ROW}-popup"
FEE_DISCOUNT = re.compile(r"[0-9](?:\.\d+)?折")
ORDER_TABS = {
    "limit_buy": "限价买入", "limit_sell": "限价卖出",
    "take_profit_stop_loss": "止盈止损", "pending_orders": "等待中",
}
WAITING_TAB = re.compile(r"等待中(?:\((\d+)\))?")
REVIEW_KEY = "jd_desktop_review"
LIMIT_CLAIM_PREFIX = "jd_desktop_limit_claim:"
LIMIT_ORDER_ACTIONS = {f"{operation}_{kind}" for operation in ("prepare", "confirm") for kind in ORDER_KINDS}
AUTO_LIMIT_ACTIONS = {f"execute_{kind}" for kind in ORDER_KINDS} | {"cancel_limit_order"}
REVIEW_QUEUE_SECONDS = 25
DECIMAL = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")


def gram_text(value):
    try:
        grams = Decimal(str(value))
        if grams.is_finite() and 0 < grams < 1000000 and grams == grams.quantize(Decimal("0.0001")):
            return format(grams.normalize(), "f")
    except InvalidOperation:
        pass
    return None


def field_grams(labels):
    if len(labels) == 1 and DECIMAL.fullmatch(labels[0]):
        return Decimal(labels[0].replace(",", ""))
    return None


def sellable_panel_grams(labels):
    values = [match[1] for label in labels
              if (match := re.fullmatch(r"最多(?:可)?卖出\s*([0-9,]+(?:\.[0-9]+)?)\s*克", label))]
    return field_grams(values)


def conditional_tabs(labels):
    tabs = labels[:len(ORDER_TABS)]
    expected = list(ORDER_TABS.values())
    return len(tabs) == len(expected) and tabs[:-1] == expected[:-1] and bool(WAITING_TAB.fullmatch(tabs[-1]))


def buy_gram_rule(labels):
    match = BUY_GRAM_RULE.fullmatch(labels[0]) if labels and len(labels) == 1 else None
    if match:
        minimum, step = map(Decimal, match.groups())
        if gram_text(minimum) and gram_text(step):
            return minimum, step
    return None


def is_jd_process(pid):
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        return bool(kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))) and (
            PureWindowsPath(path.value).name.casefold() == "京东金融.exe"
        )
    finally:
        kernel.CloseHandle(handle)


def product_matches(url, bank, path=PRODUCT_PATH):
    page = urlsplit(url)
    return (
        f"{page.scheme}://{page.netloc}" == PROVIDER
        and page.path == path
        and parse_qs(page.query).get("productSku") == [PRODUCTS[bank][0]]
    )


def value_after(labels, label, *, nonnegative=True):
    if labels.count(label) != 1:
        return None
    index = labels.index(label) + 1
    if index >= len(labels):
        return None
    text = labels[index] if nonnegative else labels[index].removeprefix("+")
    if not DECIMAL.fullmatch(text):
        return None
    return number(text.replace(",", ""), nonnegative)


def parse_cash_panel(labels, bank):
    if labels.count("付款账户") != 1 or sum(labels.count(marker) for marker in BUY_UNIT_MARKERS) != 1:
        return None
    index = labels.index("付款账户") + 1
    payment = labels[index:index + 6]
    if (len(payment) != 6 or payment[:2] != [PAYMENT_BANK[bank], "(余额"]
            or payment[3:] != [")", "买金专户，交易无限额", "立即买入"]):
        return None
    amount = payment[2].removeprefix("¥").removeprefix("￥").strip()
    return number(amount.replace(",", ""), True) if DECIMAL.fullmatch(amount) else None


def empty_waiting_orders(labels):
    return labels == [
        "限价买入", "限价卖出", "止盈止损", "等待中",
        "还没有限价订单哦", "查看交易单历史记录",
    ]


def fee_coupon_discount(labels):
    discounts = [label for label in labels if FEE_DISCOUNT.fullmatch(label)]
    if (len(discounts) == 1 and "手续费优惠" in labels and "暂不使用" not in labels
            and any(label.startswith("有效期至 ") for label in labels)):
        return discounts[0]
    return None


def parse_product(labels, bank, observed_at, cash=None):
    from .jd_desktop_trade import parse_recent_trade
    total = value_after(labels, "持仓克重")
    if total is None:
        raise ValueError("Desktop holdings are not visible")
    cost_labels = [label for label in ("成本均价(元/克)", "整仓均价(元/克)", "持仓均价(元/克)") if label in labels]
    cost_label = cost_labels[0] if len(cost_labels) == 1 else None
    cost = value_after(labels, cost_label) if cost_label else None
    pnl = value_after(labels, "持仓收益(元)", nonnegative=False)
    price = value_after(labels, DISPLAY_PRICE[bank] + "(元/克)")
    sellable = value_after(labels, "可卖克重")
    frozen = value_after(labels, "冻结克重")
    # The Zheshang desktop home holding is sellable; conditional orders reserve
    # their quantities separately in the existing pending-order validation.
    if bank == "zheshang" and sellable is None:
        sellable = total
    if ((sellable or 0) + (frozen or 0)) > total + 0.0001:
        raise ValueError("Inconsistent desktop holdings")
    quote = {"buy_price_cny": price, "sell_price_cny": price, "quoted_at": observed_at,
             "time_basis": "desktop_observation"} if price else None
    fee = fee_number(os.environ.get(f"GOLD_JD_DESKTOP_{bank.upper()}_SELL_FEE_RATE", STANDARD_SELL_FEE_RATE))
    return {
        "source": SOURCE,
        "product_sku": PRODUCTS[bank][0],
        "total_grams": total,
        "sellable_grams": sellable,
        "frozen_grams": frozen,
        "average_cost_cny": cost,
        "average_cost_label": cost_label.removesuffix("(元/克)") if cost_label else None,
        "holding_pnl_cny": pnl,
        "recent_trade": parse_recent_trade(labels,bank,observed_at),
        "cash_cny": cash,
        "cash_source": CASH_SOURCE if cash is not None else "unknown",
        "cash_scope": "bank_gold_electronic_account_not_linked_bank_card" if cash is not None else None,
        "display_price": {"price_cny": price, "observed_at": observed_at} if price else None,
        "quote": quote,
        "sell_fee_rate": fee if fee is not None and fee < 1 else None,
        "coverage": {"account": "available", "cash_balance": "available" if cash is not None else "not_visible",
                     "pending_orders": "not_visible", "quote": "available" if quote else "not_visible",
                     "sellable_grams": "available" if sellable is not None else "not_visible"},
        "component_times": {"account": observed_at, **({"cash_balance": observed_at} if cash is not None else {}),
                            **({"sellable_grams": observed_at} if sellable is not None else {}),
                            **({"quote": observed_at} if quote else {})},
    }


class DesktopReader:
    """Scope data reads and panel navigation to the identified product document."""

    def __init__(self):
        from ctypes import wintypes
        from comtypes.client import CreateObject, GetModule

        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.IsIconic.argtypes = (wintypes.HWND,)
        self.user32.IsIconic.restype = wintypes.BOOL
        self.user32.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
        self.user32.ShowWindowAsync.restype = wintypes.BOOL

        GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia

        self.uia = uia
        self.client = CreateObject(uia.CUIAutomation8, interface=uia.IUIAutomation)
        options = self.client.QueryInterface(uia.IUIAutomation2)
        options.ConnectionTimeout = 1500
        options.TransactionTimeout = 3000

    @staticmethod
    def elements(parent, scope, condition):
        result = parent.FindAll(scope, condition)
        return (result.GetElement(i) for i in range(result.Length))

    def windows(self):
        uia, client = self.uia, self.client
        name = client.CreatePropertyCondition(uia.UIA_NamePropertyId, WINDOW_NAME)
        for window in self.elements(client.GetRootElement(), uia.TreeScope_Children, name):
            if is_jd_process(window.CurrentProcessId):
                yield window

    def products(self, banks, path=PRODUCT_PATH):
        uia, client = self.uia, self.client
        document = client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_DocumentControlTypeId)
        for window in self.windows():
            hwnd = window.CurrentNativeWindowHandle
            if not hwnd or not self.user32.IsIconic(hwnd):
                yield from self.visible_products(window, document, banks, path)
                continue
            if not self.user32.ShowWindowAsync(hwnd, SW_SHOWNOACTIVATE):
                continue

            def restored_products():
                if self.user32.IsIconic(hwnd):
                    return []
                # The embedded web view can rebuild its UI Automation tree on restore.
                fresh_window = client.ElementFromHandle(hwnd)
                return list(self.visible_products(fresh_window, document, banks, path))

            pages = wait_for(restored_products, bool)
            if pages:
                yield from pages

    def visible_products(self, window, document, banks, path):
        uia = self.uia
        for page in self.elements(window, uia.TreeScope_Descendants, document):
            url = page.GetCurrentPropertyValue(uia.UIA_ValueValuePropertyId)
            if not isinstance(url, str):
                continue
            bank = next((bank for bank in banks if product_matches(url, bank, path)), None)
            if bank is not None and not page.CurrentIsOffscreen:
                yield bank, page

    def labels(self, page, *, include_offscreen=False):
        uia = self.uia
        static_text = self.client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_TextControlTypeId)
        return [item.CurrentName.strip().replace("（", "(").replace("）", ")")
                for item in self.elements(page, uia.TreeScope_Descendants, static_text)
                if (include_offscreen or not item.CurrentIsOffscreen) and item.CurrentName]

    def dialogs(self, page):
        uia = self.uia
        window_type = self.client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_WindowControlTypeId)
        return [dialog for dialog in self.elements(page, uia.TreeScope_Descendants, window_type)
                if not dialog.CurrentIsOffscreen]

    def read(self, banks, observed_at):
        output = {}
        for bank, page in self.products(banks):
            try:
                labels = self.labels(page)
                dialogs = [self.labels(dialog) for dialog in self.dialogs(page)]
                cash = parse_cash_panel(dialogs[0], bank) if len(dialogs) == 1 else None
                for dialog in dialogs:
                    # Modal contents can repeat labels from the product page.
                    start = next((i for i in range(len(labels)) if labels[i:i+len(dialog)] == dialog), None)
                    if start is not None:
                        del labels[start:start+len(dialog)]
                output[bank] = parse_product(labels, bank, observed_at, cash)
            except ValueError:
                continue
        return output

    def product_page(self, bank):
        pages = list(self.products((bank,)))
        if len(pages) != 1:
            raise ValueError("Open the intended bank's gold product in JD Finance")
        return pages[0][1]

    def landing_page(self, bank):
        page = self.product_page(bank)
        if (self.dialogs(page) or list(self.products((bank,), ORDERS_PATH))
                or list(self.products(tuple(PRODUCTS), HOLDINGS_PATH))):
            raise ValueError("A dialog is already open")
        labels = self.labels(page)
        if labels.count("持仓克重") != 1 or labels.count(DISPLAY_PRICE[bank] + "(元/克)") != 1:
            raise ValueError("The gold product landing page is not visible")
        return page

    def invoke(self, item):
        uia = self.uia
        pattern = item.GetCurrentPattern(uia.UIA_InvokePatternId)
        pattern.QueryInterface(uia.IUIAutomationInvokePattern).Invoke()

    def open_buy_panel(self, bank):
        """Open the product landing page's Buy panel to view its payment options."""
        self.open_market_panel(bank, "market_buy")

    def open_market_panel(self, bank, action):
        label, class_name, _ = MARKET_PANELS[action]
        uia = self.uia
        page = self.landing_page(bank)
        edits = self.client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_EditControlTypeId)
        if any(not item.CurrentIsOffscreen for item in self.elements(page, uia.TreeScope_Descendants, edits)):
            raise ValueError("A form is already open")
        name = self.client.CreatePropertyCondition(uia.UIA_NamePropertyId, label)
        buttons = [
            item for item in self.elements(page, uia.TreeScope_Descendants, name)
            if item.CurrentControlType == uia.UIA_ButtonControlTypeId
            and item.CurrentIsEnabled and not item.CurrentIsOffscreen
            and class_name in item.CurrentClassName.split()
        ]
        if len(buttons) != 1:
            raise ValueError("Cannot identify one market panel opener")
        self.invoke(buttons[0])

    def market_dialog(self, bank, action):
        pages = list(self.products((bank,)))
        if len(pages) != 1:
            return None
        dialogs = self.dialogs(pages[0][1])
        if len(dialogs) != 1:
            return None
        labels = self.labels(dialogs[0])
        markers, _ = MARKET_CLOSE_CONTROLS[action]
        if MARKET_PANELS[action][2] in labels and sum(labels.count(marker) for marker in markers) == 1:
            return dialogs[0]
        return None

    def market_panel_visible(self, bank, action):
        return self.market_dialog(bank, action) is not None

    def buy_weight_choice(self, bank):
        dialog = self.market_dialog(bank, "market_buy")
        if dialog is None:
            return None, False
        uia = self.uia
        condition = self.client.CreatePropertyCondition(uia.UIA_NamePropertyId, "克重")
        walker = self.client.RawViewWalker
        matches = []
        for item in self.elements(dialog, uia.TreeScope_Descendants, condition):
            if item.CurrentControlType != uia.UIA_TextControlTypeId or item.CurrentIsOffscreen:
                continue
            tab = walker.GetParentElement(item)
            tab_group = walker.GetParentElement(tab)
            if (tab.CurrentIsEnabled and not tab.CurrentIsOffscreen
                    and tab.GetCurrentPropertyValue(uia.UIA_IsInvokePatternAvailablePropertyId)
                    and "cf-gold-sd-buy-index-money__title-select" in tab_group.CurrentClassName.split()
                    and self.labels(tab) == ["克重"] and self.labels(tab_group) == ["金额", "克重"]):
                matches.append(tab)
        if len(matches) != 1:
            return None, False
        tab = matches[0]
        selected = "buy-select" in tab.CurrentClassName.split() and "买入克重" in self.labels(dialog)
        return tab, selected

    def close_buy_panel(self, bank):
        self.close_market_panel(bank, "market_buy")

    def close_market_panel(self, bank, action):
        _, class_name = MARKET_CLOSE_CONTROLS[action]
        dialog = self.market_dialog(bank, action)
        if dialog is None:
            raise ValueError("The market panel cannot be identified")
        uia = self.uia
        condition = self.client.CreatePropertyCondition(uia.UIA_ClassNamePropertyId, class_name)
        matches = [item for item in self.elements(dialog, uia.TreeScope_Descendants, condition)
                   if item.CurrentIsEnabled and not item.CurrentIsOffscreen]
        if len(matches) != 1:
            raise ValueError("The market panel close control cannot be identified")
        self.invoke(matches[0])
        if not wait_for(lambda: not self.market_panel_visible(bank, action), bool):
            raise ValueError("Could not verify the market panel was closed")

    def return_from_sell_panel(self, bank):
        """Discard a recognized market sell form before supplemental collection."""
        if self.market_panel_visible(bank, "market_sell"):
            self.close_market_panel(bank, "market_sell")

    def open_orders_panel(self, bank):
        page = self.landing_page(bank)
        uia = self.uia
        condition = self.client.CreatePropertyCondition(uia.UIA_ClassNamePropertyId, "bottom-view-wrap__config-dl")
        matches = [item for item in self.elements(page, uia.TreeScope_Descendants, condition)
                   if item.CurrentIsEnabled and not item.CurrentIsOffscreen
                   and (labels := self.labels(item))[-1:] == ["条件单"]
                   and (len(labels) == 1 or len(labels) == 2 and labels[0].isdigit())]
        if len(matches) != 1:
            raise ValueError("Cannot identify one conditional order viewer")
        self.invoke(matches[0])

    def open_waiting_orders(self, bank):
        self.open_order_tab(bank, "等待中")

    def order_tab(self, bank, label):
        pages = list(self.products((bank,), ORDERS_PATH))
        if len(pages) != 1:
            return None
        _, page = pages[0]
        uia = self.uia
        labels = self.labels(page)
        if not conditional_tabs(labels) or self.dialogs(page):
            return None
        actual = labels[len(ORDER_TABS) - 1] if label == "等待中" else label
        condition = self.client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_TextControlTypeId)
        links = [item for item in self.elements(page, uia.TreeScope_Descendants, condition)
                 if not item.CurrentIsOffscreen and item.CurrentName.strip().replace("（", "(").replace("）", ")") == actual]
        # conditional_tabs verifies the page's leading navigation labels. The first
        # matching text is its tab; later matches can be the selected monitor type.
        if not links:
            return None
        parent = self.client.RawViewWalker.GetParentElement(links[0])
        if (not parent.CurrentIsEnabled
                or parent.CurrentIsOffscreen
                or not parent.GetCurrentPropertyValue(uia.UIA_IsInvokePatternAvailablePropertyId)
                or self.labels(parent) != [actual]):
            return None
        return parent

    def open_order_tab(self, bank, label):
        tab = wait_for(lambda: self.order_tab(bank, label), lambda item: item is not None)
        if tab is None:
            raise ValueError("Cannot identify one conditional order tab")
        if "active" not in tab.CurrentClassName.split():
            self.invoke(tab)

    def order_tab_active(self, bank, label):
        tab = self.order_tab(bank, label)
        return tab is not None and "active" in tab.CurrentClassName.split()

    def visible_controls(self, scope, class_name):
        uia = self.uia
        condition = self.client.CreatePropertyCondition(uia.UIA_IsInvokePatternAvailablePropertyId, True)
        return [item for item in self.elements(scope, uia.TreeScope_Descendants, condition)
                if item.CurrentIsEnabled and not item.CurrentIsOffscreen
                and class_name in item.CurrentClassName.split()]

    def sell_coupon_row(self, bank):
        pages = list(self.products((bank,)))
        if len(pages) != 1:
            return None
        dialogs = self.dialogs(pages[0][1])
        if len(dialogs) != 1 or "立即卖出" not in self.labels(dialogs[0]):
            return None
        rows = [row for row in self.visible_controls(dialogs[0], SELL_COUPON_ROW)
                if self.labels(row).count("优惠") == 1]
        return rows[0] if len(rows) == 1 else None

    def sell_coupon_picker(self, bank):
        pages = list(self.products((bank,)))
        if len(pages) != 1:
            return None
        dialogs = self.dialogs(pages[0][1])
        if len(dialogs) != 2 or not any({"立即卖出", "卖出克重(克)"} <= set(self.labels(dialog)) for dialog in dialogs):
            return None
        sheets = [sheet for sheet in dialogs
                  if f"{SELL_COUPON_POPUP}__sheet" in sheet.CurrentClassName.split()
                  and self.labels(sheet)[:1] == ["请选择优惠"]]
        return sheets[0] if len(sheets) == 1 else None

    def select_sell_coupon(self, bank):
        picker = self.sell_coupon_picker(bank)
        if picker is not None:
            return self.apply_sell_coupon(bank, picker)
        row = wait_for(lambda: self.sell_coupon_row(bank), lambda item: item is not None)
        if row is None:
            return "needs_review"
        labels = self.labels(row)
        counts = [int(label.removesuffix("项优惠")) for label in labels if re.fullmatch(r"\d+项优惠", label)]
        if counts == [0]:
            return "none"
        if "暂不使用" not in labels and any(label.startswith("手续费") and
                FEE_DISCOUNT.fullmatch(label.removeprefix("手续费")) for label in labels):
            return "applied"
        if "暂不使用" not in labels or len(counts) != 1:
            return "needs_review"

        self.invoke(row)
        picker = wait_for(lambda: self.sell_coupon_picker(bank), lambda item: item is not None)
        if picker is None or counts != [1]:
            return "needs_review"
        return self.apply_sell_coupon(bank, picker)

    def apply_sell_coupon(self, bank, picker):
        items = self.visible_controls(picker, f"{SELL_COUPON_POPUP}__item")
        unused = f"{SELL_COUPON_POPUP}__unused"
        selected = f"{SELL_COUPON_POPUP}__item--selected"
        candidates = [item for item in items if unused not in item.CurrentClassName.split()]
        unselected = [item for item in items if {unused, selected} <= set(item.CurrentClassName.split())]
        if len(unselected) != 1 or len(candidates) != 1:
            return "needs_review"
        discount = fee_coupon_discount(self.labels(candidates[0]))
        if discount is None:
            return "needs_review"
        self.invoke(candidates[0])
        row = wait_for(lambda: self.sell_coupon_row(bank),
                       lambda item: item is not None and f"手续费{discount}" in self.labels(item))
        return "applied" if row is not None else "needs_review"

    def open_review(self, bank, action):
        if action == "market_buy" and self.buy_weight_choice(bank)[1]:
            return "grams"
        if action == "market_sell" and (self.market_panel_visible(bank, action)
                                        or self.sell_coupon_picker(bank) is not None):
            return self.select_sell_coupon(bank)
        if action in MARKET_PANELS:
            self.open_market_panel(bank, action)
            ready = wait_for(lambda: self.market_panel_visible(bank, action), bool)
        else:
            label = ORDER_TABS[action]
            self.open_orders_panel(bank)
            self.open_order_tab(bank, label)
            ready = wait_for(lambda: self.order_tab_active(bank, label), bool)
        if not ready:
            raise ValueError("Requested review page could not be verified")
        if action == "market_buy":
            self.select_buy_weight(bank)
            return "grams"
        if action == "market_sell":
            return self.select_sell_coupon(bank)

    def select_buy_weight(self, bank):
        choice = wait_for(lambda: self.buy_weight_choice(bank), lambda value: value[0] is not None)
        if choice is None:
            raise ValueError("The buy weight tab could not be identified")
        tab, selected = choice
        if not selected:
            self.invoke(tab)
            if not wait_for(lambda: self.buy_weight_choice(bank)[1], bool):
                raise ValueError("The buy weight mode could not be verified")

    def gram_field(self, bank, action):
        dialog = self.market_dialog(bank, action)
        if dialog is None or (action == "market_buy" and "买入克重" not in self.labels(dialog)):
            raise ValueError("The verified gram form is unavailable")
        field_class, _ = GRAM_INPUTS[action]
        fields = self.visible_controls(dialog, f"{field_class}-con")
        if len(fields) != 1:
            raise ValueError("The gram input is unavailable")
        return dialog, fields[0]

    def numeric_key(self, bank, action, character):
        field_class, keyboard = GRAM_INPUTS[action]
        try:
            _, field = self.gram_field(bank, action)
        except ValueError:
            return None
        if f"{field_class}-con--focus" not in field.CurrentClassName.split():
            return None
        uia = self.uia
        walker = self.client.RawViewWalker
        matches = []
        for key in self.visible_controls(self.product_page(bank), f"{keyboard}-key"):
            if key.CurrentControlType != uia.UIA_ButtonControlTypeId or key.CurrentName != character:
                continue
            wrapper = walker.GetParentElement(key)
            container = walker.GetParentElement(wrapper)
            if f"{keyboard}-number-keyboard" in container.CurrentClassName.split():
                matches.append(key)
        return matches[0] if len(matches) == 1 else None

    def form_price_matches(self, bank, action, plan):
        dialog = self.market_dialog(bank, action)
        if dialog is None:
            return False
        price = value_after(self.labels(dialog), DISPLAY_PRICE[bank] + "(元/克)")
        if not price:
            return False
        if "minimum_price_cny" in plan and price < plan["minimum_price_cny"]:
            return False
        condition, limit = plan["price_condition"], plan["price_cny"]
        if condition == "at_or_below":
            return price <= limit
        if condition == "at_or_above":
            return price >= limit
        return condition in ("reference", "none")

    def prepare_market_order(self, bank, plan):
        action = f'market_{plan["action"]}'
        grams = Decimal(plan["grams"])
        self.landing_page(bank)

        def reject(status):
            self.close_market_panel(bank, action)
            return {"status": status}

        try:
            coupon = self.open_review(bank, action)
            if self.sell_coupon_picker(bank) is not None:
                return {"status": "coupon_required"}
            dialog, field = self.gram_field(bank, action)
            labels = self.labels(dialog)
            initial = self.labels(field)
            if not self.form_price_matches(bank, action, plan):
                return reject("price_unmet")
            if action == "market_buy":
                rule = buy_gram_rule(initial)
                if rule is None:
                    return reject("quantity_unavailable")
                minimum, step = rule
                if grams < minimum or (grams - minimum) % step:
                    return reject("quantity_unavailable")
                cash = parse_cash_panel(labels, bank)
                price = value_after(labels, DISPLAY_PRICE[bank] + "(元/克)")
                if cash is None or not price or grams * Decimal(str(price)) > Decimal(str(cash)):
                    return reject("cash_unavailable")
            else:
                whole = field_grams(initial)
                rules = [match for label in labels if (match := SELL_WHOLE_RULE.match(label))]
                if whole is None or grams > whole or (rules and whole <= Decimal(rules[0][1]) and grams != whole):
                    return reject("quantity_unavailable")
                if grams == whole:
                    return {"status": "prepared", "coupon": coupon}
                prefix, _ = GRAM_INPUTS[action]
                clear = self.visible_controls(dialog, f"{prefix}-clear")
                if len(clear) != 1:
                    return reject("quantity_unavailable")
                self.invoke(clear[0])
                dialog, field = self.gram_field(bank, action)
                if field_grams(self.labels(field)) is not None:
                    raise ValueError("The default quantity did not clear")

            self.invoke(field)
            for index, character in enumerate(plan["grams"]):
                key = wait_for(lambda: self.numeric_key(bank, action, character), lambda item: item is not None)
                if key is None:
                    raise ValueError("The numeric keypad could not be verified")
                self.invoke(key)
                expected = plan["grams"][:index + 1]
                if not wait_for(lambda: self.gram_input_labels(bank, action),
                                lambda current: current == [expected]):
                    raise ValueError("The number typed into the gram field could not be verified")
            if not self.form_price_matches(bank, action, plan):
                return reject("price_unmet")
            if action == "market_buy":
                budget = Decimal(str(cash))
                if not wait_for(lambda: self.buy_payable(bank), lambda total: total is not None and 0 < total <= budget):
                    return reject("cash_unavailable")
            return {"status": "prepared", **({"coupon": coupon} if action == "market_sell" else {})}
        except Exception:
            # Only this method opens the draft and writes its digits. Discard partial
            # input before leaving it next to the client's trade button.
            try:
                self.close_market_panel(bank, action)
            except Exception:
                pass
            raise

    def gram_input_labels(self, bank, action):
        try:
            _, field = self.gram_field(bank, action)
        except ValueError:
            return None
        return self.labels(field)

    def buy_payable(self, bank):
        dialog = self.market_dialog(bank, "market_buy")
        if dialog is None:
            return None
        labels = self.labels(dialog)
        if labels.count("预计支付") != 1:
            return None
        value = labels[labels.index("预计支付") + 1:][:1]
        if not value or not value[0].endswith("元"):
            return None
        return field_grams([value[0].removesuffix("元").strip()])

    def read_sellable_grams(self, bank):
        if not self.market_panel_visible(bank, "market_sell"):
            self.open_market_panel(bank, "market_sell")
        try:
            def read_available():
                dialog = self.market_dialog(bank, "market_sell")
                return sellable_panel_grams(self.labels(dialog)) if dialog is not None else None

            return wait_for(
                read_available,
                lambda value: value is not None and value >= 0,
            )
        finally:
            self.close_market_panel(bank, "market_sell")

    def read_conditional_sellable_grams(self, bank):
        from .jd_desktop_limit_buy import order_page

        self.open_review(bank, "take_profit_stop_loss")
        try:
            def read():
                labels = self.labels(order_page(self, bank, "stop_loss"))
                displayed = [label.removeprefix("最多可卖出").removesuffix("克") for label in labels
                             if label.startswith("最多可卖出") and label.endswith("克")]
                return field_grams(displayed)

            return wait_for(read, lambda grams: grams is not None and grams >= 0)
        finally:
            self.return_from_orders(bank)

    def waiting_page(self, bank):
        pages = list(self.products((bank,), ORDERS_PATH))
        if len(pages) == 1 and self.order_tab_active(bank, "等待中"):
            return pages[0][1]
        return None

    def read_pending_orders(self, bank):
        from .jd_desktop_cancel import pending_orders

        page = self.waiting_page(bank)
        return pending_orders(self.labels(page), bank) if page is not None else None

    def close_orders_panel(self, bank):
        waiting = list(self.products(tuple(PRODUCTS), ORDERS_PATH))
        if not waiting or any(owner != bank or not conditional_tabs(self.labels(page)) or self.dialogs(page)
                              for owner, page in waiting):
            raise ValueError("Cannot safely identify the conditional order stack being closed")
        self.invoke_back()

    def invoke_back(self, *, exclude_page=None):
        uia = self.uia
        name = self.client.CreatePropertyCondition(uia.UIA_NamePropertyId, "返回")
        matches = [item for window in self.windows()
                   for item in self.elements(window, uia.TreeScope_Descendants, name)
                   if item.CurrentControlType == uia.UIA_ButtonControlTypeId
                   and item.CurrentIsEnabled and not item.CurrentIsOffscreen]
        if exclude_page is not None:
            # The embedded holding document exposes its own Back as well as
            # the desktop navigation bar. Only the latter pops the view.
            inner = list(self.elements(exclude_page, uia.TreeScope_Descendants, name))
            matches = [item for item in matches
                       if not any(self.client.CompareElements(item, child) for child in inner)]
        if len(matches) != 1:
            raise ValueError("Cannot identify one back control")
        self.invoke(matches[0])

    def holding_page(self, bank):
        pages = list(self.products(tuple(PRODUCTS), HOLDINGS_PATH))
        if not pages:
            return None
        if (len(pages) != 1 or pages[0][0] != bank or self.dialogs(pages[0][1])
                or list(self.products(tuple(PRODUCTS), ORDERS_PATH))):
            raise ValueError("无法唯一确认持仓明细页或存在弹窗")
        return pages[0][1]

    def close_holdings(self, bank):
        page = self.holding_page(bank)
        if page is None:
            return
        self.invoke_back(exclude_page=page)
        if not wait_for(lambda: self.holding_page(bank) is None, bool):
            raise ValueError("持仓明细未退出")

    def holdings_entry(self, bank):
        from .jd_desktop_limit_buy import invoker, named

        home = self.landing_page(bank)
        labels = self.labels(home)
        index = labels.index("持仓克重")
        if labels.count("明细") != 1 or labels[index + 2:index + 3] != ["明细"]:
            raise ValueError("持仓克重旁未找到明细入口")
        entry = named(self, home, "明细", self.uia.UIA_TextControlTypeId)
        if entry is None or not entry.CurrentIsEnabled:
            raise ValueError("持仓明细入口不可用")
        return entry, invoker(self, home, "明细")

    def refresh_holdings(self, bank):
        """One detail round trip per collection, never per internal read."""
        from .jd_desktop_input import click_element

        # A previous interrupted detail page can itself be stale.
        self.close_holdings(bank)
        self.return_from_sell_panel(bank)
        if self.market_panel_visible(bank, "market_buy"):
            self.close_buy_panel(bank)

        def detail_grams():
            page = self.holding_page(bank)
            if page is None:
                return None
            labels = self.labels(page)
            return value_after(labels, "浙商持仓克重")

        entry, control = self.holdings_entry(bank)
        try:
            opened = False
            if control is not None:
                self.invoke(control)
                # Some JD builds expose Invoke on a text wrapper but ignore it.
                opened = wait_for(lambda: self.holding_page(bank) is not None, bool)
                if not opened:
                    entry, _ = self.holdings_entry(bank)
            if not opened:
                windows = list(self.windows())
                if len(windows) != 1 or not click_element(self, windows[0], entry):
                    raise ValueError("持仓明细入口无法安全点击")
            total = wait_for(detail_grams, lambda value: value is not None)
            if total is None:
                raise ValueError("持仓明细克重未就绪")
        finally:
            self.close_holdings(bank)
        self.landing_page(bank)
        return total

    def return_from_orders(self, bank):
        # JD can leave multiple visible documents for stacked order views. Use
        # the unique Back control once per observed decrease, never an arbitrary
        # document index or repeated clicks without a verified navigation result.
        for _ in range(8):
            pages = list(self.products((bank,), ORDERS_PATH))
            if not pages:
                return
            if any(owner != bank or not conditional_tabs(self.labels(page)) for owner, page in pages):
                raise ValueError("The conditional order page cannot be safely closed")
            if any(self.dialogs(page) for _, page in pages):
                from .jd_desktop_recovery import dismiss_order_popup

                if len(pages) != 1 or not dismiss_order_popup(self, bank):
                    raise ValueError('The conditional order popup could not be safely dismissed')
                pages = list(self.products((bank,), ORDERS_PATH))
                if not pages:
                    self.landing_page(bank)
                    return
                if len(pages) != 1 or self.dialogs(pages[0][1]) or not conditional_tabs(self.labels(pages[0][1])):
                    raise ValueError('The conditional order popup is still present')
            count = len(pages)
            self.close_orders_panel(bank)
            remaining = wait_for(lambda: list(self.products((bank,), ORDERS_PATH)),
                                 lambda current: len(current) < count)
            if remaining is None:
                raise ValueError("Conditional order Back did not reduce the page stack")
            if not remaining:
                if not wait_for(lambda: len(list(self.products((bank,)))) == 1, bool):
                    raise ValueError("Could not verify the gold product page after returning")
                return
        raise ValueError("Conditional order recovery reached the page stack limit")

    def refresh_panels(self, bank):
        """Fetch supplemental data and return to the landing page when possible."""
        values = {}
        now = lambda: datetime.now(timezone.utc).isoformat()

        def read_cash():
            self.return_from_orders(bank)
            self.return_from_sell_panel(bank)
            buy_already_open = self.market_panel_visible(bank, "market_buy")
            if not buy_already_open:
                self.open_buy_panel(bank)
            try:
                snapshot = wait_for(lambda: self.read((bank,), now()).get(bank, {}),
                                    lambda result: result.get("cash_cny") is not None)
                if snapshot and snapshot.get("cash_cny") is not None:
                    values["cash"] = (snapshot["cash_cny"], snapshot["component_times"]["cash_balance"])
                if not buy_already_open:
                    self.select_buy_weight(bank)
                    rule = wait_for(lambda: buy_gram_rule(self.gram_input_labels(bank, "market_buy")), bool)
                    if rule:
                        minimum, step = map(float, rule)
                        values["buy_gram_rule"] = ({"minimum_grams": minimum, "step_grams": step}, now())
            finally:
                if wait_for(lambda: self.market_panel_visible(bank, "market_buy"), bool):
                    self.close_buy_panel(bank)
                    wait_for(lambda: not self.market_panel_visible(bank, "market_buy"), bool)

        opening_orders = False

        def read_orders():
            nonlocal opening_orders
            def capture():
                pending = self.read_pending_orders(bank)
                if pending is not None:
                    values.update(orders=now(), pending_orders=pending)
                    return True
                return False

            # An Invoke can succeed just before UI Automation reports a transient error.
            page_is_open = bool(list(self.products((bank,), ORDERS_PATH)))
            if page_is_open and not opening_orders:
                try:
                    capture()
                finally:
                    self.return_from_orders(bank)
                return
            if not page_is_open:
                self.return_from_sell_panel(bank)
                opening_orders = True
                self.open_orders_panel(bank)
            try:
                if wait_for(lambda: list(self.products((bank,), ORDERS_PATH)), bool):
                    self.open_waiting_orders(bank)
                    wait_for(capture, bool)
            finally:
                self.return_from_orders(bank)

        def capture_component(component, key, read):
            failure = None

            def attempt():
                nonlocal failure
                try:
                    read()
                except ValueError as exc:
                    failure = str(exc)
                    return False
                failure = None
                return key in values

            try:
                retry_ui(attempt, component, ready=bool)
            except UI_READ_ERRORS as exc:
                failure = type(exc).__name__
            if key not in values:
                log.warning("京东桌面 %s %s未核实 (%s)", bank, component, failure or "页面未返回可核对数据")
            elif failure:
                values['returned_home'] = False
                log.warning('京东桌面 %s %s已读取，但页面清理失败 (%s)', bank, component, failure)

        capture_component("余额", "cash", read_cash)
        capture_component("条件单", "orders", read_orders)
        return values


def retry_ui(read, component, *, ready=None):
    """Retry transient UI Automation errors while the refresh request stays in flight."""
    for attempt, delay in enumerate(UI_RETRY_DELAYS, start=1):
        if delay:
            time.sleep(delay)
        final = attempt == len(UI_RETRY_DELAYS)
        try:
            result = read()
        except UI_READ_ERRORS as exc:
            log.warning("京东桌面%s第%d次读取失败 (%s, HRESULT=%s)", component, attempt,
                        type(exc).__name__, getattr(exc, "hresult", None))
            if final:
                raise
        else:
            if ready is None or ready(result) or final:
                return result


def wait_for(read, ready, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = read()
            if ready(result):
                return result
        except UI_READ_ERRORS:
            # The app can replace accessibility nodes while rerendering a form.
            pass
        time.sleep(0.25)
    return None


def review_state(conn):
    row = conn.execute("SELECT value FROM state WHERE key=?", (REVIEW_KEY,)).fetchone()
    return json.loads(row[0]) if row else {}


def write_review(conn, value, now, key=REVIEW_KEY):
    conn.execute("INSERT INTO state(key,value,updated_at) VALUES(?,?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                 (key, json.dumps(value), now.isoformat()))
    from .jd_execution_journal import request_event
    if key == REVIEW_KEY:
        request_event(conn,value,now.isoformat())
    elif key.startswith('jd_desktop_auto_mutation:'):
        request_event(conn,value,now.isoformat(),key.split(':',1)[1],kind='mutation')


def limit_claim_key(bank, plan):
    kind = plan.get("kind", "limit_buy")
    suffix = "" if kind == "limit_buy" else ":sell" if kind == "limit_sell" else ":" + kind
    return LIMIT_CLAIM_PREFIX + bank + suffix


def limit_confirmed(conn, bank, plan, *, advice_id=None, now=None, automatic=False):
    claim = conn.execute("SELECT value,updated_at FROM state WHERE key=?", (limit_claim_key(bank, plan),)).fetchone()
    value = json.loads(claim[0]) if claim else {}
    previous = value.get('plan', {})
    same = (all(previous.get(key) == plan[key] for key in ("price", "grams", "deadline"))
            and previous.get("loss_price") == plan.get("loss_price"))
    if not same:
        return False
    from .jd_desktop_submission import released_for_new_advice

    return not released_for_new_advice(conn, bank, value, claim[1], advice_id, now or datetime.now(timezone.utc),
                                       automatic=automatic)


def request_review(conn, bank, action, *, advice_id=None, order_index=None, draft_id=None):
    if not isinstance(action, str) or action not in MARKET_PANELS.keys() | ORDER_TABS.keys() | LIMIT_ORDER_ACTIONS:
        raise ValueError("请选择有效的京东核对入口")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        now = datetime.now(timezone.utc)
        if bank not in enabled_banks(conn):
            raise ValueError("此银行账户未启用")
        old = review_state(conn)
        if ((old.get("status") == "queued" and age(old.get("requested_at"), now) < REVIEW_QUEUE_SECONDS)
                or (old.get("status") == "opening" and age(old.get("started_at"), now) < 60)):
            raise RuntimeError("京东正在打开另一个页面")
        value = {"id": uuid4().hex, "bank": bank, "action": action,
                 "status": "queued", "requested_at": now.isoformat()}
        if action in LIMIT_ORDER_ACTIONS and action.startswith("prepare_"):
            if type(advice_id) is not int or type(order_index) is not int:
                raise ValueError("请选择具体的 AI 限价单。")
            from .jd_desktop_limit_buy import current_plan
            plan = current_plan(conn, bank, advice_id, order_index, now, kind=action.removeprefix("prepare_"))
            if limit_confirmed(conn, bank, plan, advice_id=advice_id, now=now):
                raise ValueError("已发送过预约确认，请先查看京东待成交记录。")
            value.update(advice_id=advice_id, order_index=order_index, plan=plan)
        elif action in LIMIT_ORDER_ACTIONS:
            if (old.get("id") != draft_id or old.get("bank") != bank or old.get("status") != "prepared"
                    or old.get("action") != action.replace("confirm_", "prepare_", 1)
                    or not 0 <= age(old.get("finished_at"), now) < 90):
                raise ValueError("京东草稿已更新或超时，请重新预填。")
            value.update(advice_id=old["advice_id"], order_index=old["order_index"], plan=old["plan"])
        write_review(conn, value, now)
    return value


def process_review(conn, reader, *, auto_limit_orders=False, armed_at=None):
    if review_state(conn).get("status") != "queued":
        return False
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        value = review_state(conn)
        if value.get("status") != "queued":
            return False
        now = datetime.now(timezone.utc)
        if age(value["requested_at"], now) >= REVIEW_QUEUE_SECONDS or value["bank"] not in enabled_banks(conn):
            write_review(conn, {**value, "status": "expired"}, now)
            return False
        if value["action"] in AUTO_LIMIT_ACTIONS and (
                not auto_limit_orders or armed_at and value["requested_at"] < armed_at):
            write_review(conn, {**value, "status": "expired"}, now)
            return False
        if value['action'] in AUTO_LIMIT_ACTIONS:
            from .jd_desktop_control import request_current

            if not request_current(conn, value):
                write_review(conn, {**value, 'status': 'cancelled', 'message': '自动挂撤开关已变化'}, now)
                return False
        value.update(status="opening", started_at=now.isoformat())
        write_review(conn, value, now)
    if value["action"] == "cancel_limit_order":
        from .jd_desktop_auto_orders import record_mutation
        from .jd_desktop_cancel import (
            cancel, cancellation_plan, claim_key as cancel_claim_key, claim_blocks, discard_cancellation_confirmation,
        )

        bank = value["bank"]
        plan = value["plan"]
        claim_key = cancel_claim_key(bank, plan)
        claimed = False
        started = False

        def claim_cancellation():
            nonlocal claimed
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                at = datetime.now(timezone.utc)
                from .jd_desktop_control import request_current

                if not request_current(conn, value):
                    raise ValueError('自动挂撤已关闭或已重新开启，请使用新的分析建议。')
                latest = cancellation_plan(conn, bank, value["advice_id"], value["order_index"], at)
                if (latest != plan or review_state(conn).get("id") != value["id"]
                        or claim_blocks(conn, bank, plan, value['advice_id'])):
                    raise ValueError("撤单参数已变更或已发起撤销。")
                write_review(conn, {"plan": plan, "request_id": value["id"]}, at, claim_key)
                record_mutation(conn, value, at)
            claimed = True

        try:
            if plan != cancellation_plan(conn, bank, value["advice_id"], value["order_index"], now):
                raise ValueError("撤单参数已变更。")
            retry_ui(lambda: reader.landing_page(bank), "撤单前的积存金首页")
            started = True
            value.update(cancel(reader, bank, plan, claim_cancellation))
            value["status"] = "order_removed" if value["order_removed_from_pending"] else (
                "confirmation_requested" if claimed else "unverified"
            )
        except Exception as exc:
            value["status"] = "confirmation_requested" if claimed else "unverified"
            if isinstance(exc, ValueError):
                value["message"] = str(exc)
            if started and not claimed:
                try:
                    discard_cancellation_confirmation(reader, bank)
                    reader.return_from_orders(bank)
                    value["returned_home"] = True
                except Exception:
                    pass
        value["mutation_claimed"] = claimed
        value["refresh_required"] = started
    elif value["action"] in LIMIT_ORDER_ACTIONS | AUTO_LIMIT_ACTIONS:
        from .jd_desktop_limit_buy import LimitBuyError, confirm, current_plan, prepare

        operation, kind = value["action"].split("_", 1)
        automatic = operation == "execute"
        confirming = operation in ("confirm", "execute")
        claimed = False
        started = not automatic

        def claim_confirmation():
            nonlocal claimed
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                at = datetime.now(timezone.utc)
                if automatic:
                    from .jd_desktop_control import request_current

                    if not request_current(conn, value):
                        raise LimitBuyError('自动挂撤已关闭或已重新开启，请使用新的分析建议。')
                latest = current_plan(conn, value["bank"], value["advice_id"], value["order_index"], at,
                                      kind=kind, automatic=automatic)
                if plan != latest or review_state(conn).get("id") != value["id"]:
                    raise LimitBuyError("京东草稿参数已更新，请重新预填。")
                key = limit_claim_key(value["bank"], plan)
                if limit_confirmed(conn, value["bank"], plan, advice_id=value['advice_id'], now=at, automatic=automatic):
                    raise LimitBuyError("已发送过预约确认，请先查看京东待成交记录。")
                write_review(conn, {"plan": plan, "request_id": value["id"]}, at, key)
                if automatic:
                    from .jd_desktop_auto_orders import record_mutation

                    record_mutation(conn, value, at)
            claimed = True

        try:
            plan = current_plan(conn, value["bank"], value["advice_id"], value["order_index"], now,
                                kind=kind, automatic=automatic)
            if plan != value["plan"]:
                raise LimitBuyError("京东草稿参数已变化，请重新预填。")
            if confirming and limit_confirmed(conn, value['bank'], plan, advice_id=value['advice_id'], now=now,
                                              automatic=automatic):
                raise LimitBuyError('已发送过预约确认，请先查看京东待成交记录。')
            if confirming:
                if automatic:
                    from .jd_desktop_auto_orders import verify_waiting_list

                    reader.landing_page(value["bank"])
                    started = True
                    verify_waiting_list(conn, reader, value["bank"], now)
                    prepare(reader, value["bank"], plan)
                value.update(confirm(reader, value["bank"], plan, claim_confirmation))
                value["status"] = "confirmation_requested"
            else:
                prepare(reader, value["bank"], plan)
                value["status"] = "prepared"
        except ValueError as exc:
            value.update(status="confirmation_requested" if claimed else "unverified", message=str(exc))
        except Exception:
            value["status"] = "confirmation_requested" if claimed else "unverified"
        if value["status"] == "unverified" and started:
            try:
                reader.return_from_orders(value["bank"])
                value["returned_home"] = True
            except Exception:
                pass
        if automatic:
            value["mutation_claimed"] = claimed
            value["refresh_required"] = started
    else:
        try:
            detail = reader.open_review(value["bank"], value["action"])
        except Exception:
            value["status"] = "unverified"
        else:
            value["status"] = "opened"
            if value["action"] == "market_buy" and detail == "grams":
                value["unit"] = detail
            elif value["action"] == "market_sell" and detail in ("applied", "none", "needs_review"):
                value["coupon"] = detail
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if review_state(conn).get("id") == value["id"]:
            finished = datetime.now(timezone.utc)
            write_review(conn, {**value, "finished_at": finished.isoformat()}, finished)
    return True


def sync_desktop(store, reader, *, refresh_panels=False):
    banks = enabled_banks(store.conn)
    if not banks:
        return "completed"
    selected = []
    expected = {}
    for bank in banks:
        try:
            retry_ui(lambda: reader.return_from_orders(bank), '采集前返回积存金首页')
            if bank == 'zheshang':
                expected[bank] = retry_ui(lambda: reader.refresh_holdings(bank), '持仓明细')
            selected.append(bank)
        except (ValueError, *UI_READ_ERRORS) as exc:
            log.warning('京东桌面 %s 采集前持仓刷新未完成 (%s)', bank, str(exc))
            record_failure(store.conn, bank, 'unavailable')

    def read_core(selected_banks):
        observed_at = datetime.now(timezone.utc).isoformat()
        return reader.read(selected_banks, observed_at), observed_at

    def matches_detail(bank, data):
        return bank not in expected or (expected[bank] is not None
                                        and data.get('total_grams') == expected[bank])

    if not selected:
        return 'unavailable'
    snapshots, first_observed_at = retry_ui(
        lambda: read_core(selected), "持仓与报价",
        ready=lambda result: all(b in result[0] and matches_detail(b, result[0][b]) for b in selected))
    captured = False
    incomplete = len(selected) != len(banks)
    for bank in enabled_banks(store.conn):
        if bank not in selected:
            continue
        data = snapshots.get(bank)
        if data is not None and not matches_detail(bank, data):
            log.warning('京东桌面 %s 重试后首页与持仓明细克重仍不一致，保留上次快照', bank)
            record_failure(store.conn, bank, 'unavailable')
            incomplete = True
            continue
        observed_at = first_observed_at
        row = store.conn.execute("SELECT data_json FROM jd_live_snapshots WHERE bank=?", (bank,)).fetchone()
        previous = json.loads(row[0]) if row else {}
        changed = (bank in expected and data is not None and previous.get('source') == SOURCE
                   and previous.get('product_sku') == data.get('product_sku')
                   and previous.get('total_grams') != data['total_grams'])
        collect_panels = refresh_panels or changed
        extra = reader.refresh_panels(bank) if collect_panels else {}
        if collect_panels and data is not None:
            from .jd_account_coherence import core_identity, cash_ahead_of_holdings

            before = data
            after, observed_at = retry_ui(lambda: read_core((bank,)), "补采后核对首页持仓",
                                          ready=lambda snapshot: bank in snapshot[0])
            data = after.get(bank)
            if data is not None and (core_identity(before) != core_identity(data)
                    or cash_ahead_of_holdings(previous, data, (extra.get('cash') or (None,))[0],
                                             extra.get('pending_orders'))):
                # One targeted retry, then keep quotes/protection usable without inventing NAV.
                extra = reader.refresh_panels(bank)
                after, observed_at = retry_ui(lambda: read_core((bank,)), "成交变化后核对首页持仓",
                                              ready=lambda snapshot: bank in snapshot[0])
                before, data = data, after.get(bank)
                if data is not None:
                    anchor = cash_ahead_of_holdings(previous, data, (extra.get('cash') or (None,))[0],
                                                   extra.get('pending_orders'))
                    if core_identity(before) != core_identity(data) or anchor:
                        extra.pop('cash', None)
                        data.update(cash_cny=None, cash_source='unknown', cash_scope=None)
                        data['coverage']['cash_balance'] = 'inconsistent'
                        if anchor:data['cash_coherence_anchor'] = anchor
        if data is None and collect_panels:
            # A full refresh may have uncovered a product page hidden by the orders view.
            after, observed_at = retry_ui(lambda: read_core((bank,)), "返回首页后的持仓与报价",
                                          ready=lambda snapshot: bool(snapshot[0]))
            data = after.get(bank)
        if data is not None and not matches_detail(bank, data):
            log.warning('京东桌面 %s 补采期间持仓发生变化，等待下一轮明细核实', bank)
            data = None
        if data is None:
            record_failure(store.conn, bank, "unavailable", observed_at)
            incomplete = True
            continue
        if collect_panels and ("cash" not in extra or "orders" not in extra or extra.get('returned_home') is False):
            incomplete = True
        if extra:
            if "cash" in extra:
                data["cash_cny"], data["component_times"]["cash_balance"] = extra["cash"]
                data["cash_source"] = CASH_SOURCE
                data["cash_scope"] = "bank_gold_electronic_account_not_linked_bank_card"
                data["coverage"]["cash_balance"] = "available"
            if "buy_gram_rule" in extra:
                data["buy_gram_rule"], data["component_times"]["buy_gram_rule"] = extra["buy_gram_rule"]
                data["coverage"]["buy_gram_rule"] = "available"
            if "orders" in extra:
                pending = extra.get("pending_orders", {
                    "records": [], "total_count": 0, "complete": True,
                    "scope": "bank_pending_conditional_orders",
                })
                data["pending_order_count"] = pending["total_count"]
                data["pending_orders"] = pending
                data["component_times"]["pending_orders"] = extra["orders"]
                data["coverage"]["pending_orders"] = "available"
                if data.get("sellable_grams") is None and (total := data.get("total_grams", 0)) > 0:
                    try:
                        available = retry_ui(lambda: reader.read_sellable_grams(bank), "可卖克重")
                    except (ValueError, *UI_READ_ERRORS):
                        available = None
                    if available is None:
                        try:
                            available = retry_ui(lambda: reader.read_conditional_sellable_grams(bank), "条件单可卖克重")
                        except (ValueError, *UI_READ_ERRORS):
                            available = None
                    if isinstance(available, Decimal) and 0 <= available <= Decimal(str(total)):
                        data["sellable_grams"] = float(available)
                        data["component_times"]["sellable_grams"] = datetime.now(timezone.utc).isoformat()
                        data["coverage"]["sellable_grams"] = "available"
        if previous.get("source") == SOURCE and previous.get("product_sku") == data.get("product_sku"):
            same_holdings = all(previous.get(key) == data.get(key) for key in ("total_grams", "average_cost_cny"))
            same_trade = ((previous.get('recent_trade') or {}).get('trade_id')
                          == (data.get('recent_trade') or {}).get('trade_id'))
            if same_holdings and previous.get('cash_coherence_anchor') and (not collect_panels or 'cash' not in extra):
                data['cash_coherence_anchor'] = previous['cash_coherence_anchor']
            elif (not collect_panels and same_holdings and not same_trade
                  and previous.get('cash_cny') is not None):
                data['cash_coherence_anchor'] = {key:previous.get(key)
                                               for key in ('total_grams','cash_cny','recent_trade','pending_orders')}
            preserve_components(data, previous, keep_account_components=not collect_panels and same_holdings and same_trade)
        record_success(store.conn, bank, data, observed_at)
        captured = True
    if not captured:
        return "unavailable"
    return "partial" if incomplete else "completed"


def preserve_components(data, previous, *, keep_account_components):
    """Keep previously observed fields with their original timestamps."""
    components = {"buy_gram_rule": ("buy_gram_rule",)}
    if keep_account_components:
        components.update(cash_balance=("cash_cny", "cash_source", "cash_scope"),
                          pending_orders=("pending_orders", "pending_order_count"),
                          sellable_grams=("sellable_grams",))
    for operation, keys in components.items():
        if (data["coverage"].get(operation) == "available"
                or previous.get("coverage", {}).get(operation) != "available"):
            continue
        data.update({key: previous[key] for key in keys})
        data["component_times"][operation] = previous["component_times"][operation]
        data["coverage"][operation] = "available"
