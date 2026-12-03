"""Persistent desktop automation preference; HTTP never invokes the JD client."""
import json
from datetime import datetime, timezone

KEY = 'jd_desktop_auto_orders_control'
RUNTIME_KEY = 'jd_desktop_execution_runtime'


def read(conn, fallback=False):
    row = conn.execute('SELECT value FROM state WHERE key=?', (KEY,)).fetchone()
    return json.loads(row[0]) if row else {'enabled': bool(fallback), 'generation': 0, 'changed_at': None}


def initialize(store, fallback=False):
    with store.conn:
        value = {'enabled': bool(fallback), 'generation': 0,
                 'changed_at': datetime.now(timezone.utc).isoformat()}
        store.conn.execute('INSERT OR IGNORE INTO state(key,value,updated_at) VALUES(?,?,?)',
                           (KEY, json.dumps(value), value['changed_at']))
    return read(store.conn)


def set_enabled(conn, enabled):
    if type(enabled) is not bool:
        raise ValueError('自动挂撤开关须为布尔值')
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        old = read(conn)
        value = {**old, 'enabled': enabled}
        if old['changed_at'] is None or old['enabled'] != enabled:
            value.update(generation=old['generation'] + 1,
                         changed_at=datetime.now(timezone.utc).isoformat())
        conn.execute('INSERT INTO state(key,value,updated_at) VALUES(?,?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
                     (KEY, json.dumps(value), value['changed_at']))
        if not enabled:
            row = conn.execute("SELECT value FROM state WHERE key='jd_desktop_review'").fetchone()
            request = json.loads(row[0]) if row else {}
            if request.get('status') == 'queued' and request.get('source') == 'auto':
                request.update(status='cancelled', message='自动挂撤已关闭，取消尚未开始的自动请求')
                conn.execute("UPDATE state SET value=?,updated_at=? WHERE key='jd_desktop_review'",
                             (json.dumps(request), value['changed_at']))
    return value


def request_current(conn, request):
    row = conn.execute('SELECT value FROM state WHERE key=?', (KEY,)).fetchone()
    if not row:
        return True  # Requests from a collector predating the frontend control.
    value = json.loads(row[0])
    return value['enabled'] and request.get('control_generation') == value['generation']


def status(conn):
    value = read(conn)
    row = conn.execute('SELECT value FROM state WHERE key=?', (RUNTIME_KEY,)).fetchone()
    runtime = json.loads(row[0]) if row else {}
    from .jd_live_readonly import age

    recent = 0 <= age(runtime.get('at'), datetime.now(timezone.utc)) <= 180
    applied = recent and runtime.get('generation') == value['generation'] and (
        (runtime.get('mode') == 'auto_orders') == value['enabled'])
    from .controls import active

    return {**value, 'applied': bool(applied), 'worker_mode': runtime.get('mode'), 'worker_available': recent,
            'worker_message': runtime.get('message'), 'model_enabled': active(conn, 'codex')}


def sync_execution(store, settings, automatic, prefill):
    """Apply changes between serialized actions; a new generation never replays old advice."""
    import os
    from .jd_desktop_auto_orders import STATE_KEY as AUTO_KEY, arm
    from .jd_desktop_batch import stop
    from .jd_desktop_prefill import STATE_KEY as PREFILL_KEY, arm as arm_prefill
    from .jd_live_readonly import enabled_banks, age

    value = initialize(store, getattr(settings, 'jd_desktop_auto_limit_orders', False))
    eligible = settings.ai_trading_mode == 'live_only' and 'codex' in settings.ai_analysts
    wanted = eligible and value['enabled']
    want_prefill = eligible and not wanted and os.environ.get('GOLD_JD_DESKTOP_AUTO_PREPARE') == '1'
    now = datetime.now(timezone.utc)
    refresh = False
    if automatic is not None and (not wanted or automatic.get('control_generation') != value['generation']):
        for bank in enabled_banks(store.conn):
            stop(store, bank, '自动挂撤开关已变化，不继续旧批次', now)
        automatic = None
        refresh = True
    if wanted and automatic is None:
        automatic = {**arm(store), 'control_generation': value['generation']}
        store.set_state(AUTO_KEY, automatic)
        refresh = True
    elif not wanted and store.get_state(AUTO_KEY):
        store.set_state(AUTO_KEY, {})
    if want_prefill and prefill is None:
        prefill = arm_prefill(store)
    elif not want_prefill:
        prefill = None
        if store.get_state(PREFILL_KEY):
            store.set_state(PREFILL_KEY, {})
    mode = 'auto_orders' if automatic is not None else 'prefill' if prefill is not None else 'readonly'
    runtime = store.get_state(RUNTIME_KEY, {})
    if (runtime.get('mode'), runtime.get('generation')) != (mode, value['generation']) or age(runtime.get('at'), now) >= 30:
        message = '连接层未启用 Codex，请检查启动配置' if value['enabled'] and not eligible else None
        store.set_state(RUNTIME_KEY, {'mode': mode, 'generation': value['generation'], 'at': now.isoformat(),
                                     'message': message})
    return automatic, prefill, refresh
