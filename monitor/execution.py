"""Only fresh, direct JD quotes may execute simulated orders."""
from __future__ import annotations

import math
from datetime import datetime, time

from .store import utc_now
from .trading_hours import BJ, trading_session

EXECUTION_NAME = "京东积存金（接口通用报价）"
MAX_QUOTE_AGE_SECONDS = 120


def public_reference_resume_at(now, last_quoted_at):
    """Recognize the observed public feed pause using a same-night closing quote."""
    local = now.astimezone(BJ)
    morning = datetime.combine(local.date(), time(9, 10), BJ)
    if local.weekday() >= 5 or not time(2) <= local.time() < morning.time():
        return None
    try:
        last = datetime.fromisoformat(last_quoted_at)
        if last.tzinfo is None:
            return None
        last = last.astimezone(BJ)
    except (TypeError, ValueError, OverflowError):
        return None
    if last.date() == local.date() and time(1, 55) <= last.time() < time(2, 2) and last <= local:
        return morning.isoformat()
    return None


def execution_quote(snap, max_age_seconds=MAX_QUOTE_AGE_SECONDS):
    if not trading_session(utc_now())["is_open"]:
        return None
    quote = snap.get("execution_quote")
    if not isinstance(quote, dict) or quote.get("source") != "jd_latest_price_api":
        return None
    try:
        price = float(quote["price"])
        quoted = datetime.fromisoformat(quote["quote_at"])
        fetched = datetime.fromisoformat(quote["fetched_at"])
        ages = [(utc_now() - at).total_seconds() for at in (quoted, fetched)]
        if not math.isfinite(price) or price <= 0 or any(age < -30 or age > max_age_seconds for age in ages):
            return None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    return dict(quote, price=price)
