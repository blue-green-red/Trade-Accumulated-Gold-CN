"""Read-only replay of a hypothetical bank-gold purchase, with a configurable size."""
import argparse
import json
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from statistics import mean, median

from .config import BJ, Settings
from .jd_live_buy_watch import (BREAKOUT_MODES, MAX_GAP, SWING_WINDOWS_HOURS, WATCH_WINDOW, advance, advance_watch, archived_quote_samples, bank_breakout_condition,
                               breakout_retest_price_status, buy_price_windows, earlier_bank_breakout, earlier_sampled_ranges,
                               eligible, utc_text,
                               plain_buy_discards, plain_buy_suppressions, watch_deadline, watch_routes)
from .jd_live_conditions import advice_window_open, archived_bank_quotes, condition_key, price_met, pullback_depth, stamp, zoned_pullback
from .jd_live_buy_guard import ENTRY_EVENT_PREFIX, confirmation_key, plain_buy_observation, stored_price_condition
from .jd_live_horizon import trade_horizon_parts
from .jd_live_size_audit import position_marks, position_sizes, summarize_position_sizes
from .participation_audit import horizon_at, readonly
from .trade_costs import bank_review_payoff, number
from .trading_hours import trading_session

GRAMS = 10
INTRADAY_REVIEW_MINUTES = tuple(hours * 60 for hours in SWING_WINDOWS_HOURS)
PRIMARY_HORIZONS = (*(f'{hours}h' for hours in SWING_WINDOWS_HOURS), '1d')
DELAYED_HORIZON_WINDOW = timedelta(minutes=30)
OPEN_ADVICE_END = datetime.max.replace(tzinfo=timezone.utc)


def complete_sampling(start, end, points):
    """A closed period does not count as missing intraday quotes."""
    times = [start, *(p[0] for p in points if start < p[0] < end), end]
    for left, right in zip(times, times[1:]):
        while left < right:
            session = trading_session(left)
            if session['is_open']:
                close = stamp(session['close_at'])
                if min(right, close) - left > MAX_GAP:
                    return False
                left = close
            else:
                left = stamp(session['next_open'])
    return True


def unavailable(status):
    return {'status': status}


def observable_quotes(quotes):
    """Replay receipt order, dropping a delayed quote superseded by a newer one."""
    latest = None
    for point in sorted(quotes, key=lambda q: (q[1], -q[0].timestamp())):
        if latest is None or point[0] > latest:
            latest = point[0]
            yield point


def market_breakout_episodes(points):
    """Identify breakouts independently of when the model published recommendations."""
    window = deque()
    condition = None
    for point in points:
        at, received, buy, _ = point
        gap = bool(window and (at - window[-1][0] > MAX_GAP or received - window[-1][1] > MAX_GAP))
        if condition and (gap or received >= began + WATCH_WINDOW or buy < condition['price_cny']):
            ending = 'sampling_gap' if gap else 'window_expired' if received >= began + WATCH_WINDOW else 'fell_below_level'
            yield condition, began, confirmations, ending, point if ending == 'fell_below_level' else None
            condition = None
        if gap:
            window.clear()
        if condition is None and window:
            anchor = window[-1][0]
            while window[0][0] <= anchor - WATCH_WINDOW:
                window.popleft()
            if (anchor - window[0][0] >= WATCH_WINDOW - MAX_GAP
                    and buy > max(quote[2] for quote in window)):
                condition = bank_breakout_condition(buy_price_windows([(p[0], p[2]) for p in window], anchor))
                states = {mode: {} for mode in BREAKOUT_MODES}
                confirmations = {}
                began = received
        if condition:
            for mode, prior in states.items():
                if prior.get('stage') == 'confirmed':
                    continue
                step = states[mode] = advance(prior, condition, at, buy, breakout_mode=mode)
                if step.get('stage') == 'confirmed':
                    confirmations[mode] = point
        window.append(point)
        while window[0][0] <= at - WATCH_WINDOW:
            window.popleft()
    if condition:
        yield condition, began, confirmations, 'as_of', None


def market_earlier_breakout_windows(conn, bank, points, episodes, now):
    """Replay one higher-price watch at a time, using evidence available before the near break."""
    received_times = [point[1] for point in points]
    next_window = None
    for nearby, began, _, _, _ in episodes:
        if next_window is not None and began < next_window:
            continue
        index = bisect_left(received_times, began)
        quoted, received, buy, _ = points[index - 1]
        floor = max(buy, nearby['bank_breakout']['retest_ceiling_cny'])
        ranges = earlier_sampled_ranges(conn, bank, quoted - WATCH_WINDOW, received, archived_above=floor)
        condition = earlier_bank_breakout(ranges, nearby, buy)
        if condition is None:
            continue
        session = trading_session(began)
        if not session['is_open']:
            continue
        close = stamp(session.get('close_at'))
        deadline = min(began + WATCH_WINDOW, close) if close else began + WATCH_WINDOW
        next_window = deadline
        samples = points[index:bisect_left(received_times, deadline, index)]
        state = {}
        first_touch = entry = loss = last = None
        complete = complete_sampling(began, min(deadline, now), samples)
        for point in samples:
            at, observed, buy, _ = point
            connected = last is None or (at - last[0] <= MAX_GAP and observed - last[1] <= MAX_GAP)
            last = point
            if not connected:
                complete = False
                if entry is not None:
                    break
                state = {}
            if entry is not None:
                if buy < condition['price_cny']:
                    loss = point
                    break
                continue
            state = advance(state, condition, at, buy, breakout_mode='continuation')
            if first_touch is None and state.get('touched_at'):
                first_touch = observed
            if state.get('stage') == 'confirmed':
                entry = point
        yield {'threshold_cny': condition['price_cny'], 'starts_at': utc_text(began), 'expires_at': utc_text(deadline),
               'first_touch_at': utc_text(first_touch) if first_touch else None,
               'complete': complete and now >= deadline}, entry, loss


def market_exit_quote(points, times, anchor, now, *, minutes=None, days=None):
    if minutes is not None:
        target, deadline = intraday_horizon(anchor, minutes)
    else:
        target, deadline = trading_horizon(anchor, days)
    if deadline is None:
        return target, None, 'market_closed'
    start, end = bisect_left(times, target), bisect_right(times, deadline)
    quote = next((point for point in points[start:end] if point[1] <= min(now, deadline)), None)
    status = 'valued' if quote else 'pending' if now < deadline else 'horizon_quote_missing'
    return target, quote, status


def market_breakout_horizon(points, times, entry, fee, now, *, minutes=None, days=None, loss_point=None):
    target, exit_point, status = market_exit_quote(points, times, entry[1], now, minutes=minutes, days=days)
    if status == 'market_closed':
        return unavailable(status)
    loss_exit = {}
    if loss_point and entry[1] < loss_point[1] <= target:
        loss_exit['exit_on_breakout_loss'] = {'observed_at': utc_text(loss_point[1]), 'sell_cny': loss_point[3],
                                             'net_cny': round(loss_point[3] * (1 - fee) - entry[2], 2)}
    if not exit_point:
        return {**unavailable(status), **loss_exit}
    start = bisect_left(times, entry[0])
    end = bisect_right(times, exit_point[0], start)
    samples = points[start:end]
    outcome = mark(entry, exit_point, fee, samples, 1)
    outcome.update(gross_price_change_cny=round(exit_point[3] - entry[2], 2),
                   sell_fee_cny=round(exit_point[3] * fee, 2), **loss_exit)
    if outcome['sampled_best_net_cny'] is not None:
        best_sell = max(sample[3] for sample in samples)
        outcome['sampled_best_gross_price_change_cny'] = round(best_sell - entry[2], 2)
    return outcome


def paired_breakout_outcomes(points, times, episodes, horizons, fee, now):
    """Compare the two entries against waiting and the exact same later bank sell quote."""
    result = {}
    for label in PRIMARY_HORIZONS:
        cases = []
        for _, began, entries, _, _ in episodes:
            if not all(mode in entries for mode in BREAKOUT_MODES):
                continue
            common_anchor = max(entries[mode][1] for mode in BREAKOUT_MODES)
            target, exit_point, status = market_exit_quote(points, times, common_anchor, now, **horizons[label])
            case = {'breakout_at': utc_text(began), 'target_at': utc_text(target),
                    'status': 'fee_unknown' if fee is None else status}
            if exit_point and fee is not None:
                sell = exit_point[3]
                nets = {mode: round(sell * (1 - fee) - entries[mode][2], 8) for mode in BREAKOUT_MODES}
                case.update(exit_observed_at=utc_text(exit_point[1]), exit_sell_cny_per_gram=sell,
                            net_cny_per_gram={**nets, 'wait': 0.0})
            cases.append(case)
        observed = [row['net_cny_per_gram'] for row in cases if row['status'] == 'valued']
        result[label] = {'valued': len(observed),
                         'positive_vs_wait': {mode: sum(net[mode] > 0 for net in observed) for mode in BREAKOUT_MODES},
                         'cases': cases}
    return result


def market_breakout_summary(observed):
    complete = [row for row in observed if row['sampled_best_net_cny'] is not None]
    net_values = [row['net_cny_per_gram'] for row in observed]
    losses = [row['exit_on_breakout_loss']['net_cny'] - row['net_cny']
              for row in observed if 'exit_on_breakout_loss' in row]
    return {'valued': len(observed), 'full_path_samples': len(complete),
            'positive_at_horizon': sum(net > 0 for net in net_values),
            'mean_net_cny_per_gram': round(mean(net_values), 4) if net_values else None,
            'median_net_cny_per_gram': round(median(net_values), 4) if net_values else None,
            'rallied_at_horizon_before_fee': sum(row['gross_price_change_cny'] > 0 for row in observed),
            'rallied_at_horizon_but_not_profit_after_fee': sum(row['gross_price_change_cny'] > 0 and row['net_cny'] <= 0
                                                             for row in observed),
            'sampled_break_even': sum(row['sampled_first_break_even_at'] is not None for row in complete),
            'sampled_rally_below_break_even': sum(row['sampled_best_gross_price_change_cny'] > 0
                                                 and row['sampled_first_break_even_at'] is None for row in complete),
            'exit_on_loss_comparison': {'pairs': len(losses), 'exit_better': sum(edge > 0 for edge in losses),
                                        'hold_better': sum(edge < 0 for edge in losses)}}


def market_breakout_baseline(conn, bank, now, fee):
    """Read-only net outcomes after independent, causally identified bank breakthroughs."""
    since = now - timedelta(days=7)
    rows = conn.execute('SELECT quoted_at,observed_at,buy_price_cny,sell_price_cny FROM jd_live_quote_samples '
                        'WHERE bank=? AND quoted_at>? AND quoted_at<=? AND observed_at BETWEEN quoted_at AND ? '
                        'ORDER BY quoted_at', (bank, utc_text(since - WATCH_WINDOW), utc_text(now), utc_text(now)))
    tape = ((stamp(quoted), stamp(seen), buy, sell) for quoted, seen, buy, sell in rows)
    points = list(observable_quotes(point for point in tape
                                    if point[1] - point[0] <= MAX_GAP and trading_session(point[0])['is_open']))
    times = [point[0] for point in points]
    horizons = {**{f'{minutes // 60}h': {'minutes': minutes} for minutes in INTRADAY_REVIEW_MINUTES},
                '1d': {'days': 1}, '15m': {'minutes': 15}, '60m': {'minutes': 60}, '3d': {'days': 3}}
    cases = []
    endings = defaultdict(int)
    unconfirmed_endings = defaultdict(int)
    episodes = [episode for episode in market_breakout_episodes(points) if episode[1] >= since]

    def outcome_case(branch, threshold, began, entry, loss_point):
        outcomes = {label: (market_breakout_horizon(points, times, entry, fee, now, loss_point=loss_point, **period)
                            if fee is not None else unavailable('fee_unknown')) for label, period in horizons.items()}
        return {'branch': branch, 'threshold_cny': threshold, 'breakout_at': began,
                'confirmed_at': utc_text(entry[1]), 'confirmed_buy_cny': entry[2], 'outcomes_per_gram': outcomes}

    for condition, began, confirmations, ending, loss_point in episodes:
        endings[ending] += 1
        if not confirmations:
            unconfirmed_endings[ending] += 1
        for mode, entry in confirmations.items():
            cases.append(outcome_case(f'breakout_{mode}', condition['price_cny'], utc_text(began), entry, loss_point))
    earlier_windows = []
    for window, entry, loss_point in market_earlier_breakout_windows(conn, bank, points, episodes, now):
        window['confirmed_at'] = utc_text(entry[1]) if entry else None
        earlier_windows.append(window)
        if entry:
            cases.append(outcome_case('breakout_extension', window['threshold_cny'], window['first_touch_at'], entry, loss_point))
    by_branch = {}
    for branch in ('breakout_continuation', 'breakout_retest', 'breakout_extension'):
        selected = [row for row in cases if row['branch'] == branch]
        by_branch[branch] = {'confirmations': len(selected), 'horizons': {}}
        for label in horizons:
            observed = [r['outcomes_per_gram'][label] for r in selected if r['outcomes_per_gram'][label]['status'] == 'valued']
            by_branch[branch]['horizons'][label] = market_breakout_summary(observed)
    paired = defaultdict(dict)
    for row in cases:
        if row['branch'] != 'breakout_extension':
            paired[row['breakout_at']][row['branch']] = row['confirmed_buy_cny']
    both = [pair for pair in paired.values() if len(pair) == 2]
    differences = [pair['breakout_continuation'] - pair['breakout_retest'] for pair in both]
    return {'from': utc_text(since), 'to': utc_text(now), 'fee_rate': fee, 'cases': cases, 'by_branch': by_branch,
            'paired_at_common_exit': paired_breakout_outcomes(points, times, episodes, horizons, fee, now),
            'episode_endings': endings, 'unconfirmed_episode_endings': unconfirmed_endings,
            'earlier_high_windows': earlier_windows,
            'paired_entry_prices': {'episodes': len(both), 'retest_lower': sum(diff > 0 for diff in differences),
                                    'continuation_lower': sum(diff < 0 for diff in differences),
                                    'equal': sum(diff == 0 for diff in differences)},
            'sampled_dates_bj': sorted({p[0].astimezone(BJ).date().isoformat() for p in points if p[0] >= since})}


def entries(value, published, expires, quotes, now, *, grams=GRAMS, breakout_mode=None, progress=None):
    fee = number(value.get('input_sell_fee_rate'))
    minimum = number(value.get('input_minimum_buy_grams'))
    cash = number(value.get('input_participation_cash_cny'))
    blocked = None
    if minimum and minimum > grams:
        blocked = 'below_bank_minimum'
    elif (value.get('input_data_status') or {}).get('account') != 'fresh' or value.get('input_quote_status') != 'fresh':
        blocked = 'input_not_fresh'
    elif cash is None or fee is None or fee >= 1:
        blocked = 'cash_or_fee_unknown'

    first = next(observable_quotes(p for p in quotes
                                   if published <= p[0] <= p[1] < expires and p[1] <= min(now, published + MAX_GAP)), None)
    if blocked:
        immediate = unavailable(blocked)
    elif first:
        immediate = first if first[2] * grams <= cash + 1e-8 else unavailable('insufficient_input_cash')
    else:
        immediate = unavailable('pending' if now < min(expires, published + MAX_GAP) else 'publication_quote_missing')

    from .jd_live_semantics import blocking_checks
    routes = [route for route in watch_routes(c for c in value.get('review_conditions', []) if eligible(c, minimum))
              if breakout_mode is None or route.get('confirmation_mode') == breakout_mode]
    if not routes or blocking_checks(value):
        return immediate, unavailable(blocked or 'no_valid_buy_review'), None

    watch_end = stamp((value.get('buy_watch') or {}).get('expires_at'))
    advice = {**value, 'expires_at': utc_text(expires)}
    deadlines = [watch_deadline(advice, route) for route in routes]
    last_deadline = max(deadlines)
    if last_deadline <= published:
        return immediate, unavailable(blocked or 'no_valid_buy_review'), None
    boundary = number((value.get('position_path') or {}).get('boundary_price_cny'))
    actionable = list(observable_quotes(p for p in quotes if published <= p[0] <= p[1] < last_deadline and p[1] <= now))
    states = [{} for _ in routes]
    unfunded = []
    repricings = {}
    rejected_episodes = defaultdict(set)
    for point in actionable:
        if watch_end and boundary is not None and point[3] <= boundary:
            last_deadline = point[1]
            if progress is not None:
                progress['last_stage'] = 'position_boundary'
            break
        for i, route in enumerate(routes):
            rejected = rejected_episodes.get(i)
            if point[1] >= deadlines[i] or (rejected and (blocked or not zoned_pullback(route))):
                continue
            states[i] = advance_watch(states[i], route, point[0], point[2])
            if progress is not None:
                buy, trigger = point[2], route['price_cny']
                gap = max(0., buy-trigger if route['condition']=='at_or_below' else trigger-buy)
                progress['closest_trigger_gap_cny_per_gram'] = min(
                    gap, progress.get('closest_trigger_gap_cny_per_gram', gap))
                progress['quote_samples_examined'] = progress.get('quote_samples_examined', 0) + 1
                progress['last_stage'] = states[i].get('stage') or 'awaiting_trigger'
                if recovery := states[i].get('after_floor_loss'):
                    progress['after_floor_loss'] = recovery
            if states[i].get('stage') == 'confirmed':
                if zoned_pullback(route) and point[2] > route['buy_review']['max_buy_price_cny']:
                    episode = states[i]['confirmed_at']
                    repricings.setdefault((i, episode), {'confirmed_at': episode, 'quoted_at': utc_text(point[0]),
                        'buy_cny_per_gram': point[2], 'original_buy_cap_cny': route['buy_review']['max_buy_price_cny']})
                    if progress is not None:
                        progress['over_cap_confirmations'] = list(repricings.values())
                    continue
                episode = states[i].get('touched_at') or states[i]['confirmed_at']
                if rejected and episode in rejected:
                    continue
                branch = review_branch(route)
                error = blocked or ('insufficient_input_cash' if point[2] * grams > cash + 1e-8 else None)
                if not error:
                    if progress is not None and unfunded:
                        progress['earlier_unfunded_confirmations'] = unfunded
                    return immediate, point, branch
                rejected_episodes[i].add(episode)
                unfunded.append({'branch': branch, 'quoted_at': utc_text(point[0]),
                                 'observed_at': utc_text(point[1]), 'buy_cny_per_gram': point[2],
                                 'paper_entry_status': error})
        if blocked and len(rejected_episodes) == len(routes):
            break
    if blocked or len(rejected_episodes) == len(routes):
        status = blocked or 'insufficient_input_cash'
    elif repricings:
        status = 'reprice_required'
    elif now < last_deadline:
        status = 'pending'
    elif not actionable or not complete_sampling(published, last_deadline, actionable):
        status = 'confirmation_quotes_missing'
    else:
        status = 'insufficient_input_cash' if unfunded else 'no_confirmation'
    confirmation = unavailable(status)
    if repricings:
        confirmation['over_cap_confirmations'] = list(repricings.values())
    if unfunded:
        confirmation['observed_price_confirmations'] = unfunded
    return immediate, confirmation, None


def mark(entry, exit_quote, fee, quotes, grams):
    if isinstance(entry, dict):
        return entry.copy()
    quoted_at, observed_at, buy, _ = entry
    if not exit_quote:
        return {'status': 'horizon_quote_missing', 'entry_at': utc_text(observed_at), 'entry_cny_per_gram': buy}
    end_at = exit_quote[0]
    if end_at < quoted_at:
        return {'status': 'no_entry_by_horizon', 'net_cny': 0.0}
    marks = list(observable_quotes(p for p in quotes if quoted_at <= p[0] <= end_at and observed_at <= p[1] <= exit_quote[1]))
    net_per_gram = lambda sell: sell * (1 - fee) - buy
    complete = complete_sampling(quoted_at, end_at, marks)
    adverse = drawdown = best = first_break_even = None
    if complete:
        peak = low = drawdown = 0.
        for _, seen, _, sell in marks:
            value = net_per_gram(sell) * grams
            peak = max(peak, value)
            low = min(low, value)
            drawdown = max(drawdown, peak - value)
            best = value if best is None else max(best, value)
            if value >= -1e-8 and (first_break_even is None or seen < first_break_even):
                first_break_even = seen
        adverse, drawdown = -low, round(drawdown,2)
    return {'status': 'valued', 'entry_at': utc_text(observed_at), 'entry_cny_per_gram': buy,
            'net_cny': round(net_per_gram(exit_quote[3]) * grams, 2),
            'net_cny_per_gram': round(net_per_gram(exit_quote[3]), 8),
            'gross_cny_per_gram': round(exit_quote[3] - buy, 8),
            'sampled_adverse_excursion_cny_per_gram': round(adverse / grams, 8) if adverse is not None else None,
            'sampled_adverse_excursion_cny': round(adverse, 2) if adverse is not None else None,
            'sampled_best_net_cny': round(best, 2) if best is not None else None,
            'sampled_first_break_even_at': utc_text(first_break_even) if first_break_even else None,
            'sampled_max_drawdown_cny': drawdown, 'mark_samples': len(marks)}


def trading_horizon(anchor, days):
    target = horizon_at(anchor.isoformat(), days)
    session = trading_session(target)
    if not session['is_open']:
        target = stamp(session['next_open'])
        session = trading_session(target)
    deadline = min(target + MAX_GAP, stamp(session['close_at']) - timedelta(microseconds=1))
    return target, deadline


def intraday_horizon(anchor, minutes):
    target = anchor + timedelta(minutes=minutes)
    session = trading_session(target)
    if not session['is_open']:
        return target, None
    return target, min(target + MAX_GAP, stamp(session['close_at']) - timedelta(microseconds=1))


def evaluate_entries(immediate, confirmed, branch, published, fee, quotes, now, grams, *, intraday=False):
    horizons = []
    field, periods, horizon = (('minutes', INTRADAY_REVIEW_MINUTES, intraday_horizon) if intraday else
                               ('trading_days', (1, 3), trading_horizon))
    for period in periods:
        target, deadline = horizon(published, period)
        exit_quote = None
        if deadline is not None:
            exit_quote = next(observable_quotes(p for p in quotes if target <= p[0] <= p[1] <= min(now, deadline)), None)
        row = {field: period, 'target_at': target.isoformat(), 'wait': {'status': 'valued', 'net_cny': 0.0}}
        if branch:
            row['confirmation_branch'] = branch
        if exit_quote:
            row['exit_quote_at'] = utc_text(exit_quote[0])
        for label, entry in ((f'immediate_{grams:g}g', immediate), (f'confirmed_{grams:g}g', confirmed)):
            if not isinstance(entry, dict) and entry[1] > target:
                result = {'status': 'no_entry_by_horizon', 'net_cny': 0.0}
            elif exit_quote is None and not isinstance(entry, dict):
                result = (unavailable('market_closed') if deadline is None else
                          unavailable('pending') if now < deadline else mark(entry, None, fee, quotes, grams))
            else:
                result = mark(entry, exit_quote, fee, quotes, grams)
            if result['status'] == 'no_confirmation':
                result['net_cny'] = 0.0
            if result.get('status') == 'valued':
                delta = result['net_cny']
                result['missed_gain_by_waiting_cny'] = max(0., delta)
                result['loss_avoided_by_waiting_cny'] = max(0., -delta)
            row[label] = result
        horizons.append(row)
    return horizons


def evaluate(value, published, expires, quotes, now, *, grams=GRAMS, intraday=False):
    immediate, confirmed, branch = entries(value, published, expires, quotes, now, grams=grams)
    return evaluate_entries(immediate, confirmed, branch, published, number(value.get('input_sell_fee_rate')), quotes, now,
                            grams, intraday=intraday)


def entry_window_comparison(value, published, expires, quotes, now):
    """Compare the authorized band and an input-price cap on one quote and exit tape."""
    from .jd_live_entry_band import entry_band_status
    from .jd_live_semantics import blocking_checks
    from .trade_costs import bank_review_unit_payoff

    if ((value.get('input_data_status') or {}).get('account') != 'fresh'
            or value.get('input_quote_status') != 'fresh'):
        return {'status': 'input_data_unavailable'}
    if value.get('action') != 'buy':
        return {'status': 'strategy_wait' if value.get('action') in ('hold', 'wait') else 'outside_buy_scope'}
    if blocking_checks(value):
        return {'status': 'advice_validation_failed'}
    if not value.get('entry_band'):
        return {'status': 'legacy_without_band'}
    fee = number(value.get('input_sell_fee_rate'))
    input_price = number(value.get('input_buy_quote_cny'))
    grams = number(value.get('grams'))
    cash = number(value.get('input_participation_cash_cny'))
    if fee is None or not input_price or not grams or cash is None:
        return {'status': 'input_data_unavailable'}
    deadline = min(expires, published + timedelta(minutes=15))
    points = list(observable_quotes(q for q in quotes if q[0] <= q[1] <= q[0] + MAX_GAP and q[1] <= now))
    sample = [q for q in points if published <= q[0] and q[1] < deadline]
    if not sample:
        return {'status': 'pending' if now < deadline else 'publication_quote_missing'}
    entries_by_method = {'input_price_cap': None, 'authorized_band': None}
    first_status = entry_band_status(value, sample[0][2], sample[0][3], fee)
    for point in sample:
        state = entry_band_status(value, point[2], point[3], fee)
        if state in ('below_band', 'exit_boundary'):
            break
        if state != 'in_band' or point[2] * grams > cash + 1e-8:
            continue
        if entries_by_method['authorized_band'] is None:
            entries_by_method['authorized_band'] = point
        if point[2] <= input_price and entries_by_method['input_price_cap'] is None:
            entries_by_method['input_price_cap'] = point
    periods = {'2h': {'minutes': 120}, '4h': {'minutes': 240}, '1d': {'days': 1}}
    outcomes = {}
    times = [q[0] for q in points]
    for label, period in periods.items():
        _, exit_quote, status = market_exit_quote(points, times, published, now, **period)
        if not exit_quote:
            outcomes[label] = unavailable(status)
            continue
        values = {method: mark(entry, exit_quote, fee, points, grams)['net_cny_per_gram'] if entry else 0.
                  for method, entry in entries_by_method.items()}
        outcomes[label] = {'status': 'valued', 'net_cny_per_gram': {**values, 'wait': 0.}}
    return {'status': 'compared', 'first_quote_status': first_status,
            'entries': {method: utc_text(point[1]) if point else None for method, point in entries_by_method.items()},
            'outcomes': outcomes}


def selected_horizon_outcome(value, published, expires, quotes, now):
    """Mark the actual advised buy size at its selected horizon when entry is reproducible."""
    from .jd_live_semantics import blocking_checks

    horizon = trade_horizon_parts(value.get('trade_horizon'))
    if horizon is None:
        return unavailable('horizon_not_recorded')
    if value.get('action') != 'buy':
        return unavailable('no_immediate_buy')
    grams = number(value.get('grams'))
    if not grams or blocking_checks(value):
        return unavailable('advice_not_actionable')
    entry, _, _ = entries(value, published, expires, quotes, now, grams=grams)
    if isinstance(entry, dict):
        return entry
    if value.get('price_condition') in ('at_or_above', 'at_or_below'):
        limit = number(value.get('price_cny'))
        if not limit or not price_met({'condition': value['price_condition'], 'price_cny': limit}, entry[2]):
            return unavailable('price_condition_not_met')
    fee = number(value.get('input_sell_fee_rate'))
    from .jd_live_entry_band import entry_band_status
    if (state := entry_band_status(value, entry[2], entry[3], fee)) not in ('no_band', 'in_band'):
        return unavailable(state)
    if case := value.get('immediate_buy_case'):
        from .trade_costs import immediate_buy_unit_payoff
        payoff = immediate_buy_unit_payoff(entry[2], case, fee)
        if not payoff or payoff['decision_target_net_cny_per_gram'] <= 0 or entry[3] <= case['risk_exit_cny']:
            return unavailable('entry_payoff_no_longer_valid')
    amount, unit = horizon
    elapsed = now - entry[1]
    if unit == 'd':
        if elapsed.days < amount:
            return unavailable('pending')
        period = {'days': amount}
    else:
        minutes = amount * (60 if unit == 'h' else 1)
        if elapsed.total_seconds() < minutes * 60:
            return unavailable('pending')
        period = {'minutes': minutes}
    points = list(observable_quotes(q for q in quotes if q[0] <= q[1] <= q[0] + MAX_GAP))
    _, exit_quote, status = market_exit_quote(points, [q[0] for q in points], entry[1], now, **period)
    return mark(entry, exit_quote, fee, points, grams) if exit_quote else unavailable(status)


def replay_one_branch(value, condition, mode, published, expires, quotes, now, grams):
    branch = review_branch({**condition, 'confirmation_mode': mode})
    fee = number(value.get('input_sell_fee_rate'))
    progress = {}
    immediate, confirmation, _ = entries({**value, 'review_conditions': [condition]}, published, expires, quotes, now,
                                         grams=grams, breakout_mode=mode, progress=progress)
    gap = progress.get('closest_trigger_gap_cny_per_gram')
    if gap is not None:
        progress['closest_trigger_gap_cny_per_gram'] = round(gap,2)
    outcomes = evaluate_entries(immediate, confirmation, branch, published, fee, quotes, now, grams)
    intraday = evaluate_entries(immediate, confirmation, branch, published, fee, quotes, now, grams, intraday=True)
    key = f'confirmed_{grams:g}g'
    evidence = (confirmation if isinstance(confirmation, dict) else
                {'status': 'confirmed', 'quoted_at': utc_text(confirmation[0]),
                 'observed_at': utc_text(confirmation[1]), 'buy_cny_per_gram': confirmation[2]})
    if earlier := progress.pop('earlier_unfunded_confirmations', None):
        evidence['earlier_unfunded_confirmations'] = earlier
    return {'branch': branch, 'threshold_cny': condition['price_cny'], 'confirmation': evidence,
            'observation_progress': progress,
            'intraday_horizons': [{'minutes': row['minutes'], 'target_at': row['target_at'], key: row[key]}
                                  for row in intraday],
            'horizons': [{'trading_days': row['trading_days'], 'target_at': row['target_at'],
                          key: row[key]} for row in outcomes]}


def shallow_level_sensitivity(value, condition, archived_quotes, published, expires, quotes, now, grams):
    """Test an alternative zone anchored to the analysis inputs available at the time."""
    anchor = stamp(archived_quotes.get('as_of'))
    lows = [low for w in archived_quotes.get('buy_price_windows_15m', []) if (low := number(w.get('low')))]
    if (archived_quotes.get('status') != 'available' or not anchor or anchor > published
            or anchor != stamp(value.get('input_quote_at')) or not lows):
        return unavailable('archived_bank_quotes_unavailable')
    sampled_low = min(lows)
    shift = round(sampled_low - condition['price_cny'], 2)
    if shift <= 0:
        return {'status': 'already_at_or_above_sampled_low', 'sampled_low_cny': sampled_low}
    review = condition['buy_review']
    zone = review['zone']
    candidate_review = {**review, 'recovery_price_cny': round(review['recovery_price_cny'] + shift, 2),
                        'max_buy_price_cny': round(review['max_buy_price_cny'] + shift, 2),
                        'zone': {**zone, 'floor_cny': round(zone['floor_cny'] + shift, 2)}}
    candidate = {**condition, 'price_cny': sampled_low, 'buy_review': candidate_review}
    candidate['pullback_depth'] = pullback_depth(candidate, archived_quotes, value.get('input_quote_at'), published)
    result = {'sampled_low_cny': sampled_low, 'trigger_shift_cny_per_gram': shift,
              'candidate_max_buy_cny': candidate_review['max_buy_price_cny']}
    if not eligible(candidate, number(value.get('input_minimum_buy_grams'))):
        return {'status': 'shifted_zone_incompatible_with_original_terms', **result}
    payoff = bank_review_payoff(candidate_review['max_buy_price_cny'], grams, zone, value.get('input_sell_fee_rate'))
    cutoff = watch_deadline({**value, 'expires_at': utc_text(expires)}, condition)
    if watch := value.get('buy_watch'):
        value = {**value, 'buy_watch': {**watch, 'expires_at': utc_text(cutoff)}}
    return {'status': 'replayed', **result, f'payoff_{grams:g}g_at_candidate_cap_cny': payoff,
            'replay': replay_one_branch(value, candidate, None, published, min(expires, cutoff), quotes, now, grams)}


def trim_observation_windows(windows, cutoff):
    while windows and windows[-1][1] >= cutoff:
        windows.pop()
    if windows and windows[-1][2] > cutoff:
        owner, start, _ = windows[-1]
        windows[-1] = owner, start, cutoff


def pullback_observation_windows(history):
    """Split renewed conditions into disjoint windows within each bank watch."""
    result = defaultdict(dict)
    plan_id = None
    active = {}

    def save():
        for key, windows in active.items():
            for owner, start, end in windows:
                result[owner][key] = start, end

    for advice_id, published, expires, value, _ in history:
        watch = value.get('buy_watch') or {}
        if watch.get('id') != plan_id:
            for windows in active.values():
                trim_observation_windows(windows, published)
            save()
            active = {}
            plan_id = watch.get('id')
        if not plan_id:
            continue
        advice = {**value, 'expires_at': utc_text(expires)}
        for condition in value.get('review_conditions', []):
            if not zoned_pullback(condition) or not (end := watch_deadline(advice, condition)):
                continue
            windows = active.setdefault(condition_key(condition), [])
            trim_observation_windows(windows, max(published, end))
            start = max(published, windows[-1][2]) if windows else published
            if start < end:
                windows.append((advice_id, start, end))
    save()
    return result


def independent_branch_replay(value, published, expires, quotes, now, *, archived_quotes=None, grams=GRAMS,
                              pullback_windows=None):
    """Use each condition alone and preserve the original observation window."""
    watch = value.get('buy_watch')
    reused = watch and stamp(watch.get('starts_at')) != published
    minimum = number(value.get('input_minimum_buy_grams'))
    cases = []
    for condition in value.get('review_conditions', []):
        if not eligible(condition, minimum):
            continue
        start, replay_value = published, value
        if watch and pullback_windows is not None and zoned_pullback(condition):
            window = pullback_windows.get(condition_key(condition))
            if not window:
                continue
            start, end = window
            replay_value = {**value, 'buy_watch': {**watch, 'expires_at': utc_text(end)}}
        elif reused:
            continue
        if archived_quotes and 'pullback_depth' not in condition and (depth := pullback_depth(
                condition, archived_quotes, value.get('input_quote_at'), published)):
            condition = {**condition, 'pullback_depth': depth}
        for route in watch_routes([condition]):
            mode = route.get('confirmation_mode')
            result = replay_one_branch(replay_value, condition, mode, start, expires, quotes, now, grams)
            if replay_value is not value:
                result.update(observation_starts_at=utc_text(start), observation_ends_at=utc_text(end))
            if zoned_pullback(condition) and archived_quotes is not None:
                result['sampled_low_sensitivity'] = shallow_level_sensitivity(replay_value, condition, archived_quotes,
                                                                             start, expires, quotes, now, grams)
            cases.append(result)
    return cases


def review_branch(route):
    if route.get('renewed_pullback'):
        return 'renewed_pullback'
    if route.get('trigger_kind') == 'price_touch':
        return {'at_or_above': 'buy_price_rise_touch', 'at_or_below': 'buy_price_drop_touch'}.get(
            route.get('condition'), 'buy_price_touch')
    if route.get('bank_breakout'):
        if route['bank_breakout'].get('earlier_high'):
            return 'breakout_extension'
        mode = route.get('confirmation_mode')
        return 'breakout_continuation' if mode == 'continuation' else (
            'breakout_retest' if mode == 'retest' else 'breakout_observation')
    if route.get('buy_review'):
        if route.get('condition') == 'at_or_above':
            return 'breakout_entry_retest'
        if not zoned_pullback(route):
            return 'pullback_recovery'
        depth = route.get('pullback_depth')
        return f'{depth}_pullback' if depth in ('shallow', 'deep') else 'zoned_pullback'
    return 'unclassified'


def observed_buy_event(event):
    if event['id'].startswith(ENTRY_EVENT_PREFIX):
        return True
    if not event['id'].startswith('live-price:'):
        return False
    data = event['data']
    return (not data.get('order_key') and (data.get('renewed_pullback')
            or data.get('quote_side') == 'buy' and not data.get('buy_review')))


def advice_outcome(run_status, event_id, covered, value):
    from .jd_live_semantics import blocking_checks
    if run_status != 'completed':
        return run_status
    if covered is None:
        return 'coverage_unknown'
    if event_id not in covered:
        return 'not_covered'
    if not value:
        return 'no_advice'
    if blocking_checks(value):
        return 'needs_review'
    if value.get('action') == 'buy':
        return 'buy_suggested'
    if any(order.get('kind') == 'limit_buy' and not order.get('checks')
           for order in value.get('suggested_orders', [])):
        return 'conditional_buy_suggested'
    return 'no_buy_suggested'


def elapsed_seconds(start, end):
    return round((end - start).total_seconds(), 1) if start and end and end >= start else None


def first_observed_quote(conn, bank, start, cutoff):
    if cutoff < start:
        return None
    return conn.execute(
        'SELECT quoted_at,buy_price_cny,sell_price_cny,observed_at FROM jd_live_quote_samples '
        'WHERE bank=? AND quoted_at BETWEEN ? AND ? AND observed_at>=quoted_at AND observed_at<=? '
        'ORDER BY observed_at,quoted_at DESC LIMIT 1', (bank, utc_text(start), utc_text(cutoff), utc_text(cutoff))).fetchone()


def first_review_quote(conn, bank, start, cutoff, archive):
    sample = first_observed_quote(conn, bank, start, cutoff)
    if sample is not None or not archive or cutoff < start:
        return sample
    start, cutoff = utc_text(start), utc_text(cutoff)
    return min((row for key, row in archive.items() if start <= key and row[3] <= cutoff),
               key=lambda row: (row[3], -stamp(row[0]).timestamp()), default=None)


def first_delayed_horizon_quote(conn, bank, target, strict_deadline, cutoff, archive):
    """Choose the first fresh quote received after the regular horizon window."""
    if cutoff <= strict_deadline:
        return None
    start, deadline, end = map(utc_text, (target, strict_deadline, cutoff))
    tape = conn.execute('SELECT quoted_at,buy_price_cny,sell_price_cny,observed_at FROM jd_live_quote_samples '
                        'WHERE bank=? AND quoted_at BETWEEN ? AND ? AND observed_at>? AND observed_at<=?',
                        (bank, start, end, deadline, end))
    candidates = [row for row in tape if timedelta(0) <= stamp(row[3]) - stamp(row[0]) <= MAX_GAP]
    candidates.extend(row for key, row in (archive or {}).items() if start <= key <= end and deadline < row[3] <= end)
    return min(candidates, key=lambda quote: (quote[3], -stamp(quote[0]).timestamp()), default=None)


def quote_source(sample):
    return (sample[4] if len(sample) > 4 else 'bank_quote_tape') if sample else None


def confirmation_sample(conn, bank, quoted, price, archived_at, archive):
    if quoted is None or price is None:
        return None
    timestamp = utc_text(quoted)
    row = conn.execute('SELECT quoted_at,buy_price_cny,sell_price_cny,observed_at '
                       'FROM jd_live_quote_samples WHERE bank=? AND quoted_at=? AND observed_at<=?',
                       (bank, timestamp, utc_text(archived_at))).fetchone() or archive.get(timestamp)
    return row if row and row[1] == price and timestamp <= row[3] <= utc_text(archived_at) else None


def observed_entry_marks(conn, bank, confirmed, price, fee, published, publication_quote, target, exit_quote,
                         grams, entry_checks, confirmed_quote=None, sizing=None):
    confirmation_key = f'at_confirmation_{grams:g}g'
    publication_key = f'after_analysis_{grams:g}g'
    if fee is None or fee >= 1:
        return {confirmation_key: unavailable('fee_unknown'), publication_key: unavailable('fee_unknown')}
    sampled = conn.execute('SELECT quoted_at,observed_at,buy_price_cny,sell_price_cny FROM jd_live_quote_samples '
                           'WHERE bank=? AND quoted_at>=? AND quoted_at<? AND observed_at>=quoted_at AND observed_at<=? '
                           'ORDER BY quoted_at', (bank, utc_text(confirmed), exit_quote[0], exit_quote[3]))
    quotes = [(stamp(quoted), stamp(seen), buy, sell) for quoted, seen, buy, sell in sampled]
    exit_point = stamp(exit_quote[0]), stamp(exit_quote[3]), exit_quote[1], exit_quote[2]
    quotes.append(exit_point)
    entry = quotes[0] if quotes[0][0] == confirmed and quotes[0][2] == price else None
    if quote_source(confirmed_quote) == 'analysis_archive':
        entry = (confirmed, stamp(confirmed_quote[3]), confirmed_quote[1], confirmed_quote[2])
        quotes.insert(0, entry)
    if entry is None:
        entry = unavailable('confirmation_quote_missing')
    confirm_error, publication_error = entry_checks
    if confirm_error:
        entry = unavailable(confirm_error)
    if published is None:
        later = unavailable('analysis_not_published')
    elif published >= target or (publication_quote and stamp(publication_quote[3]) >= target):
        later = {'status': 'no_entry_by_horizon', 'net_cny': 0.0}
    elif not publication_quote:
        later = unavailable('publication_quote_missing')
    else:
        quoted, buy, sell, seen = publication_quote[:4]
        later = stamp(quoted), stamp(seen), buy, sell
        if quote_source(publication_quote) == 'analysis_archive':
            quotes.append(later)
            quotes.sort(key=lambda quote: quote[0])
    fixed_size_error = publication_error if not isinstance(later, dict) else None
    market_mark = mark(later, exit_point, fee, quotes, grams) if not fixed_size_error or sizing else None
    result = {confirmation_key: mark(entry, exit_point, fee, quotes, grams),
              publication_key: unavailable(fixed_size_error) if fixed_size_error else market_mark}
    if sizing and (marks := position_marks(sizing, market_mark)):
        result['position_size_marks'] = marks
    return result


def followup_quote(conn, bank, confirmed, price, minutes, now, *, fee=None, published=None, publication_quote=None,
                   grams=GRAMS, entry_checks=(None, None), confirmed_quote=None, archive=None, sizing=None):
    result = {'minutes': minutes}
    if not confirmed or price is None:
        return {**result, 'status': 'signal_unavailable'}
    target, deadline = intraday_horizon(stamp(confirmed_quote[3]) if confirmed_quote else confirmed, minutes)
    if deadline is None:
        return {**result, 'status': 'market_closed'}
    quote = first_review_quote(conn, bank, target, min(deadline, now), archive)
    if not quote:
        return {**result, 'status': 'pending' if now < deadline else 'quote_missing'}
    result.update(status='observed', quoted_at=quote[0], exit_quote_source=quote_source(quote),
                  change_cny_per_gram=round(quote[1] - price, 2))
    if fee is not None and fee < 1:
        exit_net = quote[2] * (1 - fee)
        after_analysis = (round(grams * (exit_net - publication_quote[1]), 2)
                          if not entry_checks[1] and publication_quote and stamp(publication_quote[3]) < target else None)
        result[f'hypothetical_{grams:g}g_net_cny'] = {
            'at_confirmation': round(grams * (exit_net - price), 2) if not entry_checks[0] else None,
            'after_analysis': after_analysis, 'wait': 0.0}
    result.update(observed_entry_marks(conn, bank, confirmed, price, fee, published, publication_quote, target, quote,
                                       grams, entry_checks, confirmed_quote, sizing))
    return result


def observed_review_horizons(conn, bank, confirmed, price, fee, published, publication_quote, now,
                             *, grams=GRAMS, entry_checks=(None, None), confirmed_quote=None, archive=None, sizing=None):
    """Mark fixed-size hypothetical additions at common trading-day horizons."""
    horizons = []
    entry_keys = (f'at_confirmation_{grams:g}g', f'after_analysis_{grams:g}g')
    for days in (1, 3):
        row = {'trading_days': days, 'wait': {'status': 'valued', 'net_cny': 0.0}}
        if not confirmed or not price:
            row['status'] = 'signal_unavailable'
            row.update({key: unavailable('signal_unavailable') for key in entry_keys})
            horizons.append(row)
            continue
        target, deadline = trading_horizon(stamp(confirmed_quote[3]) if confirmed_quote else confirmed, days)
        row['target_at'] = utc_text(target)
        cutoff = min(now, deadline)
        exit_quote = first_review_quote(conn, bank, target, cutoff, archive)
        if not exit_quote:
            status = 'pending' if now < deadline else 'horizon_quote_missing'
            row['status'] = status
            row.update({key: unavailable(status) for key in entry_keys})
            session_close = stamp(trading_session(target)['close_at']) - timedelta(microseconds=1)
            delayed_deadline = min(target + DELAYED_HORIZON_WINDOW, session_close)
            if delayed_deadline > deadline:
                sensitivity = {'trading_days': days, 'target_at': utc_text(target), 'deadline_at': utc_text(delayed_deadline),
                               'status': 'pending' if now < delayed_deadline else 'horizon_quote_missing'}
                delayed = first_delayed_horizon_quote(conn, bank, target, deadline, min(now, delayed_deadline), archive)
                if delayed:
                    sensitivity.update(status='observed', exit_quote_at=delayed[0], exit_observed_at=delayed[3],
                                       exit_quote_source=quote_source(delayed),
                                       seconds_after_target=elapsed_seconds(target, stamp(delayed[3])))
                    sensitivity.update(observed_entry_marks(conn, bank, confirmed, price, fee, published,
                                       publication_quote, target, delayed, grams, entry_checks, confirmed_quote, sizing))
                row['delayed_quote_sensitivity'] = sensitivity
            horizons.append(row)
            continue
        row['status'] = 'observed'
        row['exit_quote_at'] = exit_quote[0]
        row['exit_quote_source'] = quote_source(exit_quote)
        row.update(observed_entry_marks(conn, bank, confirmed, price, fee, published, publication_quote, target,
                                        exit_quote, grams, entry_checks, confirmed_quote, sizing))
        horizons.append(row)
    return horizons


def compare_review_timings(episodes, grams):
    confirmation_key = f'at_confirmation_{grams:g}g'
    publication_key = f'after_analysis_{grams:g}g'
    by_branch = defaultdict(lambda: defaultdict(list))
    for path in episodes:
        horizons = [(f"{row['minutes']}m", row) for row in path['quote_followups']]
        horizons.extend((f"{row['trading_days']}d", row) for row in path['trading_day_followups'])
        for label, row in horizons:
            early, late = row.get(confirmation_key, {}), row.get(publication_key, {})
            pair = (early['net_cny'], late['net_cny']) if early.get('status') == late.get('status') == 'valued' else None
            by_branch[path['branch']][label].append(pair)

    result = {}
    for branch, horizons in by_branch.items():
        result[branch] = {}
        for label, pairs in horizons.items():
            matched = [pair for pair in pairs if pair is not None]
            count = len(matched)
            early_better = sum(early > late for early, late in matched)
            late_better = sum(late > early for early, late in matched)
            result[branch][label] = {
                'reviewed_episodes': len(pairs), 'paired_samples': count,
                'confirmation_better': early_better, 'after_analysis_better': late_better,
                'same': count - early_better - late_better,
                'confirmation_above_wait': sum(early > 0 for early, _ in matched),
                'after_analysis_above_wait': sum(late > 0 for _, late in matched),
                'mean_confirmation_edge_cny': round(sum(early - late for early, late in matched) / count, 2) if count else None,
            }
    return result


def bank_quotes_during_review(conn, bank, account, archived_at, released, publication_quote):
    quote = account.get('quote') or {}
    input_at = stamp(quote.get('quoted_at'))
    buy = number(quote.get('buy_price_cny'))
    if (account.get('status') != 'fresh' or quote.get('status') != 'fresh' or not buy
            or not input_at or input_at > archived_at):
        return {}
    data = {'input_quote_at': utc_text(input_at), 'input_buy_cny': buy}
    if released and archived_at < released:
        rows = conn.execute('SELECT quoted_at,observed_at,buy_price_cny FROM jd_live_quote_samples '
                            'WHERE bank=? AND quoted_at>? AND quoted_at<=? AND observed_at>=quoted_at '
                            'AND observed_at>? AND observed_at<=?',
                            (bank, utc_text(input_at), utc_text(released), utc_text(archived_at), utc_text(released)))
        points = ((stamp(quoted), stamp(seen), price) for quoted, seen, price in rows)
        prices = [price for _, _, price in observable_quotes(points)]
        if prices:
            data.update(samples_during_analysis=len(prices), lowest_buy_during_analysis_cny=min(prices),
                        highest_buy_during_analysis_cny=max(prices))
    if publication_quote:
        data['first_buy_after_publication_cny'] = publication_quote[1]
        data['buy_change_from_input_cny_per_gram'] = round(publication_quote[1] - buy, 2)
    return data


def retest_price_evidence(route, confirmed, quote_path):
    input_at = stamp(quote_path.get('input_quote_at'))
    if not confirmed or not input_at or confirmed > input_at:
        return {}
    if not (at_input := breakout_retest_price_status(route, quote_path.get('input_buy_cny'))):
        return {}
    data = {'retest_price_status_at_input': at_input}
    if sampled := breakout_retest_price_status(route, quote_path.get('highest_buy_during_analysis_cny')):
        data['sampled_above_retest_zone_during_analysis'] = sampled == 'above_retest_zone'
    if after := breakout_retest_price_status(route, quote_path.get('first_buy_after_publication_cny')):
        data['retest_price_status_after_publication'] = after
    return data


def observed_reviews(conn, bank, model, limit, now, *, grams=GRAMS, bank_inputs=None):
    """Actual review events and outcomes, with a separately labeled quote comparison."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name IN ('ai_runs','ai_views')")}
    if tables != {'ai_runs', 'ai_views'}:
        return {'status': 'history_unavailable', 'cases': [], 'by_branch': {}, 'timing_comparison': {}}
    rows = conn.execute("""
        SELECT r.id,r.run_id,r.status,r.started_at,r.completed_at,
               json_extract(v.view_json,'$._covered_event_ids'),
               a.id,a.created_at,a.expires_at,a.advice_json,
               json_extract(s.value,'$.trigger_events'),
               json_extract(s.value,'$.event_coverage'),
               json_extract(v.view_json,'$._valid_entry_confirmations'),json_extract(s.value,?),s.updated_at
        FROM (SELECT * FROM ai_runs WHERE analyst=? AND started_at<=? ORDER BY id DESC LIMIT ?) r
        LEFT JOIN state s ON s.key='ai_model_input:'||r.run_id||':'||r.analyst
        LEFT JOIN ai_views v ON v.rowid=r.view_rowid
        LEFT JOIN jd_live_advice a ON a.view_id=r.view_rowid AND a.analyst=r.analyst AND a.bank=?
        ORDER BY r.id DESC
    """, (f'$.live_readonly_accounts.accounts.{bank}', model, utc_text(now), limit, bank)).fetchall()
    cases = []
    summary = defaultdict(lambda: defaultdict(int))
    episodes = {}
    archive = archived_quote_samples(conn, bank, model, now)
    for attempt, run_id, status, start, finish, covered, advice_id, published, expires, raw, events, sent, valid, source, archived_at in rows:
        if not (archived_at:=stamp(archived_at)) or archived_at>now:
            continue
        finished=stamp(finish)
        if finished and finished>now:
            status='running'
            finish,finished,covered,advice_id,published,expires,raw,valid=(None,)*8
        # Current Codex archives are scoped to the submitted events and omit the duplicate coverage list.
        sent_ids = set(json.loads(sent).get(model, [])) if sent is not None else None
        value = json.loads(raw) if raw else {}
        account = json.loads(source) if source else {}
        if bank_inputs is not None and status == 'completed' and advice_id and account.get('status') == 'fresh':
            quote = account.get('quote') or {}
            if (quote.get('status') == 'fresh' and (at := stamp(quote.get('quoted_at'))) and at <= archived_at
                    and (buy := number(quote.get('buy_price_cny')))):
                bank_inputs.append((attempt, archived_at, at, buy))
        if not events:
            continue
        fee = number(account.get('sell_fee_rate', value.get('input_sell_fee_rate')))
        cash = number((account.get('new_buy_capacity_at_input') or {}).get(
            'cash_after_buy_orders_cny', value.get('input_participation_cash_cny')))
        minimum = number(account.get('minimum_buy_grams', value.get('input_minimum_buy_grams')))
        account_status = account.get('status', (value.get('input_data_status') or {}).get('account'))
        quote_status = (account.get('quote') or {}).get('status', value.get('input_quote_status'))
        if account_status not in (None, 'fresh') or quote_status not in (None, 'fresh'):
            capacity_error = 'input_not_fresh'
        elif minimum is not None and grams < minimum:
            capacity_error = 'below_bank_minimum'
        else:
            capacity_error = 'cash_unknown' if cash is None else None
        events = [e for e in json.loads(events)
                  if (sent_ids is None or e['id'] in sent_ids) and e.get('data', {}).get('bank') == bank
                  and observed_buy_event(e)]
        if not events:
            continue
        released = stamp(published)
        started = stamp(start)
        covered_ids = json.loads(covered) if covered is not None else None
        valid_confirmations = json.loads(valid) if valid is not None else {}
        mark = first_review_quote(conn, bank, released, min(now, released + MAX_GAP), archive) if released else None
        quote_path = bank_quotes_during_review(conn, bank, account, archived_at, released, mark)
        counted = set()
        for e in events:
            outcome = advice_outcome(status, e['id'], covered_ids, value)
            confirmations = valid_confirmations.get(e['id'])
            valid_keys = {tuple(key) for key in confirmations} if confirmations is not None else None
            buy_basis = {confirmation_key(r) for r in value.get('entry_trigger_routes', [])}
            paths = []
            routes = e['data'].get('routes', [])
            if e['id'].startswith('live-price:'):
                data = e['data']
                condition, _, _ = stored_price_condition(conn, model, data)
                routes = [{**data, 'condition': (condition or {}).get('condition'),
                           'trigger_kind': 'price_touch', 'confirmed_at': data.get('quoted_at')}]
            origin = None
            if any(map(zoned_pullback, routes)):
                origin = conn.execute("SELECT view_id,created_at,json_extract(advice_json,'$.input_quote_at') "
                                      "FROM jd_live_advice WHERE id=? AND bank=? AND analyst=?",
                                      (e['data'].get('advice_id'), bank, model)).fetchone()
            evidence = archived_bank_quotes(conn, bank, model, origin[0]) if origin else {}
            for route in routes:
                confirmed = stamp(route.get('confirmed_at'))
                if evidence and confirmed and (published_at := stamp(origin[1])) and published_at <= confirmed:
                    if depth := pullback_depth(route, evidence, origin[2], published_at):
                        route = {**route, 'pullback_depth': depth}
                branch = review_branch(route)
                key = confirmation_key(route)
                if valid_keys is not None and key not in valid_keys:
                    path_outcome = 'signal_invalidated_at_publication'
                elif outcome in ('buy_suggested', 'conditional_buy_suggested') and buy_basis and key not in buy_basis:
                    path_outcome = 'not_buy_basis'
                else:
                    path_outcome = outcome
                price = number(route.get('price_cny'))
                confirmed_quote = confirmation_sample(conn, bank, confirmed, price, archived_at, archive)
                observed_at = stamp(confirmed_quote[3]) if confirmed_quote else None
                confirmation_error, publication_error = (
                    capacity_error or ('insufficient_input_cash' if entry and grams * entry > cash + 1e-8 else None)
                    for entry in (price, mark[1] if mark else None))
                if observed_at is None:
                    confirmation_error = 'confirmation_quote_missing'
                entry_checks = confirmation_error, publication_error
                sizing = None
                if confirmed_quote and mark and path_outcome in (
                        'buy_suggested', 'conditional_buy_suggested', 'no_buy_suggested', 'not_buy_basis'):
                    if advice_window_open(expires, stamp(mark[3])) and trading_session(stamp(mark[0]))['is_open']:
                        sizing = position_sizes(value, account, mark[1], fee, route)
                usable_sizing = sizing if sizing and sizing['status'] == 'available' else None
                path = {
                    'branch': branch, 'outcome': path_outcome, 'threshold_cny': route.get('threshold_cny'),
                    **({'trigger_kind': route['trigger_kind']} if route.get('trigger_kind') else {}),
                    **({'condition_key': key[0]} if key[0] else {}),
                    **retest_price_evidence(route, confirmed, quote_path),
                    'confirmed_at': route.get('confirmed_at'), 'confirmed_buy_cny': price,
                    'confirmation_observed_at': utc_text(observed_at) if observed_at else None,
                    'confirmation_quote_source': quote_source(confirmed_quote),
                    'quote_delivery_seconds': elapsed_seconds(confirmed, observed_at),
                    'seconds_to_start': elapsed_seconds(observed_at, started),
                    'seconds_to_completion': elapsed_seconds(observed_at, finished),
                    'quote_change_to_publication_cny': round(mark[1] - price, 2) if mark and price else None,
                    **({'position_size_at_publication': sizing} if sizing else {}),
                    'quote_followups': [followup_quote(conn, bank, confirmed, price, minutes, now, fee=fee,
                                                       published=released, publication_quote=mark, grams=grams,
                                                       entry_checks=entry_checks, confirmed_quote=confirmed_quote,
                                                       archive=archive, sizing=usable_sizing)
                                        for minutes in (15, 60, *INTRADAY_REVIEW_MINUTES)],
                    'trading_day_followups': observed_review_horizons(conn, bank, confirmed, price, fee,
                                                                     released, mark, now, grams=grams,
                                                                     entry_checks=entry_checks,
                                                                     confirmed_quote=confirmed_quote, archive=archive,
                                                                     sizing=usable_sizing),
                }
                paths.append(path)
                if released and confirmed and path_outcome in (
                        'buy_suggested', 'conditional_buy_suggested', 'no_buy_suggested', 'not_buy_basis'):
                    episode = (branch, key[0] or e['id'], confirmed)
                    publication = released, attempt
                    if episode not in episodes or publication < episodes[episode][0]:
                        episodes[episode] = (publication, path)
                if (branch, path_outcome) not in counted:
                    summary[branch][path_outcome] += 1
                    counted.add((branch, path_outcome))
            cases.append({'run_id': run_id, 'attempt_id': attempt, 'event_id': e['id'], 'started_at': start, 'completed_at': finish,
                          'origin_advice_id': e['data'].get('advice_id'),
                          'event_queued_at': e.get('observed_at'),
                          'analysis_seconds': elapsed_seconds(started, finished),
                          'advice_id': advice_id, 'advice_action': value.get('action'), 'outcome': outcome,
                          'advice_buy_grams': number(value.get('grams')) if value.get('action') == 'buy' else None,
                          'post_publication_quote_at': mark[0] if mark else None,
                          'post_publication_quote_source': quote_source(mark),
                          **({'bank_quote_path':quote_path} if quote_path else {}), 'paths': paths})
    archived = sum(1 for row in rows if (at:=stamp(row[-1])) and at<=now)
    matched_paths = [path for _, path in episodes.values()]
    return {'status': 'available' if archived else 'input_archives_unavailable',
            'examined_runs': len(rows), 'archived_runs': archived, 'cases': cases, 'by_branch': summary,
            'timing_comparison': compare_review_timings(matched_paths, grams),
            'position_size_comparison': summarize_position_sizes(matched_paths),
            'position_size_delayed_sensitivity': summarize_position_sizes(matched_paths, delayed=True)}


def plain_buy_review_index(cases):
    result = defaultdict(list)
    for case in cases:
        for path in case['paths']:
            if path.get('trigger_kind') == 'price_touch' and path['branch'] != 'renewed_pullback' and path.get('condition_key'):
                result[(case['origin_advice_id'], path['condition_key'])].append({
                    'attempt_id': case['attempt_id'], 'observed_touch_at': path['confirmed_at'],
                    'event_queued_at': case.get('event_queued_at'), 'outcome': path['outcome']})
    return result


def plain_buy_queue_markers(conn, bank, model, now):
    """Recover exact queue markers still present in the price-monitor state."""
    markers = {}
    for key, raw, updated in conn.execute('SELECT key,value,updated_at FROM state WHERE key LIKE ?',
                                          (f'live-price-watch:{model}:%:{bank}:%',)):
        if not (saved := stamp(updated)) or saved > now:
            continue
        value = json.loads(raw)
        advice_id = value.get('advice_id')
        fingerprint = key.rsplit(':', 1)[-1]
        event = value.get('event_id') or ''
        base = f'live-price:{model}:{bank}:{advice_id}:{fingerprint}'
        if not advice_id or not (queued := stamp(value.get('triggered_at'))) or queued > saved:
            continue
        if event != base and not event.startswith(base+':'):
            continue
        idx = advice_id, fingerprint
        if idx not in markers or queued > markers[idx][0]:
            markers[idx] = queued, event
    return markers


def latched_at_model_input(condition, value, points, published):
    input_at = stamp(value.get('input_quote_at'))
    buy = number(value.get('input_buy_quote_cny'))
    if value.get('input_quote_status') != 'fresh' or not input_at or not buy or not price_met(condition, buy):
        return False
    left_side = False
    for quoted, _, buy, _ in points:
        if quoted <= input_at:
            continue
        if not price_met(condition, buy):
            left_side = True
        elif left_side and quoted >= published:
            return False
    return True


def plain_buy_quote_observations(advice_id, value, published, expires, quotes, now, reviews, bank_inputs,
                                *, markers=None, discards=None, suppressions=None):
    """Show whether each ordinary price level was reached on available quotes."""
    conditions = [item for item in value.get('review_conditions', []) if plain_buy_observation(item)]
    if not conditions or expires <= published:
        return []
    input_at = stamp(value.get('input_quote_at')) if value.get('input_quote_status') == 'fresh' else None
    earliest = min(input_at, published) if input_at else published
    tape = list(observable_quotes(p for p in quotes if earliest <= p[0] <= p[1] < expires and p[1] <= now))
    points = [p for p in tape if p[0] >= published]
    complete = now >= expires and bool(points) and complete_sampling(published, expires, points)
    available = []
    for condition in conditions:
        threshold = condition['price_cny']
        direction = condition['condition']
        row = {'condition': direction, 'threshold_cny': threshold,
               'expires_at': utc_text(expires) if expires != OPEN_ADVICE_END else None,
               'quote_samples': len(points)}
        gap = None
        if points:
            closest = (min if direction == 'at_or_below' else max)(p[2] for p in points)
            gap = threshold - closest if direction == 'at_or_above' else closest - threshold
            row.update(extreme_buy_cny=closest, distance_to_threshold_cny_per_gram=round(max(0., gap), 2))
        first = None
        if gap is not None and gap <= 0:
            status = 'threshold_sampled'
            first = next(p for p in points if price_met(condition, p[2]))
            row['first_threshold_sample_at'] = utc_text(first[0])
        elif now < expires:
            status = 'pending'
        else:
            status = 'threshold_not_sampled' if complete else 'quote_coverage_incomplete'
        key = advice_id, condition_key(condition)
        attempts = [attempt for attempt in reviews.get(key, [])
                    if (queued := stamp(attempt.get('event_queued_at')) or stamp(attempt['observed_touch_at']))
                    and published <= queued < expires and queued <= now]
        marker = (markers or {}).get(key)
        rejected = [event for event in (discards or {}).get(key, [])
                    if (queued := stamp(event['queued_at'])) and published <= queued < expires]
        if rejected:
            row['discarded_events'] = rejected
        suppressed = [event for event in (suppressions or {}).get(key, [])
                      if (evaluated := stamp(event['evaluated_at'])) and published <= evaluated < expires]
        if suppressed:
            row['suppressed_touches'] = suppressed
        if attempts:
            row.update(review_archive_status='review_archived', review_attempts=attempts)
        elif rejected:
            row['review_archive_status'] = 'queue_discarded'
        elif marker and published <= marker[0] < expires and marker[0] <= now:
            row.update(review_archive_status='queued_without_archived_review',
                       retained_queue_marker={'event_id': marker[1], 'queued_at': utc_text(marker[0])})
        elif first:
            other_reviews = [attempt for attempt, archived, quoted, buy in bank_inputs
                             if first[0] <= quoted <= archived and first[1] <= archived < expires and price_met(condition, buy)]
            if other_reviews:
                row.update(review_archive_status='price_seen_in_other_analysis', other_review_attempt_ids=other_reviews)
            elif suppressed:
                row['review_archive_status'] = 'touch_suppressed'
            else:
                row['review_archive_status'] = ('threshold_already_met_at_input' if latched_at_model_input(
                    condition, value, tape, published) else 'no_matching_archived_review')
        elif suppressed:
            row['review_archive_status'] = 'touch_suppressed'
        available.append({**row, 'status': status})
    return available


def report(conn, bank, model, limit, now, *, grams=GRAMS):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='jd_live_quote_samples'").fetchone():
        return {'status': 'sampling_not_initialized', 'cases': []}
    cases = []
    recent = conn.execute('SELECT id,created_at,expires_at,advice_json,view_id FROM jd_live_advice '
                          'WHERE bank=? AND analyst=? AND julianday(created_at)<=julianday(?) '
                          'ORDER BY id DESC LIMIT ?', (bank, model, utc_text(now), limit + 1)).fetchall()
    history = []
    for advice_id, created, expires, raw, view_id in recent:
        published = stamp(created)
        end = stamp(expires) if expires is not None else history[-1][1] if history else OPEN_ADVICE_END
        if published and published <= now and end:
            history.append((advice_id, published, end, json.loads(raw), view_id))
    windows = pullback_observation_windows(reversed(history))
    next_publications = {older[0]: newer[1] for newer, older in zip(history, history[1:])}
    bank_inputs = []
    observed = observed_reviews(conn, bank, model, limit, now, grams=grams, bank_inputs=bank_inputs)
    plain_reviews = plain_buy_review_index(observed['cases'])
    queue_markers = plain_buy_queue_markers(conn, bank, model, now)
    plain_discards = defaultdict(list)
    for event in plain_buy_discards(conn, model):
        if event['bank'] == bank and (discarded_at := stamp(event['discarded_at'])) and discarded_at <= now:
            plain_discards[(event['advice_id'], event['condition_key'])].append(event)
    plain_suppressions = defaultdict(list)
    for event in plain_buy_suppressions(conn, model):
        if event['bank'] == bank and (at := stamp(event['evaluated_at'])) and at <= now:
            plain_suppressions[(event['advice_id'], event['condition_key'])].append(event)
    has_history = conn.execute("SELECT 1 FROM sqlite_master WHERE name='ai_views'").fetchone()
    for advice_id, published, end, value, view_id in history[:limit]:
        input_at = stamp(value.get('input_quote_at')) if value.get('input_quote_status') == 'fresh' else None
        earliest = min(input_at, published) if input_at else published
        rows = conn.execute('SELECT quoted_at,observed_at,buy_price_cny,sell_price_cny FROM jd_live_quote_samples '
                            'WHERE bank=? AND quoted_at>=? AND observed_at>=quoted_at AND observed_at<=? ORDER BY quoted_at',
                            (bank, utc_text(earliest), utc_text(now))).fetchall()
        points = [(stamp(q), stamp(o), buy, sell) for q, o, buy, sell in rows]
        watch = value.get('buy_watch')
        if watch:
            replacement = conn.execute("SELECT created_at FROM jd_live_advice WHERE bank=? AND analyst=? "
                                       "AND id>? AND COALESCE(json_extract(advice_json,'$.buy_watch.id'),'')!=? "
                                       "AND julianday(created_at)<=julianday(?) ORDER BY id LIMIT 1",
                                       (bank, model, advice_id, watch['id'], utc_text(now))).fetchone()
            if replacement and (replacement_at:=stamp(replacement[0])) and replacement_at<=now:
                watch['expires_at'] = utc_text(min(stamp(watch['expires_at']), replacement_at))
        archived_quotes = {}
        if has_history and any(map(zoned_pullback, value.get('review_conditions', []))):
            archived_quotes = archived_bank_quotes(conn, bank, model, view_id)
            for condition in value['review_conditions']:
                if depth := pullback_depth(condition, archived_quotes, value.get('input_quote_at'), published):
                    condition['pullback_depth'] = depth
        immediate, confirmed, branch = entries(value, published, end, points, now, grams=grams)
        fee = number(value.get('input_sell_fee_rate'))
        cases.append({'advice_id': advice_id, 'published_at': published.isoformat(),
                      'advice_trade_horizon': value.get('trade_horizon'),
                      'publication_entry': value.get('publication_entry'),
                      'entry_window_comparison': entry_window_comparison(
                          value, published, min(end, next_publications.get(advice_id, end)), points, now),
                      'selected_horizon_outcome': selected_horizon_outcome(value, published, end, points, now),
                      'horizons': evaluate_entries(immediate, confirmed, branch, published, fee, points, now, grams),
                      'intraday_horizons': evaluate_entries(immediate, confirmed, branch, published, fee, points, now,
                                                           grams, intraday=True),
                      'plain_buy_quote_observations': plain_buy_quote_observations(
                          advice_id, value, published, min(end, next_publications.get(advice_id, end)), points, now,
                          plain_reviews, bank_inputs, markers=queue_markers, discards=plain_discards,
                          suppressions=plain_suppressions),
                      'independent_branch_replay': independent_branch_replay(value, published, end, points, now,
                                                                            archived_quotes=archived_quotes, grams=grams,
                                                                            pullback_windows=windows.get(advice_id, {}))})
    fee_reference = conn.execute("""SELECT id,json_extract(advice_json,'$.input_sell_fee_rate') AS fee
        FROM jd_live_advice WHERE bank=? AND analyst=? AND julianday(created_at)<=julianday(?)
        AND fee>=0 AND fee<1 ORDER BY id DESC LIMIT 1""", (bank, model, utc_text(now))).fetchone() or (None, None)
    market_breakouts = market_breakout_baseline(conn, bank, now, fee_reference[1])
    market_breakouts['fee_reference_advice_id'] = fee_reference[0]
    selected = {}
    recorded = (case['advice_trade_horizon'] for case in cases if trade_horizon_parts(case['advice_trade_horizon']))
    for horizon in dict.fromkeys((*PRIMARY_HORIZONS, *recorded)):
        values = [case['selected_horizon_outcome']['net_cny_per_gram'] for case in cases
                  if case['advice_trade_horizon'] == horizon and case['selected_horizon_outcome']['status'] == 'valued']
        selected[horizon] = {'valued': len(values), 'positive': sum(value > 0 for value in values),
                             'mean_net_cny_per_gram': round(mean(values), 4) if values else None}
    windows = [case['entry_window_comparison'] for case in cases]
    paired = {}
    for horizon in PRIMARY_HORIZONS:
        results = [(case['outcomes'][horizon], case['entries']) for case in windows if case['status'] == 'compared'
                   and case['outcomes'][horizon]['status'] == 'valued' and any(case['entries'].values())]
        deltas = [result['net_cny_per_gram']['authorized_band'] - result['net_cny_per_gram']['input_price_cap']
                  for result, _ in results]
        extra = [result['net_cny_per_gram']['authorized_band'] for result, entries in results
                 if entries['authorized_band'] and not entries['input_price_cap']]
        paired[horizon] = {'valued': len(results), 'better': sum(delta > 0 for delta in deltas),
                           'worse': sum(delta < 0 for delta in deltas),
                           'additional_profitable_entries': sum(net > 0 for net in extra),
                           'additional_losing_entries': sum(net < 0 for net in extra),
                           'mean_delta_cny_per_gram': round(mean(deltas), 4) if deltas else None}
    return {'bank': bank, 'model': model, 'as_of': now.isoformat(), 'grams': grams,
            'selected_horizon_summary': selected,
            'entry_window_summary': {'statuses': dict(Counter(row['status'] for row in windows)),
                                     'publication_statuses': dict(Counter(case['publication_entry']['status']
                                         for case in cases if case['publication_entry'])),
                                     'paired': paired},
            'primary_horizons': PRIMARY_HORIZONS, 'cases': cases,
            'observed_reviews': observed, 'market_breakout_baseline': market_breakouts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bank', choices=('zheshang', 'minsheng'), default='zheshang')
    parser.add_argument('--model', choices=('codex', 'claude'), default='codex')
    parser.add_argument('--limit', type=int, choices=range(1, 501), metavar='1..500', default=12)
    parser.add_argument('--grams', metavar='GRAMS', default=GRAMS, help='Assumed buy size, default: %(default)s g')
    parser.add_argument('--as-of', metavar='ISO8601', help='Historical report cutoff, including timezone')
    options = parser.parse_args()
    grams = number(options.grams)
    if not grams:
        parser.error('--grams must be a positive finite number')
    now = stamp(options.as_of) if options.as_of is not None else datetime.now(timezone.utc)
    if now is None:
        parser.error('--as-of must be an ISO 8601 timestamp with a timezone')
    conn = readonly(Settings().db_path)
    try:
        print(json.dumps(report(conn, options.bank, options.model, options.limit, now, grams=grams),
                         ensure_ascii=False, indent=2))
    finally:
        conn.close()


if __name__ == '__main__':
    main()
