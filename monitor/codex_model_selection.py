"""Persistent Codex model preference; saving never schedules or cancels analysis."""
import json
import hashlib
import os
from pathlib import Path
import re
import tempfile
import threading
from datetime import datetime, timezone

KEY = 'codex_model_selection'
INFLIGHT_KEY = 'codex_model_inflight'
MODEL_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$')
CATALOG_LOCK = threading.Lock()


def _catalog_identity(root,data):
    # CLI cache identity also varies with client version. Scope our snapshot to
    # the signed-in account instead; never persist login tokens or the raw ID.
    identity=data.get('identity')
    try:
        auth_path=root/'auth.json'
        auth=json.loads(auth_path.read_text(encoding='utf-8')) if auth_path.stat().st_size<=2_000_000 else {}
        tokens=auth.get('tokens') or {}
        account=tokens.get('account_id') if isinstance(tokens,dict) else None
        if auth.get('auth_mode')=='chatgpt' and isinstance(account,str) and account:
            identity=['chatgpt',account]
    except (OSError,ValueError,TypeError,AttributeError):pass
    return hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()


def catalog():
    # Multiple CLI versions share CODEX_HOME. An older desktop app can overwrite
    # the npm CLI's catalog without actually revoking that account's newer models.
    with CATALOG_LOCK:
        return _catalog()


def _catalog():
    root = Path(os.environ['CODEX_HOME']).expanduser() if os.environ.get('CODEX_HOME') else Path.home()/'.codex'
    path = root/'models_cache.json'
    try:
        if path.stat().st_size > 2_000_000:
            return [], None
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get('models'), list):
            return [], None
        identity = _catalog_identity(root,data)
        owned = root/'gold-monitor-models-cache.json'
        def version(value):
            match=re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(-.+)?',str(value or ''))
            return (*map(int,match.groups()[:3]),not bool(match[4])) if match else ()
        current_version=version(data.get('client_version'))
        try:
            saved=json.loads(owned.read_text(encoding='utf-8')) if owned.stat().st_size<=2_000_000 else {}
        except (OSError,ValueError,TypeError):saved={}
        if (isinstance(saved,dict) and isinstance(saved.get('models'),list)
                and saved.get('identity_sha256')==identity and current_version
                and version(saved.get('client_version'))>current_version):
            data=saved
        choices = []
        for model in data['models']:
            if not isinstance(model, dict):
                continue
            slug = model.get('slug')
            if (isinstance(slug, str) and MODEL_ID.fullmatch(slug) and model.get('visibility') == 'list'
                    and slug not in {c['id'] for c in choices}):
                choices.append({'id': slug, 'name': str(model.get('display_name') or slug)[:100]})
        if data is not saved and current_version:
            snapshot={'client_version':data['client_version'],'identity_sha256':identity,
                      'fetched_at':data.get('fetched_at'),'models':[
                          {'slug':c['id'],'display_name':c['name'],'visibility':'list'} for c in choices]}
            if snapshot!=saved:
                temporary=None
                try:
                    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=root,
                                                     prefix='.gold-models-',suffix='.tmp',delete=False) as stream:
                        temporary=Path(stream.name)
                        json.dump(snapshot,stream,ensure_ascii=False)
                    os.replace(temporary,owned)
                except OSError:pass  # A read-only CLI home must not break model selection.
                finally:
                    if temporary:
                        try:temporary.unlink(missing_ok=True)
                        except OSError:pass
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
