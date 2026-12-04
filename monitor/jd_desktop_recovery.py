"""Dismiss recognized order popups using only their close control, never submission."""

ORDER_POPUP_TITLES = frozenset((
    '限价买入确认', '限价卖出确认', '止盈止损确认',
    '限价买入提交成功', '限价卖出提交成功', '止盈止损提交成功',
))
ORDER_REJECTION_MESSAGES = frozenset(('单个价格只能设置一笔订单，建议重设价格后再试。',))


def order_rejection(reader, bank):
    """Recognize only an observed, non-transactional JD rejection, never a generic prompt."""
    from .jd_desktop import ORDERS_PATH, conditional_tabs

    pages = list(reader.products((bank,), ORDERS_PATH))
    if len(pages) != 1 or not conditional_tabs(reader.labels(pages[0][1])):
        return None
    dialogs = reader.dialogs(pages[0][1])
    if len(dialogs) != 1:
        return None
    labels = reader.labels(dialogs[0])
    if (len(labels) in (2, 3) and labels[0] == '交易提示' and labels[1] in ORDER_REJECTION_MESSAGES
            and (len(labels) == 2 or labels[2] == '我知道了')):
        return dialogs[0], labels[1]
    return None


def dismiss_order_rejection(reader, bank):
    from .jd_desktop import ORDERS_PATH, wait_for
    from .jd_desktop_limit_buy import invoker

    rejection = order_rejection(reader, bank)
    if rejection is None:
        return False
    button = invoker(reader, rejection[0], '我知道了')
    if button is None:
        return False
    reader.invoke(button)

    def closed():
        pages = list(reader.products((bank,), ORDERS_PATH))
        return not pages or len(pages) == 1 and not reader.dialogs(pages[0][1])

    return bool(wait_for(closed, bool))


def close_icon(reader, dialog):
    """The JD close image may have no InvokePattern; require a unique known close target."""
    controls = reader.visible_controls(dialog, 'jdtm-popup__close-icon')
    if len(controls) == 1:
        return controls[0], True
    if controls:
        return None
    uia = reader.uia
    images = reader.client.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_ImageControlTypeId)
    candidates = []
    for image in reader.elements(dialog, uia.TreeScope_Descendants, images):
        if image.CurrentIsOffscreen or not image.CurrentIsEnabled:
            continue
        rect, bounds = image.CurrentBoundingRectangle, dialog.CurrentBoundingRectangle
        x, y = (rect.left + rect.right) / 2, (rect.top + rect.bottom) / 2
        if (0 < rect.right - rect.left <= 48 and 0 < rect.bottom - rect.top <= 48
                and bounds.left <= rect.left < rect.right <= bounds.right
                and bounds.top <= rect.top < rect.bottom <= bounds.bottom
                and bounds.right - 80 <= x <= bounds.right and bounds.top <= y <= bounds.top + 80):
            candidates.append(image)
    return (candidates[0], False) if len(candidates) == 1 else None


def dismiss_order_popup(reader, bank, *, expected_title=None):
    from .jd_desktop import ORDERS_PATH, conditional_tabs, wait_for
    from .jd_desktop_input import click_element

    if expected_title is None and dismiss_order_rejection(reader, bank):
        return True
    pages = list(reader.products((bank,), ORDERS_PATH))
    if len(pages) != 1 or not conditional_tabs(reader.labels(pages[0][1])):
        return False
    dialogs = reader.dialogs(pages[0][1])
    if len(dialogs) != 1:
        return False
    dialog = dialogs[0]
    labels = reader.labels(dialog)
    title = labels[0] if labels else None
    if (title not in ORDER_POPUP_TITLES or 'jdtm-popup' not in getattr(dialog, 'CurrentClassName', '').split()
            or expected_title is not None and title != expected_title
            or any('密码' in label or '验证码' in label for label in labels)):
        return False
    target = close_icon(reader, dialog)
    if target is None:
        return False
    close, invokable = target
    if invokable:
        reader.invoke(close)
    else:
        windows = list(reader.windows())
        if len(windows) != 1 or not click_element(reader, windows[0], close):
            return False

    def closed():
        current = list(reader.products((bank,), ORDERS_PATH))
        return not current or len(current) == 1 and not reader.dialogs(current[0][1])

    return bool(wait_for(closed, bool))
