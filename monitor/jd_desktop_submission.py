"""Retain submission claims while permitting a new decision after verified cancellation."""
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


def released_for_new_advice(conn, bank, claim, claimed_at, advice_id, now):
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
    if verified is None:
        return False
    row = conn.execute("SELECT id,created_at,advice_json FROM jd_live_advice WHERE bank=? AND analyst='codex' "
                       'ORDER BY id DESC LIMIT 1', (bank,)).fetchone()
    if not row or row[0] != advice_id or not advice_after_mutation(json.loads(row[2]), row[1], verified):
        return False
    account = next(iter(accounts(conn, now, include_advice=False, selected_bank=bank)), {})
    pending = account.get('pending_orders') or {}
    seen = stamp((account.get('component_times') or {}).get('pending_orders'))
    if (not account.get('connected') or pending.get('status') != 'fresh' or pending.get('complete') is not True
            or seen is None or seen < verified or not 0 <= age(seen.isoformat(), now) <= 180):
        return False
    plan = claim['plan']
    return not any(order.get('kind') == plan.get('kind', 'limit_buy')
                   and order.get('price_cny') == float(plan['price']) and order.get('grams') == float(plan['grams'])
                   and order.get('loss_price_cny') == (float(plan['loss_price']) if plan.get('loss_price') else None)
                   for order in pending.get('records', []))
