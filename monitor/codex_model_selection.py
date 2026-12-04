"""Persistent Codex model preference; saving never schedules or cancels analysis."""
import json
import os
from pathlib import Path
import re
from datetime import datetime, timezone

KEY = 'codex_model_selection'
INFLIGHT_KEY = 'codex_model_inflight'
MODEL_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$')


def catalog():
    root = Path(os.environ['CODEX_HOME']).expanduser() if os.environ.get('CODEX_HOME') else Path.home()/'.codex'
    path = root/'models_cache.json'
    try:
        if path.stat().st_size > 2_000_000:
            return [], None
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get('models'), list):
            return [], None
        choices = []
        for model in data['models']:
            if not isinstance(model, dict):
                continue
            slug = model.get('slug')
            if (isinstance(slug, str) and MODEL_ID.fullmatch(slug) and model.get('visibility') == 'list'
                    and slug not in {c['id'] for c in choices}):
                choices.append({'id': slug, 'name': str(model.get('display_name') or slug)[:100]})
        return choices, data.get('fetched_at')
    except (OSError, ValueError, TypeError):
        return [], None


def read(conn, settings):
    row = conn.execute('SELECT value FROM state WHERE key=?', (KEY,)).fetchone()
    if row:
        return {**json.loads(row[0]), 'source': 'dashboard'}
    return {'model': settings.codex_model, 'revision': 0, 'changed_at': None, 'source': 'configuration'}


def status(conn, settings):
    value = read(conn, settings)
    choices, at = catalog()
    if value['model'] and value['model'] not in {c['id'] for c in choices}:
        choices.append({'id': value['model'], 'name': value['model'] + '（当前配置）'})
    running = completed = None
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('ai_runs','ai_views')")}
    if 'ai_runs' in tables:
        row = conn.execute('SELECT value FROM state WHERE key=?', (INFLIGHT_KEY,)).fetchone()
        inflight = json.loads(row[0]) if row else {}
        if inflight and conn.execute("SELECT 1 FROM ai_runs WHERE id=? AND analyst='codex' AND status='running'",
                                     (inflight.get('attempt_id'),)).fetchone():
            running = inflight
    if 'ai_views' in tables:
        row = conn.execute("SELECT model,ts FROM ai_views WHERE analyst='codex' AND error IS NULL ORDER BY ts DESC LIMIT 1").fetchone()
        if row:
            completed = {'model': (row[0] or 'default').removeprefix('codex:'), 'at': row[1]}
    from .controls import active
    if not active(conn, 'codex'):
        running = completed = None
    return {**value, 'choices': choices, 'catalog_at': at, 'running': running, 'last_completed': completed}


def set_model(conn, settings, model):
    if not isinstance(model, str) or model and not MODEL_ID.fullmatch(model):
        raise ValueError('请选择有效的 Codex 模型')
    choices, _ = catalog()
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        old = read(conn, settings)
        if model and model != old['model'] and model not in {c['id'] for c in choices}:
            raise ValueError('该模型未在本机 Codex 模型列表中，请先更新 CLI 模型列表')
        # Saving the current configured model also persists the dashboard preference.
        if old['source'] == 'dashboard' and model == old['model']:
            return status(conn, settings)
        at = datetime.now(timezone.utc).isoformat()
        value = {'model': model, 'revision': old['revision'] + 1, 'changed_at': at}
        conn.execute('INSERT INTO state(key,value,updated_at) VALUES(?,?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
                     (KEY, json.dumps(value), at))
    return status(conn, settings)


def bind_analysis(analyst, conn):
    """Capture one model at analysis start; concurrent preference writes cannot change this run."""
    value = read(conn, analyst.settings)
    analyst.model = value['model']
    analyst.model_label = f"codex:{analyst.model or 'default'}"
    return value


def record_inflight(conn, value, attempt_id, started_at):
    data = {'attempt_id': attempt_id, 'model': value['model'], 'revision': value['revision'], 'started_at': started_at}
    conn.execute('INSERT INTO state(key,value,updated_at) VALUES(?,?,?) '
                 'ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
                 (INFLIGHT_KEY, json.dumps(data), started_at))
