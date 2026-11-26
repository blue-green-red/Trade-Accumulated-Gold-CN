"""Verify real-bank entry triggers against quotes received while the model ran."""
from collections import defaultdict
from datetime import datetime
import json

from .jd_live_buy_watch import (MAX_GAP, breakout_key, breakout_retest_price_status, entry_review_reason,
                                quote_tape, sample, watch_progress)
from .jd_live_conditions import stamp, zoned_pullback


ENTRY_EVENT_PREFIX = 'live-buy-confirmed:'


def stored_price_condition(conn, model, data):
    from .jd_live_conditions import condition_key

    row = conn.execute('SELECT advice_json,snapshot_revision,created_at,expires_at FROM jd_live_advice WHERE id=? AND analyst=? AND bank=?',
                       (data.get('advice_id'), model, data.get('bank'))).fetchone()
    if not row:
        return None, None, {}
    advice = json.loads(row[0])
    advice.update(created_at=row[2], expires_at=row[3], analyst=model, snapshot_revision=row[1])
    condition = next((c for c in advice.get('review_conditions', [])
                      if condition_key(c) == data.get('condition_key')), None)
    return condition, row[1], advice


def plain_buy_observation(condition):
    return (condition.get('quote_side') == 'buy' and not condition.get('order_key')
            and not condition.get('buy_review') and not condition.get('bank_breakout') and not condition.get('checks'))


def plain_buy_levels(conditions, direction):
    from .jd_live_conditions import condition_key

    return {condition_key(c):c['price_cny'] for c in conditions
            if c.get('condition')==direction and plain_buy_observation(c)}


def reviewed_price_observation(conn, model, account, condition, now, *, independent=False):
    from .controls import control
    from .jd_live_conditions import condition_key
    from .price_guard import read

    direction=condition['condition']
    receipt = read(conn, f'live-price-reviewed:{model}:{account["bank"]}:{direction}')
    if (receipt.get('revision')!=account.get('revision')
            or receipt.get('generation')!=control(conn,model)['generation']):
        return False
    if independent:
        exact=receipt.get('levels',{}).get(condition_key(condition))
        receipt=exact or (receipt if receipt.get('threshold_cny')==condition['price_cny'] else {})
    return bool(receipt and active_routes(conn,account,[receipt],now))


def remember_reviewed_price_observations(conn, model, context, event_ids, generation):
    from .price_guard import read, save

    covered = set(event_ids)
    for event in context.get('trigger_events', []):
        if event['id'] not in covered or not event['id'].startswith('live-price:'):
            continue
        data = event.get('data') or {}
        if data.get('quote_side') != 'buy' or data.get('order_key') or not (at := stamp(data.get('quoted_at'))):
            continue
        condition, revision, origin = stored_price_condition(conn, model, data)
        if not condition or not plain_buy_observation(condition):
            continue
        direction = condition['condition']
        key = f'live-price-reviewed:{model}:{data["bank"]}:{direction}'
        previous = read(conn, key)
        if previous.get('generation')!=generation or previous.get('revision')!=revision:
            previous={}
        names=plain_buy_levels(origin['review_conditions'],direction)
        fields=('condition','confirmed_at','threshold_cny')
        levels={k:r for k,r in previous.get('levels',{}).items() if k in names}
        for k,price in names.items():
            if price==previous.get('threshold_cny'):
                levels.setdefault(k,{f:previous[f] for f in fields})
        receipt={'condition':direction,'confirmed_at':data['quoted_at'],'threshold_cny':condition['price_cny']}
        fingerprint=data['condition_key']
        if not (last:=stamp(levels.get(fingerprint,{}).get('confirmed_at'))) or at>last:
            levels[fingerprint]=receipt
        latest=previous if (last:=stamp(previous.get('confirmed_at'))) and at<=last else receipt
        save(conn,key,{'generation':generation,'revision':revision,**{f:latest[f] for f in fields},'levels':levels})


def reviewed_breakout(conn, model, account, threshold, now, mode=None, *, earlier=False):
    """Return the previously reviewed breakout while its quote sequence still holds."""
    from .controls import control
    from .price_guard import read
    key = f"live-breakout-reviewed:{model}:{account['bank']}"
    if earlier:
        key += ':earlier'
    generation = control(conn, model)['generation']
    for receipt_key in ((f'{key}:{mode}', key) if mode else (key,)):
        receipt = read(conn, receipt_key)
        if (receipt.get('threshold_cny') == threshold and receipt.get('revision') == account.get('revision')
                and receipt.get('generation') == generation and active_routes(conn, account, [receipt], now)):
            return receipt
    return None


def remember_reviewed_breakouts(conn, model, context, event_ids, generation):
    """Record the reviewed market move independently of the other routes in its plan."""
    from .price_guard import read, save
    inputs = (context.get('live_readonly_accounts') or {}).get('accounts', {})
    for event in entry_events(context, event_ids):
        data = event['data']
        bank = data['bank']
        revision = (inputs.get(bank) or {}).get('revision')
        if not revision:
            continue
        for route in data.get('routes', []):
            if not route.get('bank_breakout') or not (confirmed := stamp(route.get('confirmed_at'))):
                continue
            key = f'live-breakout-reviewed:{model}:{bank}'
            if route['bank_breakout'].get('earlier_high'):
                key += ':earlier'
            if mode := route.get('confirmation_mode'):
                key = f'{key}:{mode}'
            previous = read(conn, key)
            old = stamp(previous.get('confirmed_at'))
            if (old and old >= confirmed and previous.get('generation') == generation
                    and previous.get('revision') == revision):
                continue
            previous = {'threshold_cny': route['threshold_cny'], 'confirmed_at': route['confirmed_at'],
                        'revision': revision, 'generation': generation, 'event_id': event['id']}
            if route.get('position_boundary_cny') is not None:
                previous['position_boundary_cny'] = route['position_boundary_cny']
            save(conn, key, previous)


def active_routes(conn, account, routes, now):
    point = sample(account, now)
    anchored = []
    for route in routes:
        if route.get('snapshot_revision') and route['snapshot_revision']!=account.get('revision'):
            continue
        anchor = stamp(route.get('confirmed_at'))
        expiry = route.get('signal_expires_at')
        deadline = stamp(expiry)
        if anchor and (expiry is None or (deadline is not None and now < deadline)):
            anchored.append((route, anchor))
    if not anchored or not point:
        return []
    quotes = quote_tape(conn, account['bank'], min(anchor for _, anchor in anchored), point)
    return [route for route, anchor in anchored if route_valid(route, anchor, quotes, point[0])]


def entry_events(context, event_ids):
    ids = set(event_ids)
    return (event for event in context.get('trigger_events', [])
            if event['id'] in ids and event['id'].startswith(ENTRY_EVENT_PREFIX))


def submitted_routes(context, event_ids):
    by_bank = defaultdict(list)
    for event in entry_events(context, event_ids):
        by_bank[event['data']['bank']].extend(event['data'].get('routes', []))
    return by_bank


def explicit_price_basis(conn, model, bank, source, events, basis, now):
    """Resolve a named ordinary price touch against its exact archived condition."""
    from .jd_live_conditions import price_met, renewed_pullback_deadline
    from .jd_live_readonly import accounts
    from .trade_costs import number

    quote=source.get('quote') or {}
    input_at=stamp(quote.get('quoted_at'))
    input_buy=number(quote.get('buy_price_cny'))
    if quote.get('status')!='fresh' or not input_at or not input_buy:
        return None
    previous=next((a for a in source.get('previous_advice',[]) if a.get('analyst')==model),{})
    previous_deadline=stamp(previous.get('expires_at'))
    candidates=[]
    for event in events:
        data=event.get('data') or {}
        if (not event['id'].startswith(f'live-price:{model}:') or data.get('bank')!=bank
                or data.get('condition_key')!=basis or data.get('quote_side')!='buy' or data.get('order_key')):
            continue
        triggered=stamp(data.get('quoted_at'))
        price=number(data.get('price_cny'))
        if not triggered or triggered>input_at or not price:
            continue
        condition,revision,origin=stored_price_condition(conn,model,data)
        if (not condition or revision!=source.get('revision') or not plain_buy_observation(condition)
                or condition['price_cny']!=number(data.get('threshold_cny')) or not price_met(condition,price)
                or not price_met(condition,input_buy)):
            continue
        expiry=origin.get('expires_at')
        deadline=stamp(expiry)
        if expiry is not None and deadline is None:
            continue
        if data.get('renewed_pullback'):
            account=next(iter(accounts(conn,now,include_advice=False,selected_bank=bank)),{})
            deadline=renewed_pullback_deadline(conn,account,origin,condition,now) if account else None
            if deadline is None:
                continue
        elif previous_deadline:
            deadline=min(deadline,previous_deadline) if deadline else previous_deadline
        if (published:=stamp(origin.get('created_at'))) and published<=triggered and (not deadline or triggered<deadline):
            route={'condition_key':basis,'condition':condition['condition'],'threshold_cny':condition['price_cny'],
                   'confirmed_at':data['quoted_at'],'signal_expires_at':deadline.isoformat() if deadline else None,
                   'snapshot_revision':revision,'price_touch':True}
            boundary=number((origin.get('position_path') or {}).get('boundary_price_cny'))
            if boundary:
                route['position_boundary_cny']=boundary
            candidates.append((triggered,route))
    return max(candidates,key=lambda item:item[0])[1] if candidates else None


def validate_entry_routes(conn, context, event_ids, now):
    """Recheck each submitted route, warning the bank when none still hold."""
    by_bank = submitted_routes(context, event_ids)
    if not by_bank:
        return {}, {}

    from .jd_live_readonly import accounts
    current = {a['bank']: a for a in accounts(conn, now, include_advice=False)}
    source = (context.get('live_readonly_accounts') or {}).get('accounts', {})
    warnings, valid = {}, {}
    for bank, routes in by_bank.items():
        account = current.get(bank) or {}
        point = sample(account, now)
        if not routes or not point or account.get('revision') != (source.get(bank) or {}).get('revision'):
            warnings[bank] = '分析完成时无法核对本行最新报价或账户状态，原买入触发需重新确认'
            continue
        anchors = [stamp(route.get('confirmed_at')) for route in routes]
        if not any(anchors):
            warnings[bank] = '原买入触发缺少确认时间，需用新报价重新评估'
            continue
        remaining = active_routes(conn, account, routes, now)
        if remaining:
            valid[bank] = {confirmation_key(route) for route in remaining}
        else:
            warnings[bank] = '分析期间买入触发已到期、失守、超价、触及退出边界或报价中断，须按新行情复评'
    return warnings, valid


def review_failures(conn, context, event_ids, now):
    return validate_entry_routes(conn, context, event_ids, now)[0]


def route_valid(route, anchor: datetime, quotes, latest_at):
    if latest_at < anchor:
        return False
    low, high = (None, route['threshold_cny']) if route.get('condition') == 'at_or_below' else (route['threshold_cny'], None)
    boundary = route.get('position_boundary_cny')
    if setup := route.get('buy_review'):
        low, high = setup['recovery_price_cny'], setup['max_buy_price_cny']
        if zoned_pullback(route):
            high = None
    previous = anchor
    for at, buy, sell in quotes:
        if at < anchor:
            continue
        if (at - previous > MAX_GAP or (low is not None and buy < low) or (high is not None and buy > high)
                or (boundary is not None and sell <= boundary)):
            return False
        previous = at
    return True


def confirmation_key(route):
    key = route.get('condition_key')
    return (breakout_key(key, route.get('confirmation_mode')) if key else key), route.get('confirmed_at')


def with_active_routes(event, routes):
    if routes == event['data']['routes']:
        return event
    latest = max(routes, key=lambda route: stamp(route['confirmed_at']))
    bank = event['data']['bank']
    return {**event, 'data': {**event['data'], 'routes': routes,
                             'price_cny': latest.get('price_cny'), 'quoted_at': latest['confirmed_at']},
            'reason': entry_review_reason(bank, routes)}


def matching_entry_event(event, current):
    """Keep only submitted confirmations that still exist in the live queue."""
    if not current:
        return None
    active = {confirmation_key(route): route for route in current['data']['routes']}
    routes = [active[key] for route in event['data']['routes'] if (key := confirmation_key(route)) in active]
    if not routes:
        return None
    return with_active_routes(event, routes)


def remember_reviewed_confirmations(conn, model, submitted):
    """Mark the exact completed observation for each current watch condition."""
    from .price_guard import read, save

    for event in submitted:
        data = event['data']
        key = f'live-buy-watch:{model}:{data["bank"]}'
        current = watch_progress(read(conn, key))
        identity = data.get('plan_id', data.get('advice_id'))
        if not identity or current.get('plan_id', current.get('advice_id')) != identity:
            continue
        changed = False
        for route in data.get('routes', []):
            condition, confirmed_at = confirmation_key(route)
            step = current.get('routes', {}).get(condition, {})
            if (confirmed_at and step.get('confirmed_at') == confirmed_at
                    and step.get('reviewed_confirmation_at') != confirmed_at):
                step['reviewed_confirmation_at'] = confirmed_at
                current.setdefault('reviewed_routes', {})[condition] = event['id']
                changed = True
        if changed:
            save(conn, key, current)


def remove_submitted_confirmations(conn, model, submitted):
    """Remove only exact confirmations from submitted events, under the publication write lock."""
    from .ai_events import read, write

    covered = {event['id']: {confirmation_key(r) for r in event['data'].get('routes', [])} for event in submitted}
    if not covered:
        return set()
    events = read(conn, model)
    retained, remaining_ids = [], set()
    for event in events['pending']:
        event_id = event['id']
        if event_id not in covered:
            retained.append(event)
            continue
        remaining = [route for route in event['data'].get('routes', [])
                     if confirmation_key(route) not in covered[event_id]]
        if remaining:
            retained.append(with_active_routes(event, remaining))
            remaining_ids.add(event_id)
    if retained != events['pending']:
        events['pending'] = retained
        write(conn, model, events)
    return remaining_ids


def retire_failed_events(conn, model, context, event_ids, failures):
    """Discard submitted stale observations while keeping a newer attempt."""
    failed = [event for event in entry_events(context, event_ids) if event['data']['bank'] in failures]
    remove_submitted_confirmations(conn, model, failed)
    failed_ids = {event['id'] for event in failed}
    return [event_id for event_id in event_ids if event_id not in failed_ids]


def block_entries(value, warning, *, include_reviews=True):
    """Keep protective actions and the archived model output, and flag stale buys."""
    if value['action'] == 'buy':
        value['checks'].append(warning)
    groups = (
        ('suggested_orders', '条件单建议：', lambda item: item['kind'] == 'limit_buy'),
        ('limit_buy_reviews', '限价评估：', lambda item: item['decision'] in ('recommend', 'needs_review')),
        ('review_conditions', '复评条件：', lambda item: include_reviews and bool(item.get('buy_review'))),
        ('order_management', '挂单建议：', lambda item: item['action'] == 'replace' and
         (item.get('effective_replacement') or {}).get('action') == 'buy'),
    )
    for field, prefix, affects_entry in groups:
        for item in value.get(field, []):
            if affects_entry(item):
                item.setdefault('checks', []).append(warning)
                value['checks'].append(prefix + warning)


def publication_entry_basis(conn, bank, value, routes, now):
    """Bind a recommendation to its named input route, or require all ambiguous routes to hold."""
    from .jd_live_readonly import accounts

    basis = value.get('entry_trigger_key')
    selected = [route for route in routes if route['condition_key'] == basis] if basis else routes
    if not selected:
        return [], '本轮加仓引用的复评分支与输入不符，须重新确认'
    account = next(iter(accounts(conn, now, include_advice=False, selected_bank=bank)), {})
    if value.get('action')=='buy' and not value.get('entry_band') and above_old_pullback_cap(
            selected, (account.get('quote') or {}).get('buy_price_cny'), value.get('price_cny')):
        return selected, '回调已收复但买价超过原上限，需按最新双边重新核算并给出买入区间'
    if len(routes) == 1 and not selected[0].get('price_touch'):
        return selected, None
    if len(active_routes(conn, account, selected, now)) == len(selected):
        return selected, None
    if basis:
        return selected, '本轮加仓引用的复评分支已失效，须重新确认'
    return selected, '部分买入触发已失效，尚未明确剩余路径是否支持本轮加仓'


def above_old_pullback_cap(routes, *prices):
    from .trade_costs import number

    latest = max((p for value in prices if (p := number(value)) is not None), default=0)
    return any(zoned_pullback(route) and (route.get('above_original_buy_cap')
               or latest > route['buy_review']['max_buy_price_cny']) for route in routes)


def buy_payoff_warning(advice, account, *, entry_cap=None):
    """Verify the proposed buy with the bank's current executable quote and account state."""
    from .participation_review import bank_cash, pending_buy_exposure
    from .trade_costs import immediate_buy_unit_payoff, number

    case = advice.get('immediate_buy_case')
    if not case:
        return '即时买入缺少较弱目标或退出价，请重新评估'
    quote = account.get('quote') or {}
    if quote.get('status') != 'fresh':
        return '即时买入缺少有效本行报价，请重新评估'
    entry = entry_cap if entry_cap is not None else number(quote.get('buy_price_cny'))
    sell = number(quote.get('sell_price_cny'))
    stop = number(case.get('risk_exit_cny'))
    holding = number(account.get('total_grams'))
    payoff = immediate_buy_unit_payoff(entry, case, account.get('sell_fee_rate'), current_sell=sell, holding=holding)
    if payoff is None or 'hold_only_at_exit_delta_cny' not in payoff:
        return '即时买入缺少可核对的买卖价、卖费、持仓或退出测算'
    if payoff['decision_target_net_cny_per_gram'] <= 1e-8:
        target = '基准目标' if case.get('base_target_cny') is not None else '较弱目标'
        return f'{target}扣除本行卖费后已无收益空间，暂停即时买入'
    if stop >= min(entry, sell):
        return '本行报价已处在或跌破新增仓退出边界，暂停即时买入'

    grams = number(advice.get('grams'))
    cash = bank_cash(account)
    pending = pending_buy_exposure(account)
    budget = number((account.get('account_risk') or {}).get('risk_budget_cny'))
    if not grams or cash is None or pending is None or budget is None:
        return '即时买入的克重、扣挂单后现金或账户风险预算待确认'
    proposed = [order for order in advice.get('suggested_orders', [])
                if order.get('kind') == 'limit_buy' and not order.get('checks')]
    planned_cash = sum(order['grams'] * order['price_cny'] for order in proposed)
    if grams * entry + planned_cash > cash + 1e-8:
        return '按最新本行买价计算，追加与其他买单超过本户可用资金'
    net_exit = entry + payoff['risk_exit_net_cny_per_gram']
    held_loss = max(0., -payoff['hold_only_at_exit_delta_cny'])
    pending_loss = max(0., pending['cost_cny'] - pending['grams'] * net_exit)
    planned_loss = sum(order['grams'] * max(0., order['price_cny'] - net_exit) for order in proposed)
    if held_loss + pending_loss + planned_loss - grams * payoff['risk_exit_net_cny_per_gram'] > budget + 1e-8:
        return '现仓、待买单及新增仓的预计退出损失合计超过本户风险预算'
    return None


def current_entry_state(conn, account, advice, now):
    if advice['lifecycle_status'] != 'current':
        return
    routes = advice.get('entry_trigger_routes')
    checks = advice.setdefault('checks', [])
    if routes and len(active_routes(conn, account, routes, now)) != len(routes):
        warning = '本轮买入依据已到期、失守、超价、触及退出边界或报价中断，请用新行情复评'
        size = len(checks)
        block_entries(advice, warning, include_reviews=False)
        if len(checks) > size:
            advice['status'] = 'review_required'
        if advice.get('action') == 'buy':
            advice['action_status'] = 'review_required'
            advice['entry_pause_reason'] = warning
            advice['entry_guard_status'] = 'route_invalidated'
        return
    if advice.get('action') != 'buy' or advice['action_status'] != 'current':
        return
    from .trading_hours import trading_session
    from .trade_costs import number
    quote = account.get('quote') or {}
    quote_at = stamp(quote.get('quoted_at'))
    price = number(quote.get('buy_price_cny'))
    input_at = stamp(advice.get('input_quote_at'))
    input_price = number(advice.get('input_buy_quote_cny'))
    limit = advice.get('price_cny')
    from .jd_live_entry_band import entry_band_status
    band_state = entry_band_status(advice, price, quote.get('sell_price_cny'), account.get('sell_fee_rate'))
    if band_state in ('in_band', 'above_band') and input_at and quote_at and quote_at >= input_at:
        from .jd_live_buy_watch import quote_tape
        point = (quote_at, now, price, number(quote.get('sell_price_cny')))
        for _, buy, sell in quote_tape(conn, account['bank'], input_at, point, timely_only=True):
            prior = entry_band_status(advice, buy, sell, account.get('sell_fee_rate'))
            if prior in ('below_band', 'exit_boundary'):
                band_state = 'band_invalidated'
                break
    gate = band_state
    if (quote.get('status') != 'fresh' or not price or not quote_at or
            (input_at and quote_at < input_at) or not trading_session(now)['is_open']):
        warning = '暂无有效本行买价，买入建议待核对'
        gate = 'quote_unavailable'
    elif not advice.get('entry_band') and above_old_pullback_cap(routes or (), price):
        warning = '回调已收复但买价超过原上限，须重新估价后再判断买入'
        gate = 'above_original_buy_cap'
    elif band_state == 'above_band':
        warning = f'当前本行买价{price:g}元/克超过授权上限{limit:g}元/克，等待回到区间'
        advice['retest_reprice_needed'] = True
    elif band_state not in ('no_band', 'in_band'):
        warning = {'below_band': '当前本行买价低于授权区间下限，需重新核对入场假设',
                   'band_invalidated': '分析后报价曾跌破授权区间下限或退出价，需重新核对入场假设',
                   'exit_boundary': '本行报价已处在或跌破新增仓退出边界，暂停即时买入',
                   'fee_floor_not_met': '最新买价扣费后低于模型要求的最低收益空间',
                   'quote_unavailable': '缺少有效双边报价或费率，买入区间待核对'}[band_state]
    elif limit is not None and advice.get('price_condition') == 'at_or_below' and price > limit:
        warning = f'当前本行买价{price:g}元/克超过建议上限{limit:g}元/克，暂停按该建议买入'
        gate = 'above_limit'
    elif limit is not None and advice.get('price_condition') == 'at_or_above' and price < limit:
        warning = f'当前本行买价{price:g}元/克低于建议触发价{limit:g}元/克，等待条件成立'
    elif (advice.get('price_condition') != 'at_or_below' and routes and all(
            breakout_retest_price_status(route, input_price) == 'within_retest_zone'
            and breakout_retest_price_status(route, price) == 'above_retest_zone' for route in routes)):
        warning = '当前本行买价已涨出本轮分析的回踩区，请按新报价复评'
        advice['retest_reprice_needed'] = True
    else:
        warning = buy_payoff_warning(advice, account) if advice.get('requires_buy_payoff') else None
        if not warning:
            return
        gate = 'payoff_or_account_risk'
    checks.append(warning)
    advice['entry_pause_reason'] = warning
    advice['entry_guard_status'] = gate if gate != 'no_band' else 'review_required'
    advice['action_status'] = advice['status'] = 'review_required'
