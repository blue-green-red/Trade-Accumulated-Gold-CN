"""Append-only, credential-free evidence for desktop operations and observed orders."""
import hashlib
import json

SCHEMA = '''CREATE TABLE IF NOT EXISTS jd_execution_journal (
 id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, bank TEXT NOT NULL,
 kind TEXT NOT NULL, observed_at TEXT NOT NULL, request_id TEXT, advice_id INTEGER, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_jd_journal_bank_at ON jd_execution_journal(bank,observed_at);
CREATE INDEX IF NOT EXISTS idx_jd_journal_kind_at ON jd_execution_journal(bank,kind,julianday(observed_at));'''
ORDER_FIELDS = ('order_key','action','kind','status','grams','filled_grams','price_cny','loss_price_cny',
                'price_condition','expires_at','expires_at_precision','created_at','execution_price_cny','fee_cny')
PLAN_FIELDS = ('order_key','kind','price','loss_price','grams','deadline','expires_at')
REQUEST_FIELDS = ('id','advice_id','order_index','action','status','requested_at','started_at','finished_at',
                  'message','returned_home','order_submitted','mutation_claimed','claimed_at','verified_at','verification_result','cancellation_receipt_confirmed')


def ensure(conn):
    # Execute statements individually so an in-flight operation keeps its transaction.
    for statement in SCHEMA.split(';'):
        if statement.strip(): conn.execute(statement)


def append(conn, bank, kind, payload, at, *, request_id=None, advice_id=None):
    ensure(conn)
    encoded = json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    key = hashlib.sha256(json.dumps([bank,kind,request_id,advice_id,encoded],ensure_ascii=False).encode()).hexdigest()
    conn.execute('INSERT OR IGNORE INTO jd_execution_journal(event_key,bank,kind,observed_at,request_id,advice_id,payload) VALUES(?,?,?,?,?,?,?)',
                 (key,bank,kind,at,request_id,advice_id,encoded))


def request_event(conn, value, at, bank=None, kind='operation'):
    bank = bank or value.get('bank')
    if not bank or not value.get('id'): return
    data = {k:value[k] for k in REQUEST_FIELDS if k in value}
    data['plan'] = {k:value['plan'][k] for k in PLAN_FIELDS if k in (value.get('plan') or {})}
    append(conn,bank,kind,data,at,request_id=value['id'],advice_id=value.get('advice_id'))


def snapshot(conn, bank, data, at):
    """Absence is an observation, never proof of a fill, expiry, or cancellation."""
    part = data.get('pending_orders') or {}
    seen = (data.get('component_times') or {}).get('pending_orders')
    if part.get('complete') and seen and data.get('coverage',{}).get('pending_orders') == 'available':
        records = [{k:o[k] for k in ORDER_FIELDS if k in o} for o in part.get('records',[])]
        ensure(conn)
        latest = conn.execute("SELECT MAX(julianday(observed_at)) FROM jd_execution_journal WHERE bank=? AND kind='pending_snapshot'",(bank,)).fetchone()[0]
        append(conn,bank,'pending_snapshot',{'at':seen,'records':records,'complete':True},seen)
        current = conn.execute('SELECT julianday(?)',(seen,)).fetchone()[0]
        if current is not None and (latest is None or current > latest):
            _pending_history(conn,bank,records,seen)
    trade = data.get('recent_trade')
    if trade:
        fields = (*ORDER_FIELDS,'trade_id','executed_at','time_precision','display_time','year_inferred','display_amount_cny','source')
        observed = {k:trade[k] for k in fields if k in trade}
        append(conn,bank,'trade_observed',observed,at)


def _pending_history(conn, bank, records, seen):
    from .jd_live_orders import record
    fresh = [o for o in records if not conn.execute(
        'SELECT 1 FROM jd_live_orders WHERE bank=? AND order_key=? AND julianday(seen_at)>julianday(?)',
        (bank,o['order_key'],seen)).fetchone()]
    record(conn,bank,fresh,seen)
    keys = {o['order_key'] for o in records}
    for key, raw in conn.execute("SELECT order_key,data_json FROM jd_live_orders WHERE bank=? AND julianday(seen_at)<=julianday(?)",(bank,seen)).fetchall():
        old = json.loads(raw)
        if key not in keys and old.get('status') in ('pending','partially_filled'):
            old.update(status='unknown',last_observation='absent_from_waiting_list')
            conn.execute('UPDATE jd_live_orders SET data_json=?,seen_at=? WHERE bank=? AND order_key=?',
                         (json.dumps(old,ensure_ascii=False),seen,bank,key))


def verified_cancellation(conn, bank, mutation, receipt):
    """Only the matching explicit bank receipt can label an observed order cancelled."""
    if (mutation.get('action') != 'cancel_limit_order' or mutation.get('verification_result') != 'removed_from_waiting_list'
            or receipt.get('id') != mutation.get('id') or not receipt.get('cancellation_receipt_confirmed')):
        return
    key, at = mutation.get('plan',{}).get('order_key'), mutation.get('verified_at')
    row = conn.execute('SELECT data_json FROM jd_live_orders WHERE bank=? AND order_key=? AND julianday(seen_at)<=julianday(?)',(bank,key,at)).fetchone()
    if row:
        value = json.loads(row[0])
        value.update(status='cancelled',last_observation='explicit_cancellation_receipt',cancellation_request_id=mutation['id'])
        conn.execute('UPDATE jd_live_orders SET data_json=?,seen_at=? WHERE bank=? AND order_key=?',
                     (json.dumps(value,ensure_ascii=False),at,bank,key))
