"""Dispatch newly published Codex orders through the serialized desktop worker."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .ai_events import enqueue
from .controls import active
from .jd_desktop import REVIEW_QUEUE_SECONDS, limit_confirmed, review_state, wait_for, write_review
from .jd_desktop_cancel import ORDER_IDENTITY, cancellation_plan, claim_blocks
from .jd_desktop_credentials import payment_pin
from .jd_desktop_limit_buy import OrderCapacityError, current_plan
from .jd_live_conditions import stamp
from .jd_live_proposals import ORDER_CAPACITY_MESSAGE, remaining_order_slots
from .jd_live_readonly import accounts, age, enabled_banks
from .jd_order_types import ORDER_KINDS

STATE_KEY = "jd_desktop_auto_orders"
MUTATION_PREFIX = "jd_desktop_auto_mutation:"


def arm(store):
    state = {"armed_at": datetime.now(timezone.utc).isoformat(), "banks": {}}
    from .jd_desktop_batch import stop

    for bank in enabled_banks(store.conn):
        stop(store, bank, '服务重启，按最新账户重新分析，不重放旧批次', stamp(state['armed_at']))
    store.set_state(STATE_KEY, state)
    return state


def record_mutation(conn, request, at):
    bank = request["bank"]
    claim = {k: request[k] for k in ("id", "action", "plan", "advice_id", "order_index") if k in request}
    if request.get('batch_id'):
        claim.update({k:request[k] for k in ('batch_id', 'advice_id', 'order_index')})
    write_review(conn, {**claim, "claimed_at": at.isoformat()}, at, MUTATION_PREFIX + bank)


def matches_pending(request, pending):
    plan = request["plan"]
    if request["action"] == "cancel_limit_order":
        return not any(o["order_key"] == plan["order_key"] for o in pending)
    deadline = stamp(plan["deadline"])
    return any(o["kind"] == plan["kind"] and o["price_cny"] == float(plan["price"])
               and o.get("loss_price_cny") == (float(plan["loss_price"]) if plan.get("loss_price") else None)
               and o["grams"] == float(plan["grams"])
               and (expiry := stamp(o.get("expires_at"))) is not None
               and 0 <= (deadline - expiry).total_seconds() < 60 for o in pending)


def reconcile(store, bank, now):
    mutation = store.get_state(MUTATION_PREFIX + bank)
    if not mutation or mutation.get("verified_at"):
        if mutation and mutation.get('verification_result') == 'removed_from_waiting_list':
            from .jd_desktop_submission import record_cancelled_submission

            with store.conn:
                record_cancelled_submission(store.conn, bank, mutation)
        return True
    account = next(iter(accounts(store.conn, now, include_advice=False, selected_bank=bank)), {})
    pending = account.get("pending_orders") or {}
    seen = stamp((account.get("component_times") or {}).get("pending_orders"))
    if (pending.get("status") != "fresh" or not pending.get("complete") or seen is None
            or seen <= stamp(mutation["claimed_at"])):
        return False
    result = "observed_in_waiting_list"
    if not matches_pending(mutation, pending["records"]):
        if mutation["action"] == "cancel_limit_order":
            result = 'still_in_waiting_list'
        else:
            result = "absent_from_waiting_list"
    elif mutation["action"] == "cancel_limit_order":
        result = "removed_from_waiting_list"
    verified = {**mutation, "verified_at": seen.isoformat(), "verification_result": result}
    store.set_state(MUTATION_PREFIX + bank, verified)
    from .jd_execution_journal import request_event, verified_cancellation
    from .jd_replacement_intents import cancellation_observed
    with store.conn:
        request_event(store.conn,verified,seen.isoformat(),bank,kind='verification')
        cancellation_observed(store.conn,bank,verified)
        verified_cancellation(store.conn,bank,verified,review_state(store.conn))
    if result == 'removed_from_waiting_list':
        from .jd_desktop_submission import record_cancelled_submission

        with store.conn:
            record_cancelled_submission(store.conn, bank, verified)
    if mutation.get('batch_id'):
        from .jd_desktop_batch import observe

        observe(store, bank, verified, account, now)
    return True


def advice_after_mutation(raw, created_at, verified_at):
    orders = raw.get("input_data_status") or {}
    orders_at = stamp(orders.get("orders_at"))
    return (stamp(created_at) > verified_at and orders.get("orders") == "fresh"
            and orders.get("orders_complete") is True and orders_at is not None and orders_at >= verified_at)


def verify_waiting_list(conn, reader, bank, now):
    account = next(iter(accounts(conn, now, include_advice=False, selected_bank=bank)), {})
    expected = (account.get("pending_orders") or {}).get("records", [])
    reader.open_orders_panel(bank)
    try:
        reader.open_waiting_orders(bank)
        pending = wait_for(lambda: reader.read_pending_orders(bank), lambda value: value is not None)
        def identities(orders):
            return {tuple(order.get(k) for k in ORDER_IDENTITY) for order in orders}
        if pending is not None and pending.get("complete") and not remaining_order_slots(pending):
            raise OrderCapacityError(ORDER_CAPACITY_MESSAGE)
        if pending is None or not pending.get("complete") or identities(pending["records"]) != identities(expected):
            raise ValueError("京东待成交明细已变化，需要按新明细复评。")
    finally:
        reader.return_from_orders(bank)


def busy(review, now):
    status = review.get("status")
    return ((status == "queued" and age(review.get("requested_at"), now) < REVIEW_QUEUE_SECONDS)
            or (status == "opening" and age(review.get("started_at"), now) < 60)
            or (status in ("prepared", "confirmation_requested") and not review.get("returned_home")
                and age(review.get("finished_at"), now) < 90))


def select_plan(conn, bank, advice_id, raw, now):
    cancellations = [i for i, o in enumerate(raw.get("order_management", [])) if o["action"] == "cancel"]
    if cancellations:
        for index in cancellations:
            try:
                plan = cancellation_plan(conn, bank, advice_id, index, now)
            except ValueError:
                continue
            if not claim_blocks(conn, bank, plan, advice_id):
                if payment_pin(bank) is None:
                    return None, "credential_unavailable"
                return ("cancel_limit_order", index, plan), "ready"
        return None, "cancellation_unverified"
    candidates = [(i, o) for i, o in enumerate(raw.get("suggested_orders", []))
                  if o["kind"] in ORDER_KINDS]
    candidates.sort(key=lambda entry: (entry[1]["kind"] not in ("stop_loss", "take_profit_stop_loss"),
                                       entry[1]["kind"] != "limit_" + raw["action"]))
    reason = "no_order"
    for index, order in candidates:
        kind = order["kind"]
        try:
            plan = current_plan(conn, bank, advice_id, index, now, kind=kind, automatic=True)
        except OrderCapacityError:
            return None, "order_capacity_reached"
        except ValueError:
            reason = "plan_unverified"
            continue
        if limit_confirmed(conn, bank, plan, advice_id=advice_id, now=now, automatic=True):
            reason = "order_already_sent"
            continue
        if payment_pin(bank) is None:
            return None, "credential_unavailable"
        return ("execute_" + kind, index, plan), "ready"
    return None, reason


def poll(store, reader, state):
    conn = store.conn
    from .jd_desktop_control import read as execution_control

    control = execution_control(conn, fallback=True)
    if not control['enabled'] or (control['changed_at'] is not None
                                 and state.get('control_generation') != control['generation']):
        return
    if not active(conn, "codex"):
        return
    now = datetime.now(timezone.utc)
    review = review_state(conn)
    waiting = []
    for bank in enabled_banks(conn):
        previous = state["banks"].get(bank, {})
        reconciled = reconcile(store, bank, now)
        if previous.get("status") == "awaiting_verification" and reconciled:
            state["banks"][bank] = {**previous, "status": "verified", "at": now.isoformat()}
            store.set_state(STATE_KEY, state)
        elif previous.get("request_id") and review.get("id") == previous["request_id"] and review.get("finished_at"):
            status = "verified" if review.get("mutation_claimed") and reconciled else review["status"]
            if review.get("mutation_claimed") and not reconciled:
                status = "awaiting_verification"
            if previous.get("status") != status:
                state["banks"][bank] = {**previous, "status": status, "at": now.isoformat()}
                store.set_state(STATE_KEY, state)
        if not reconciled:
            if not previous:
                mutation = store.get_state(MUTATION_PREFIX + bank)
                state["banks"][bank] = {"action": mutation["action"], "status": "awaiting_verification",
                                        "at": mutation["claimed_at"], "request_id": mutation["id"]}
                store.set_state(STATE_KEY, state)
            continue
        row = conn.execute("SELECT id,advice_json,created_at FROM jd_live_advice "
                           "WHERE bank=? AND analyst='codex' ORDER BY id DESC LIMIT 1", (bank,)).fetchone()
        raw = json.loads(row[1]) if row else {}
        mutation = store.get_state(MUTATION_PREFIX + bank) or {}
        verified_at = stamp(mutation.get("verified_at"))
        from .jd_desktop_batch import continuing

        batch_continues = bool(row and continuing(conn, bank, row[0], now))
        if verified_at and not batch_continues and (not row or not advice_after_mutation(raw, row[2], verified_at)):
            if state["banks"].get(bank, {}).get("status") != "awaiting_fresh_analysis":
                enqueue(conn, "codex", "京东条件单核对完成，按最新账户状态复评", 0,
                        event_id=f'live-desktop-order-reconciled:{bank}:{mutation["id"]}',
                        payload={"bank": bank, "orders_verified_at": verified_at.isoformat(),
                                 "verification_result": mutation.get("verification_result")})
                state["banks"][bank] = {"status": "awaiting_fresh_analysis", "at": now.isoformat()}
                store.set_state(STATE_KEY, state)
            continue
        if row is None or stamp(row[2]) < stamp(state["armed_at"]):
            continue
        if row[0] == previous.get("advice_id") and previous.get("status") == "unverified":
            retry_at = stamp(previous.get("at"))
            if retry_at is None or now - retry_at < timedelta(seconds=60):
                continue
            if (review.get("id") != previous.get("request_id") or review.get("mutation_claimed")
                    or not review.get("returned_home")):
                continue
        if (row[0] == previous.get("advice_id")
                and previous["status"] not in ("waiting_desktop", "plan_unverified", "credential_unavailable", "unverified")
                and not batch_continues):
            continue
        waiting.append((bank, row[0], raw, batch_continues))

    if busy(review, now):
        return
    # A policy change requiring an old order to be removed comes before placing a new one.
    waiting.sort(key=lambda entry: not any(o["action"] == "cancel" for o in entry[2].get("order_management", [])))
    for bank, advice_id, raw, batch_continues in waiting:
        candidate, status = select_plan(conn, bank, advice_id, raw, now)
        value = {"advice_id": advice_id, "status": status, "at": now.isoformat()}
        if candidate:
            try:
                reader.landing_page(bank)
            except Exception:
                value["status"] = "waiting_desktop"
            else:
                action, index, plan = candidate
                request = {"id": uuid4().hex, "bank": bank, "action": action, "status": "queued", "source": "auto",
                           "advice_id": advice_id, "order_index": index, "plan": plan, "requested_at": now.isoformat()}
                if control['changed_at'] is not None:
                    request['control_generation'] = control['generation']
                value.update(status="queued", action=action, request_id=request["id"])
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if busy(review_state(conn), now) or not active(conn, "codex"):
                        return
                    from .jd_desktop_control import request_current

                    if not request_current(conn, request):
                        return
                    if action != 'cancel_limit_order':
                        from .jd_desktop_batch import begin

                        batch_id = begin(conn, bank, advice_id, raw, request['id'], now)
                        if batch_id:
                            request['batch_id'] = batch_id
                    state["banks"][bank] = value
                    write_review(conn, state, now, STATE_KEY)
                    write_review(conn, request, now)
                return
        if batch_continues and status in ('plan_unverified', 'order_capacity_reached', 'order_already_sent', 'no_order'):
            from .jd_desktop_batch import stop

            stop(store, bank, '本批剩余建议未通过最新校验，转账户复评：' + status, now)
        previous = state["banks"].get(bank, {})
        if any(value[k] != previous.get(k) for k in ("advice_id", "status")):
            state["banks"][bank] = value
            store.set_state(STATE_KEY, state)
