"""Retain submission claims and distinguish new decisions from duplicate requests."""
import json

from .jd_live_conditions import stamp


def cancellation_proof(conn, bank, claim, claimed_at, mutation):
    from .jd_desktop_auto_orders import matches_pending

    plan = claim.get('plan') or {}
    cancelled = mutation.get('plan') or {}
    submitted, cancelling, verified = map(stamp, (claimed_at, mutation.get('claimed_at'), mutation.get('verified_at')))
    if (not claim.get('request_id') or not mutation.get('id') or submitted is None or cancelling is None
            or verified is None or not submitted < cancelling < verified
            or mutation.get('action') != 'cancel_limit_order'
            or mutation.get('verification_result') != 'removed_from_waiting_list'):
        return None
    try:
        matched = matches_pending({'action': 'execute', 'plan': {**plan, 'kind': plan.get('kind', 'limit_buy')}}, [cancelled])
    except (KeyError, TypeError, ValueError):
        matched = False
    if not matched:
        return None
    return {'request_id': claim['request_id'], 'plan': plan, 'cancel_request_id': mutation['id'],
            'order_key': cancelled.get('order_key'), 'verified_at': verified.isoformat()}


def record_cancelled_submission(conn, bank, mutation):
    from .jd_desktop import limit_claim_key, write_review

    key = limit_claim_key(bank, mutation.get('plan') or {})
    row = conn.execute('SELECT value,updated_at FROM state WHERE key=?', (key,)).fetchone()
    if row is None:
        return
    proof = cancellation_proof(conn, bank, json.loads(row[0]), row[1], mutation)
    if proof:
        previous = conn.execute('SELECT value FROM state WHERE key=?', (key + ':cancelled',)).fetchone()
        if not previous or json.loads(previous[0]) != proof:
            write_review(conn, proof, stamp(proof['verified_at']), key + ':cancelled')


def _same_terms(plan, order):
    return (order.get('kind') == plan.get('kind', 'limit_buy')
            and order.get('price_cny') == float(plan['price']) and order.get('grams') == float(plan['grams'])
            and order.get('loss_price_cny') == (float(plan['loss_price']) if plan.get('loss_price') else None))


def _observed_then_absent(conn, bank, claim, claimed_at, advice_id, orders_at):
    """Require the original request's positive verification and the new report's exact list.

    A different order can have overwritten the bank's last mutation. Absence alone
    never resolves an unverified submission or establishes how an order ended.
    """
    request_id = claim.get('request_id')
    if not request_id or not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jd_execution_journal'").fetchone():
        return False
    row = conn.execute("SELECT advice_id,payload FROM jd_execution_journal WHERE bank=? AND request_id=? "
                       "AND kind='verification' ORDER BY id DESC LIMIT 1", (bank, request_id)).fetchone()
    if not row or not row[0] or row[0] >= advice_id:
        return False
    event = json.loads(row[1])
    plan = claim['plan']
    verified = stamp(event.get('verified_at'))
    submitted = stamp(claimed_at)
    if (event.get('verification_result') != 'observed_in_waiting_list'
            or event.get('action') != 'execute_' + plan.get('kind', 'limit_buy')
            or any(event.get('plan', {}).get(k) != plan.get(k)
                   for k in ('kind', 'price', 'grams', 'loss_price', 'deadline'))
            or submitted is None or stamp(event.get('claimed_at')) != submitted
            or verified is None or not submitted < verified < stamp(orders_at)):
        return False
    snapshots = conn.execute("SELECT payload FROM jd_execution_journal WHERE bank=? AND kind='pending_snapshot' "
                             "AND observed_at=? LIMIT 2", (bank, orders_at)).fetchall()
    if len(snapshots) != 1:
        return False
    snapshot = json.loads(snapshots[0][0])
    return (snapshot.get('complete') is True and isinstance(snapshot.get('records'), list)
            and not any(_same_terms(plan, order) for order in snapshot['records']))


def released_for_new_advice(conn, bank, claim, claimed_at, advice_id, now, *, automatic=False):
    from .jd_desktop import limit_claim_key
    from .jd_desktop_auto_orders import MUTATION_PREFIX, advice_after_mutation
    from .jd_live_readonly import accounts, age

    if type(advice_id) is not int:
        return False
    key = limit_claim_key(bank, claim['plan']) + ':cancelled'
    row = conn.execute('SELECT value FROM state WHERE key=?', (key,)).fetchone()
    proof = json.loads(row[0]) if row else {}
    if proof.get('request_id') != claim.get('request_id') or proof.get('plan') != claim['plan']:
        row = conn.execute('SELECT value FROM state WHERE key=?', (MUTATION_PREFIX + bank,)).fetchone()
        proof = cancellation_proof(conn, bank, claim, claimed_at, json.loads(row[0]) if row else {}) or {}
    verified = stamp(proof.get('verified_at'))
    row = conn.execute("SELECT id,created_at,advice_json FROM jd_live_advice WHERE bank=? AND analyst='codex' "
                       'ORDER BY id DESC LIMIT 1', (bank,)).fetchone()
    if not row or row[0] != advice_id:
        return False
    raw = json.loads(row[2])
    orders_at = (raw.get('input_data_status') or {}).get('orders_at')
    observed = stamp(orders_at)
    published = stamp(row[1])
    if (observed is None or published is None or published > now
            or not advice_after_mutation(raw, row[1], observed)):
        return False
    account = next(iter(accounts(conn, now, include_advice=False, selected_bank=bank)), {})
    pending = account.get('pending_orders') or {}
    records = pending.get('records')
    seen = stamp((account.get('component_times') or {}).get('pending_orders'))
    if (not account.get('connected') or pending.get('status') != 'fresh' or pending.get('complete') is not True
            or not isinstance(records, list) or pending.get('total_count', len(records)) != len(records)
            or seen is None or not observed <= seen <= now
            or any(_same_terms(claim['plan'], order) for order in records)):
        return False
    if verified is not None and observed >= verified and age(seen.isoformat(), now) <= 180:
        return True
    # Only the automatic worker re-reads the actual waiting list before preparing
    # the form. The analysis itself can take longer than three minutes.
    return (automatic and account.get('source') == 'desktop'
            and _observed_then_absent(conn, bank, claim, claimed_at, advice_id, orders_at))
