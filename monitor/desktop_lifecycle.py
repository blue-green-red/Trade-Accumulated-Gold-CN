"""Cooperative idle-boundary pause for user-initiated Windows worker restarts."""
from datetime import datetime, timezone
import os

CAPABILITY = 'jd_desktop_lifecycle'
REQUEST = 'jd_desktop_restart_request'


def register(store):
    store.set_state(CAPABILITY,{'version':1,'pid':os.getpid(),'at':datetime.now(timezone.utc).isoformat()})


def paused(store, now=None):
    now = now or datetime.now(timezone.utc)
    request = store.get_state(REQUEST,{})
    try:
        active = bool(request.get('id') and datetime.fromisoformat(request['expires_at'])>now)
    except (KeyError,ValueError,TypeError):
        active = False
    if not active: return False
    capability = store.get_state(CAPABILITY,{})
    if capability.get('acknowledged_request') != request['id']:
        store.set_state(CAPABILITY,{**capability,'pid':os.getpid(),'acknowledged_request':request['id'],
                                    'acknowledged_at':now.isoformat()})
    return True
