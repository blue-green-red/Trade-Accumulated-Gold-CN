"""Continue one published order batch only across its own verified pending additions."""
from copy import deepcopy
import json

from .controls import active, control
from .jd_desktop_cancel import ORDER_IDENTITY
from .jd_live_conditions import advice_window_open, stamp
from .jd_live_readonly import accounts, enabled_banks
from .jd_order_types import ORDER_KINDS

PREFIX = 'jd_desktop_order_batch:'
FINANCIAL_FIELDS = ('source', 'product_sku', 'total_grams', 'cash_cny', 'cash_source',
                    'cash_declared_at', 'average_cost_cny', 'recent_trade', 'sell_fee_rate', 'buy_gram_rule')


def read(conn, bank):
    row = conn.execute('SELECT value FROM state WHERE key=?', (PREFIX + bank,)).fetchone()
    return json.loads(row[0]) if row else {}


def identities(orders):
    return sorted(json.dumps({k:order.get(k) for k in ORDER_IDENTITY}, sort_keys=True) for order in orders)


def stop(store, bank, message, now):
    batch = read(store.conn, bank)
    if batch.get('status') == 'open':
        store.set_state(PREFIX + bank, {**batch, 'status': 'stopped', 'message': message,
                                       'updated_at': now.isoformat()})


def pending_match(plan, orders):
    deadline = stamp(plan['deadline'])
    matches = [order for order in orders if order.get('status') == 'pending'
               and order.get('kind') == plan['kind'] and order.get('price_cny') == float(plan['price'])
               and order.get('grams') == float(plan['grams']) and order.get('filled_grams') in (None, 0)
               and order.get('loss_price_cny') == (float(plan['loss_price']) if plan.get('loss_price') else None)
               and (expiry := stamp(order.get('expires_at'))) is not None
               and 0 <= (deadline - expiry).total_seconds() < 60]
    return matches[0] if len(matches) == 1 else None


def begin(conn, bank, advice_id, raw, request_id, now):
    from .jd_desktop import write_review

    indices = [i for i, order in enumerate(raw.get('suggested_orders', []))
               if order.get('kind') in ORDER_KINDS and not order.get('checks')]
    if len(indices) != 2 or any(item['action'] == 'cancel' for item in raw.get('order_management', [])):
        return None
    previous = read(conn, bank)
    if previous.get('advice_id') == advice_id:
        return previous['id'] if previous.get('status') == 'open' else None
    account = next(iter(accounts(conn, now, include_advice=False, selected_bank=bank)), {})
    pending = account.get('pending_orders') or {}
    if account.get('source') != 'desktop' or pending.get('status') != 'fresh' or not pending.get('complete'):
        return None
    batch = {'id': request_id, 'advice_id': advice_id, 'status': 'open', 'started_at': now.isoformat(),
             'generation': control(conn, 'codex')['generation'], 'indices': indices, 'completed': [],
             'revision': account['revision'], 'financial': {k:account.get(k) for k in FINANCIAL_FIELDS},
             'pending': [{k:order.get(k) for k in ORDER_IDENTITY} for order in pending.get('records', [])]}
    write_review(conn, batch, now, PREFIX + bank)
    return batch['id']


def context_matches(conn, bank, batch, account, *, include_claimed=False):
    if (batch.get('status') != 'open' or bank not in enabled_banks(conn)
            or not active(conn, 'codex', batch.get('generation')) or not account.get('connected')
            or any(account.get(k) != batch['financial'].get(k) for k in FINANCIAL_FIELDS)):
        return False
    latest = conn.execute("SELECT id FROM jd_live_advice WHERE bank=? AND analyst='codex' ORDER BY id DESC LIMIT 1",
                          (bank,)).fetchone()
    if not latest or latest[0] != batch['advice_id']:
        return False
    pending = account.get('pending_orders') or {}
    records = pending.get('records', [])
    if (pending.get('status') != 'fresh' or not pending.get('complete')
            or pending.get('total_count') != len(records)):
        return False
    expected = [*batch['pending'], *(item['order'] for item in batch['completed'])]
    if include_claimed:
        row = conn.execute('SELECT value FROM state WHERE key=?', ('jd_desktop_auto_mutation:' + bank,)).fetchone()
        mutation = json.loads(row[0]) if row else {}
        if (mutation.get('batch_id') == batch['id'] and
                mutation.get('id') not in {item['request_id'] for item in batch['completed']}):
            order = pending_match(mutation['plan'], records)
            seen = stamp((account.get('component_times') or {}).get('pending_orders'))
            if order is None or seen is None or seen <= stamp(mutation['claimed_at']):
                return False
            expected.append(order)
    from .jd_live_proposals import marketable_check

    added = expected[len(batch['pending']):]
    return (identities(expected) == identities(records)
            and not any(marketable_check(order, account.get('quote') or {}) for order in added))


def observe(store, bank, mutation, account, now):
    batch = read(store.conn, bank)
    if (batch.get('status') != 'open' or mutation.get('batch_id') != batch.get('id')
            or mutation.get('advice_id') != batch.get('advice_id')
            or mutation.get('order_index') not in batch['indices']):
        return
    if mutation['order_index'] in {item['index'] for item in batch['completed']}:
        return
    order = pending_match(mutation['plan'], (account.get('pending_orders') or {}).get('records', []))
    if (mutation.get('verification_result') != 'observed_in_waiting_list' or order is None
            or not context_matches(store.conn, bank, batch, account, include_claimed=True)):
        batch.update(status='stopped', message='挂单后账户或委托发生额外变化，转最新账户复评')
    else:
        batch['completed'].append({'index': mutation['order_index'], 'request_id': mutation['id'],
                                   'verified_at': mutation['verified_at'],
                                   'order': {k:order.get(k) for k in ORDER_IDENTITY}})
        if len(batch['completed']) == len(batch['indices']):
            batch['status'] = 'completed'
    batch['updated_at'] = now.isoformat()
    store.set_state(PREFIX + bank, batch)


def continuing(conn, bank, advice_id, now):
    batch = read(conn, bank)
    if (batch.get('advice_id') != advice_id or batch.get('status') != 'open' or not batch.get('completed')
            or len(batch['completed']) >= len(batch['indices'])):
        return False
    account = next(iter(accounts(conn, now, include_advice=False, selected_bank=bank)), {})
    return context_matches(conn, bank, batch, account)


def intermediate_update(conn, account, advice_id):
    """Do not start account-change analysis halfway through known pending additions."""
    batch = read(conn, account['bank'])
    if batch.get('advice_id') != advice_id or not context_matches(
            conn, account['bank'], batch, account, include_claimed=True):
        return False
    # At the final addition the normal account-change review should resume.
    added = len((account.get('pending_orders') or {}).get('records', [])) - len(batch['pending'])
    return 0 < added < len(batch['indices'])


def project_advice(conn, account, advice, now):
    """Recheck current market guards in memory; never rewrite the archived advice/revision."""
    bank = account['bank']
    batch = read(conn, bank)
    if (batch.get('advice_id') != advice.get('id') or batch.get('revision') != advice.get('snapshot_revision')
            or not advice_window_open(advice.get('expires_at'), now)
            or not batch.get('completed') or not context_matches(conn, bank, batch, account)):
        return None
    projected = deepcopy(advice)
    projected.update(lifecycle_status='current', action_status='current', status='current')
    from .jd_live_path import current_state
    from .jd_live_buy_guard import current_entry_state
    from .jd_live_proposals import current_order_state
    from .jd_live_semantics import minimum_buy_checks

    projected.setdefault('checks', []).extend(minimum_buy_checks(projected, account.get('minimum_buy_grams')))
    current_state(projected, account, conn)
    current_entry_state(conn, account, projected, now)
    current_order_state(projected, account, now)
    return projected
