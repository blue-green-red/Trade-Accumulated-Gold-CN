"""Track observed increases in real holdings and fee-adjusted drawdown marks."""
import json

from .jd_live_conditions import stamp
from .trade_costs import number


SCHEMA = """
CREATE TABLE IF NOT EXISTS jd_live_tranches (
    bank TEXT NOT NULL, opened_at TEXT NOT NULL, added_grams REAL NOT NULL,
    remaining_min_grams REAL NOT NULL, remaining_max_grams REAL NOT NULL,
    estimated_cost_cny REAL, peak_sell_cny REAL, peak_at TEXT, advice_id INTEGER,
    risk_exit_cny REAL, PRIMARY KEY (bank, opened_at)
);
CREATE INDEX IF NOT EXISTS jd_live_tranches_open ON jd_live_tranches(bank,remaining_max_grams);
"""
GRAM_EPSILON = 0.00005


def observed_sell(snapshot, as_of):
    quote = snapshot.get('quote') or {}
    price, quoted = number(quote.get('sell_price_cny')), stamp(quote.get('quoted_at'))
    if price and price > 0 and quoted and 0 <= (as_of - quoted).total_seconds() <= 180:
        return price, quoted.isoformat()
    return None, None


def estimated_purchase(previous, current, before, after):
    old_cost = number(previous.get('average_cost_cny')) if before else 0.
    new_cost = number(current.get('average_cost_cny'))
    if old_cost is None or new_cost is None:
        return None
    cost = (after * new_cost - before * old_cost) / (after - before)
    return round(cost, 4) if cost > 0 else None


def linked_advice(conn, bank, observed_at, previous_at, added, cost):
    """Only link a unique, economically matching candidate, without implying execution."""
    if cost is None:
        return None, None
    from .jd_live_semantics import blocking_checks
    rows = conn.execute(
        """SELECT a.id,a.advice_json FROM jd_live_advice a WHERE a.bank=:bank
        AND julianday(a.created_at)<=julianday(:observed_at)
        AND (julianday(a.expires_at)>julianday(:previous_at) OR (a.expires_at IS NULL AND NOT EXISTS (
            SELECT 1 FROM jd_live_advice newer WHERE newer.bank=a.bank AND newer.analyst=a.analyst
            AND newer.id>a.id AND julianday(newer.created_at)<=julianday(:previous_at))))
        AND json_extract(a.advice_json,'$.action')='buy' ORDER BY a.id DESC""",
        {'bank':bank, 'observed_at':observed_at, 'previous_at':previous_at},
    )
    matches = []
    for advice_id, raw in rows:
        advice = json.loads(raw)
        case = advice.get('immediate_buy_case') or {}
        band = advice.get('entry_band') or {}
        size, stop = number(advice.get('grams')), number(case.get('risk_exit_cny'))
        if (advice.get('validation_version') == 1 and not blocking_checks(advice)
                and size is not None and abs(size - added) < GRAM_EPSILON and stop is not None
                and band.get('lower_buy_cny', float('inf')) <= cost <= band.get('upper_buy_cny', 0)):
            matches.append((advice_id, stop))
    return matches[0] if len(matches) == 1 else (None, None)


def observe(conn, bank, prior_row, current, observed_at):
    as_of = stamp(observed_at)
    sell, quoted_at = observed_sell(current, as_of) if as_of else (None, None)
    if as_of is None or not prior_row:
        return
    prior_at, raw = prior_row
    if not (previous_at := stamp(prior_at)) or as_of <= previous_at:
        return
    previous = json.loads(raw)
    if previous.get('product_sku') != current.get('product_sku') or previous.get('source') != current.get('source'):
        return
    before, after = number(previous.get('total_grams')), number(current.get('total_grams'))
    if before is None or after is None or min(before, after) < 0:
        return

    change = round(after - before, 4)
    if change < -GRAM_EPSILON:
        # Any one tranche may have supplied the exit. Retain each defensible remaining interval.
        conn.execute("UPDATE jd_live_tranches SET remaining_min_grams=MAX(0,ROUND(remaining_min_grams+?,4)), "
                     "remaining_max_grams=MIN(remaining_max_grams,?) WHERE bank=? AND remaining_max_grams>0",
                     (change, round(after, 4), bank))
    if sell is not None:
        conn.execute("UPDATE jd_live_tranches SET peak_sell_cny=?,peak_at=? WHERE bank=? "
                     "AND remaining_max_grams>0 AND (peak_sell_cny IS NULL OR peak_sell_cny<?)",
                     (sell, quoted_at, bank, sell))
    if change > GRAM_EPSILON:
        cost = estimated_purchase(previous, current, before, after)
        advice_id, stop = linked_advice(conn, bank, observed_at, prior_at, change, cost)
        conn.execute("INSERT OR IGNORE INTO jd_live_tranches VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (bank, observed_at, change, change, change, cost, sell, quoted_at, advice_id, stop))


def current_tranches(conn, account):
    """Mark open tranches with the current fee rate; keep uncertain remaining amounts explicit."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='jd_live_tranches'").fetchone():
        return []
    from .jd_live_risk import quote_price
    sell = quote_price(account)
    fee = number(account.get('sell_fee_rate'))
    if fee is None or not 0 <= fee < 1:
        sell = None
    rows = conn.execute("SELECT opened_at,added_grams,remaining_min_grams,remaining_max_grams,estimated_cost_cny,"
                        "peak_sell_cny,peak_at,advice_id,risk_exit_cny FROM jd_live_tranches "
                        "WHERE bank=? AND remaining_max_grams>0 ORDER BY opened_at DESC LIMIT 12", (account['bank'],))
    result = []
    for at, amount, low, high, cost, peak, peak_at, advice_id, stop in rows:
        fee_drawdown = round(max(0., (peak - sell) * (1 - fee)), 4) if sell is not None and peak else None
        result.append({'observed_at': at, 'added_grams': amount, 'remaining_min_grams': low, 'remaining_max_grams': high,
                       'estimated_cost_cny': cost, 'peak_sell_cny': peak, 'peak_at': peak_at,
                       'net_drawdown_cny_per_gram': fee_drawdown,
                       'estimated_net_pnl_cny_per_gram': round(sell * (1 - fee) - cost, 4)
                       if sell is not None and cost is not None else None,
                       'linked_advice_id': advice_id, 'risk_exit_cny': stop,
                       'exit_boundary_reached': sell <= stop if sell is not None and stop is not None else None,
                       'basis': 'observed_net_holdings_increase'})
    return result
