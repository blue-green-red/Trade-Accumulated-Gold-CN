"""Independent expiry reviews for working bank orders and consecutive advice plans."""
import hashlib
import json
from datetime import timedelta, timezone

from .ai_events import enqueue, read, write
from .controls import control
from .jd_live_conditions import stamp
from .jd_live_feedback import plan_signature, price
from .jd_live_semantics import plan_terms,same_plan


ORDER_EXPIRY_PREFIX = 'live-order-expiry:'
ORDER_REVIEW_LEAD = timedelta(minutes=30)


def _pending(account):
    pending = account.get('pending_orders') or {}
    records = pending.get('records') or []
    if (not account.get('connected') or (account.get('quote') or {}).get('status') != 'fresh'
            or pending.get('status') != 'fresh' or pending.get('complete') is not True
            or pending.get('total_count', len(records)) != len(records)):
        return None
    return records


def expiring_orders(account, now):
    """Use the bank's deadline, including minute precision, independently of advice revisions."""
    for order in _pending(account) or []:
        deadline = stamp(order.get('expires_at'))
        if (order.get('order_key') and order.get('status') in ('pending', 'partially_filled')
                and deadline and now < deadline <= now + ORDER_REVIEW_LEAD):
            yield order, deadline


def _prior_buy(account, model, now):
    """Follow the observed order across its removal, never across a trade or a new buy."""
    grams = account.get('total_grams')
    trade = (account.get('recent_trade') or {}).get('trade_id')
    history = [a for a in account.get('advice', []) + account.get('advice_history', [])
               if a['analyst'] == model and (created := stamp(a.get('created_at'))) and created <= now]
    for advice in history[:3]:
        state = advice.get('input_state') or {}
        if (advice.get('action') not in ('hold', 'wait') or grams is None
                or (advice.get('input_data_status') or {}).get('account') == 'stale'
                or state.get('total_grams') != grams
                or (state.get('recent_trade') or {}).get('trade_id') != trade
                or any(o['kind'] == 'limit_buy' for o in advice.get('suggested_orders', []))):
            return None
        buys = [item for item in advice.get('order_management', [])
                if (item.get('input_order') or {}).get('kind') == 'limit_buy']
        if buys:
            if len(buys) != 1:
                return None
            order = buys[0]['input_order']
            deadline = stamp(order.get('expires_at'))
            if buys[0]['action'] != 'keep' and (not deadline or stamp(advice['created_at']) < deadline):
                return None
            return order


def buy_recovery(conn, account, model, now):
    """A sampled touch after expiry followed by a recovery is evidence for review only."""
    from .jd_live_buy_watch import MAX_GAP, quote_tape, sample

    records = _pending(account)
    if records is None:
        return None
    order = _prior_buy(account, model, now)
    if (not order or order.get('status') != 'pending' or order.get('filled_grams')
            or not order.get('order_key') or order.get('action') != 'buy'):
        return None
    limit = price(order.get('price_cny'))
    deadline = stamp(order.get('expires_at'))
    point = sample(account, now)
    if not limit or not deadline or not point or point[2] <= limit:
        return None
    # A minute-only display does not establish expiry until the minute has ended.
    after = deadline
    if order.get('expires_at_precision') == 'minute':
        after = deadline.replace(second=59, microsecond=999999)
    if point[0] <= after:
        return None
    listed = False
    for current in records:
        if current.get('action') != 'buy':
            continue
        if (current.get('order_key') != order['order_key'] or current.get('status') != 'pending'
                or current.get('filled_grams') or stamp(current.get('expires_at')) != deadline
                or current.get('price_cny') != limit):
            return None
        listed = True
    quotes = quote_tape(conn, account['bank'], after, point, timely_only=True)
    # Require two distinct quotes above the old limit, with no gap since the last touch.
    later = point[0]
    for index, (at, buy, sell) in enumerate(reversed(quotes)):
        if later - at > MAX_GAP or not price(buy) or not price(sell):
            return None
        if buy <= limit:
            if index < 2:
                return None
            return {'order_key': order['order_key'], 'expires_at': order['expires_at'],
                    'limit_cny': limit, 'last_touch_at': at.isoformat(), 'touch_buy_cny': buy,
                    'rebound_pct': round((point[2] / buy - 1) * 100, 3),
                    'above_limit_samples': index, 'still_listed': listed}
        later = at
    return None


def request_order_reviews(conn, account, model, now):
    from .jd_live_readonly import PRODUCTS

    bank = account['bank']
    for order, deadline in expiring_orders(account, now):
        key = order['order_key']
        event_id = f'{ORDER_EXPIRY_PREFIX}{model}:{bank}:{key}:{deadline.astimezone(timezone.utc).isoformat()}'
        enqueue(conn, model, f'真实账户条件单到期前复评：{PRODUCTS[bank][1]}', 0, event_id=event_id,
                payload={'bank': bank, 'order_key': key, 'expires_at': order['expires_at'],
                         'review': '比较原价续挂、调整价量和到期不续，说明取舍及保护中断风险。续挂按换单处理，keep仅保留至原截止。'})
    if recovery := buy_recovery(conn, account, model, now):
        key = recovery['order_key']
        deadline = stamp(recovery['expires_at']).astimezone(timezone.utc).isoformat()
        enqueue(conn, model, f'真实账户买单到期后触价回升：{PRODUCTS[bank][1]}', 0,
                event_id=f'{ORDER_EXPIRY_PREFIX}recovery:{model}:{bank}:{key}:{deadline}',
                payload={'bank': bank, 'order_key': key, 'expires_at': recovery['expires_at'],
                         'recovery_model': model, 'review': '触价不代表成交。先核实旧单和持仓，再比较现价、回踩和继续等待。'})


def order_review_current(conn, data, now):
    """Discard obsolete requests after account refresh or a wait in the analysis queue."""
    from .jd_live_readonly import accounts

    model = data.get('recovery_model')
    account = next(iter(accounts(conn, now, include_advice=bool(model), selected_bank=data['bank'])), {})
    if model:
        recovery = buy_recovery(conn, account, model, now)
        return bool(recovery and recovery['order_key'] == data['order_key']
                    and recovery['expires_at'] == data['expires_at'])
    return any(order['order_key'] == data['order_key'] and deadline == stamp(data['expires_at'])
               for order, deadline in expiring_orders(account, now))


def identity(value,revision):
    conditions=sorted(json.dumps({k:c.get(k) for k in
        ('condition','price_cny','quote_side','order_key')},sort_keys=True)
        for c in value.get('review_conditions',[]))
    return hashlib.sha256(json.dumps([revision,plan_signature(value),conditions],sort_keys=True).encode()).hexdigest()


def request_expiry_review(store,account,advice,now):
    """Observe every plan transition; enqueue atomically only on its first actionable expiry."""
    from .jd_live_readonly import PRODUCTS,review_context_current
    model=advice['analyst'];bank=account['bank'];conn=store.conn
    if advice.get('snapshot_revision')!=account['revision'] or advice.get('schema_version',1)<2:return
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if not review_context_current(conn,account,advice):return
        switch=control(conn,model)
        from .jd_live_buy_watch import observation_only
        observation=advice.get('buy_watch')
        if observation and observation_only(advice):
            if now<stamp(observation['expires_at']):return
            origin=observation.get('expiry_review_plan_id',observation['id'])
            event_id=f'live-watch-expired:{model}:{bank}:{origin}'
            events=read(conn,model)
            if event_id not in events['covered'] and not any(e['id']==event_id for e in events['pending']):
                events['pending'].append({'id':event_id,'reason':f'真实账户观察到期复评：{PRODUCTS[bank][1]}',
                    'min_gap_minutes':0,'observed_at':now.isoformat(),
                    'data':{'bank':bank,'snapshot_revision':account['revision'],'advice_id':advice['id'],
                            'plan_id':observation['id']}})
                write(conn,model,events)
            return
        key=f'live-expiry-review:{model}:{bank}:{switch["generation"]}'
        row=conn.execute('SELECT value FROM state WHERE key=?',(key,)).fetchone()
        watch=json.loads(row[0]) if row else {}
        if watch.get('last_advice_id',0)>advice['id']:return
        # Catch intermediate transitions even if another round completed between collector polls.
        rows=conn.execute('SELECT id,snapshot_revision,advice_json FROM jd_live_advice WHERE bank=? AND analyst=? AND id>? AND id<=? ORDER BY id',
                          (bank,model,watch.get('last_advice_id',0),advice['id'])).fetchall()
        for item in rows:
            value=json.loads(item[2]);signature=identity(value,item[1]);terms=plan_terms(value)
            if watch.get('origin_terms') is None and watch.get('origin_advice_id'):
                old=conn.execute('SELECT advice_json,snapshot_revision FROM jd_live_advice WHERE id=?',(watch['origin_advice_id'],)).fetchone()
                if old:
                    old_value=json.loads(old[0])
                    watch.update(origin_terms=plan_terms(old_value),revision=old[1],conditions=sorted(json.dumps({k:c.get(k) for k in ('condition','price_cny','quote_side','order_key')},sort_keys=True) for c in old_value.get('review_conditions',[])))
            conditions=sorted(json.dumps({k:c.get(k) for k in ('condition','price_cny','quote_side','order_key')},sort_keys=True) for c in value.get('review_conditions',[]))
            if watch.get('revision')!=item[1] or not same_plan(watch.get('origin_terms'),terms) or watch.get('conditions',conditions)!=conditions:
                watch={'signature':signature,'origin_advice_id':item[0],'reviewed':False,'origin_terms':terms,'revision':item[1],'conditions':conditions}
            watch['last_advice_id']=item[0]
        actionable=advice['action'] in ('buy','sell') or advice.get('review_conditions') or any(
            o['action'] in ('cancel','replace') for o in advice.get('order_management',[]))
        progress=(advice.get('execution_progress') or {}).get('status')
        needs_review=advice.get('review_conditions') or advice.get('order_management') or progress not in (
            'pending','partially_filled','filled','cancelled','expired')
        if advice['status']=='expired' and actionable and needs_review and not watch.get('reviewed'):
            event_id=f'live-expired:v2:{model}:{bank}:{switch["generation"]}:{watch["origin_advice_id"]}'
            events=read(conn,model)
            if event_id not in events['covered'] and not any(e['id']==event_id for e in events['pending']):
                events['pending'].append({'id':event_id,'reason':f'真实建议到期复评：{PRODUCTS[bank][1]}',
                    'min_gap_minutes':0,'observed_at':now.isoformat(),
                    'data':{'bank':bank,'snapshot_revision':account['revision'],'advice_id':advice['id']}})
                write(conn,model,events)
            watch['reviewed']=True
        conn.execute('INSERT INTO state(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
                     (key,json.dumps(watch),now.isoformat()))
