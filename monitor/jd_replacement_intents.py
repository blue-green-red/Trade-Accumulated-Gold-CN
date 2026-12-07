"""Carry a cancelled order's intended successor into fresh analysis; never execute it."""
import json
from copy import deepcopy

SCHEMA = '''CREATE TABLE IF NOT EXISTS jd_replacement_intents (
 id INTEGER PRIMARY KEY, bank TEXT NOT NULL, analyst TEXT NOT NULL, advice_id INTEGER NOT NULL,
 order_key TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL,
 payload TEXT NOT NULL, UNIQUE(bank,analyst,advice_id,order_key));'''


def ensure(conn):
    conn.execute(SCHEMA)


def validate(value, source, now):
    from .jd_live_proposals import validate_proposals
    from .jd_order_terms import same_order
    items = value.get('order_management') or []
    intended = [(item, order) for item in items if item['action'] == 'cancel'
                for order in item.get('next_orders') or []]
    if not intended:
        return []
    future = deepcopy(source)
    pending = future.get('pending_orders') or {}
    removed = {item['order_key'] for item in items if item['action'] == 'cancel' and not item.get('checks')}
    pending['records'] = [order for order in pending.get('records',[]) if order['order_key'] not in removed]
    pending['total_count'] = len(pending['records'])
    future['pending_orders'] = pending
    draft = {'action':'hold', 'order_management':[], 'suggested_orders':[deepcopy(order) for _,order in intended]}
    validate_proposals(draft, future, now)
    warnings = []
    for (item, _), checked in zip(intended, draft['suggested_orders']):
        problems = checked.get('checks', [])
        if len(item['next_orders']) == 1 and same_order(item.get('input_order') or {}, checked):
            problems = [*problems, '拟换方案与原单在显示精度内相同，无需撤换']
        for problem in problems:
            message = '换单意图：' + problem
            if message not in item['checks']:
                item['checks'].append(message)
                warnings.append('挂单建议：' + message)
    return warnings


def register(conn, bank, analyst, advice_id, value, at):
    ensure(conn)
    for item in value.get('order_management', []):
        if item['action'] != 'cancel' or item.get('checks') or not item.get('next_orders'):
            continue
        data = {'original':item.get('input_order'), 'orders':item['next_orders'], 'reason':item['reason'],
                'thesis':(value.get('reassessment') or {}).get('thesis'),
                'trade_horizon':value.get('trade_horizon')}
        conn.execute('INSERT OR IGNORE INTO jd_replacement_intents(bank,analyst,advice_id,order_key,created_at,status,payload) VALUES(?,?,?,?,?,?,?)',
                     (bank,analyst,advice_id,item['order_key'],at,'awaiting_cancel',json.dumps(data,ensure_ascii=False)))


def cancellation_observed(conn, bank, mutation):
    ensure(conn)
    if mutation.get('verification_result') != 'removed_from_waiting_list':
        return
    rows = conn.execute("SELECT id,payload FROM jd_replacement_intents WHERE bank=? AND advice_id=? AND order_key=? AND status='awaiting_cancel'",
                        (bank,mutation.get('advice_id'),mutation.get('plan',{}).get('order_key'))).fetchall()
    for identity, raw in rows:
        data = {**json.loads(raw),'cancel_verified_at':mutation.get('verified_at')}
        conn.execute("UPDATE jd_replacement_intents SET status='needs_fresh_analysis',payload=? WHERE id=?",
                     (json.dumps(data,ensure_ascii=False),identity))


def pending(conn, bank, analyst='codex'):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='jd_replacement_intents'").fetchone():
        return []
    return [{'intent_id':r[0], 'from_advice_id':r[1], 'created_at':r[2], **json.loads(r[3])}
            for r in conn.execute("SELECT id,advice_id,created_at,payload FROM jd_replacement_intents WHERE bank=? AND analyst=? AND status='needs_fresh_analysis' ORDER BY id DESC LIMIT 2",(bank,analyst))]


def review(conn, bank, analyst, advice_id, value, source, at):
    """Keep changes explainable without forcing old prices or rejecting new opportunities."""
    orders = source.get('pending_orders') or {}
    if (source.get('status') != 'fresh' or (source.get('quote') or {}).get('status') != 'fresh'
            or orders.get('status') != 'fresh' or not orders.get('complete')):
        return
    from .jd_live_proposals import proposal_signature
    presented = {item['intent_id'] for item in source.get('replacement_intents',[])}
    for intent in pending(conn,bank,analyst):
        if intent['intent_id'] not in presented: continue
        before = proposal_signature({'suggested_orders':intent['orders']})
        after = proposal_signature(value)
        state = 'revalidated' if before == after else 'revised' if after else 'deferred'
        payload = {**intent,'review_advice_id':advice_id,'reviewed_at':at,'resolution':state,
                   'new_orders':value.get('suggested_orders',[]),
                   'change_basis':(value.get('reassessment') or {}).get('change_summary') or value.get('reason')}
        conn.execute('UPDATE jd_replacement_intents SET status=?,payload=? WHERE id=?',
                     (state,json.dumps(payload,ensure_ascii=False),intent['intent_id']))
        value.setdefault('replacement_review',[]).append({k:payload[k] for k in ('intent_id','from_advice_id','resolution','change_basis')})
