"""Compare bank and public quotes at the same historical cutoffs."""
from datetime import timedelta

from .jd_live_buy_watch import MAX_GAP, SWING_WINDOWS_HOURS, sample, utc_text
from .jd_live_conditions import stamp
from .trade_costs import number
from .trading_hours import weekday_shift

FX_MAX_AGE = timedelta(minutes=30)


def public_observation(conn, cutoff):
    row = conn.execute(
        "SELECT xauusd,market_seen_at,xau_source,cnh_rate,cnh_seen_at FROM ticks "
        "WHERE ts BETWEEN ? AND ? AND market_seen_at BETWEEN ? AND ? AND xauusd>0 "
        "ORDER BY market_seen_at DESC,rowid DESC LIMIT 1",
        (utc_text(cutoff - 2 * MAX_GAP), utc_text(cutoff), utc_text(cutoff - MAX_GAP), utc_text(cutoff)),
    ).fetchone()
    if not row:
        return {}
    gold, seen, source, rate, fx_seen = row
    result = {'xauusd': gold, 'xau_observed_at': seen, 'xau_source': source}
    observed = stamp(fx_seen)
    if number(rate) and observed and cutoff - FX_MAX_AGE <= observed <= cutoff:
        result.update(usdcnh=rate, usdcnh_observed_at=fx_seen)
    return result


def bank_observation(conn, bank, cutoff):
    row = conn.execute(
        "SELECT quoted_at,buy_price_cny,sell_price_cny FROM jd_live_quote_samples "
        "WHERE bank=? AND quoted_at BETWEEN ? AND ? AND observed_at BETWEEN quoted_at AND ? "
        "ORDER BY quoted_at DESC LIMIT 1",
        (bank, utc_text(cutoff - MAX_GAP), utc_text(cutoff), utc_text(cutoff)),
    ).fetchone()
    if not row:
        return {}
    at, buy, sell = row
    return {'bank_quoted_at': at, 'buy_price_cny': buy, 'sell_price_cny': sell}


def aligned_windows(conn, account, now):
    point = sample(account, now)
    if not point:
        return None
    anchor, _, buy, sell = point
    match_public = 'market_seen_at' in {row[1] for row in conn.execute("PRAGMA table_info(ticks)")}
    match_bank = conn.execute("SELECT 1 FROM sqlite_master WHERE name='jd_live_quote_samples'").fetchone()
    current = {'bank_quoted_at': utc_text(anchor), 'buy_price_cny': buy, 'sell_price_cny': sell}
    if match_public:
        current.update(public_observation(conn, anchor))

    starts = {f'{hours}h': anchor - timedelta(hours=hours) for hours in SWING_WINDOWS_HOURS}
    starts['1d'] = weekday_shift(anchor, -1)
    windows = {}
    series = {'buy_price_cny': 'bank_buy_pct', 'xauusd': 'xauusd_pct', 'usdcnh': 'usdcnh_pct'}
    for label, cutoff in starts.items():
        start = bank_observation(conn, account['bank'], cutoff) if match_bank else {}
        if match_public:
            start.update(public_observation(conn, cutoff))
        changes = {name: round((current[k] / start[k] - 1) * 100, 4)
                   for k, name in series.items() if number(current.get(k)) and number(start.get(k))
                   and (k != 'xauusd' or current.get('xau_source') == start.get('xau_source'))}
        windows[label] = {'reference_at': utc_text(cutoff), 'start': start, 'change_pct': changes}
    return {'current': current, 'windows': windows}
