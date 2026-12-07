"""Small, read-only payloads for task-specific mobile screens. Legacy APIs stay intact."""
from collections import Counter
from datetime import datetime,timezone
import json

from .autonomous import summaries,enabled,exists
from .controls import active
from .jd_live_readonly import accounts as live_accounts
from .jd_live_conditions import stamp
from .model_visibility import hidden_models

LIVE_FIELDS = ('bank','name','status','connected','fetched_at','checked_at','message','official_url',
               'total_grams','sellable_grams','frozen_grams','cash_cny','cash_source','cash_declared_at',
               'average_cost_cny','average_cost_label','holding_pnl_cny','holding_pnl_basis','quote','display_price','source','sell_fee_rate','pending_order_count','cash_observation',
               'risk_profile','position_pct','account_risk','protection_state','component_times','coverage','order_submission_enabled')
PORTFOLIO_FIELDS = ('key','model','analyst','name','start_mode','started','started_at','budget','value','return',
                    'cash','grams','position_pct','paused','realized_pnl','unrealized_pnl','pnl_breakdown')


def live_fields(account):
    result={k:account.get(k) for k in LIVE_FIELDS}
    pending=account.get('pending_orders') or {}
    result['pending_order_summary']={k:pending.get(k) for k in ('status','complete','freshness_reason')}
    result['pending_order_summary']['observed_at']=(account.get('component_times') or {}).get('pending_orders')
    return result


def live_summary(account):
    now=datetime.now(timezone.utc)
    result=live_fields(account)
    result['advice_summary']=[]
    for advice in account.get('advice',[]):
        pending=sum(1 for p in advice.get('suggested_orders',[]) if not p.get('checks')
                    and stamp(p.get('expires_at')) and stamp(p['expires_at'])>now
                    and (p.get('execution_progress') or {}).get('status','not_observed')=='not_observed')
        result['advice_summary'].append({**{k:advice.get(k) for k in ('id','analyst','created_at','expires_at','status','action_status','action')},
                                        'summary':advice.get('reason') or '',
                                        'cancel_order_count':sum(p.get('action') in ('cancel','replace') for p in advice.get('order_management',[])),
                                        'suggested_order_count':pending if advice.get('action_status',advice.get('status'))=='current' else 0})
    return result


def desktop_execution(conn, settings, bank=None):
    """Small presentation-only execution snapshots; never calls or configures the worker."""
    if getattr(settings, 'jd_live_source', 'web') != 'desktop':
        return {}
    from .web import get_state
    from .jd_desktop_control import status
    from .jd_desktop_auto_orders import STATE_KEY, MUTATION_PREFIX
    automatic = get_state(conn, STATE_KEY) or {}
    request = get_state(conn, 'jd_desktop_review') or {}
    banks = [bank] if bank else list((automatic.get('banks') or {}).keys())
    if not bank and request.get('bank') and request['bank'] not in banks:
        banks.append(request['bank'])
    has_advice = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jd_live_advice'").fetchone()
    if not bank and has_advice:
        from .jd_live_readonly import enabled_banks
        banks = list(dict.fromkeys([*banks, *enabled_banks(conn)]))
    values = {}
    for key in banks:
        mutation = get_state(conn, MUTATION_PREFIX + key) or {}
        fields = ('id','advice_id','order_index','action','status','requested_at','started_at','finished_at',
                  'message','returned_home','order_submitted','order_removed_from_pending','plan')
        latest = None
        row = conn.execute("SELECT id,created_at,advice_json FROM jd_live_advice WHERE bank=? AND analyst='codex' ORDER BY id DESC LIMIT 1", (key,)).fetchone() if has_advice else None
        if row:
            advice = json.loads(row[2])
            orders = advice.get('suggested_orders') or []
            management = advice.get('order_management') or []
            from .jd_desktop_batch import read as batch_read
            batch = batch_read(conn, key)
            same_batch = batch.get('advice_id') == row[0]
            latest = {'analyst':'codex', 'advice_id':row[0], 'created_at':row[1], 'order_count':len(orders),
                      'cancel_count':sum(item.get('action') == 'cancel' for item in management),
                      'cancel_indices':[i for i,item in enumerate(management) if item.get('action') == 'cancel'],
                      'replace_count':sum(item.get('action') == 'replace' for item in management),
                      'completed_order_indices':sorted({item['index'] for item in batch.get('completed', [])
                          if same_batch and item.get('verified_at') and type(item.get('index')) is int and 0 <= item['index'] < len(orders)}),
                      'batch_stopped':same_batch and batch.get('status') == 'stopped',
                      'batch_message':batch.get('message') if same_batch else None}
        values[key] = {'latest':latest, 'automatic':automatic.get('banks', {}).get(key),
                       'request':{k:request.get(k) for k in fields if k in request} if request.get('bank') == key else None,
                       'observation':{k:mutation.get(k) for k in ('id','action','plan','claimed_at','verified_at','verification_result') if k in mutation}}
    return {'desktop_auto_orders_control':status(conn), 'desktop_execution':values}


def message_history(conn,settings):
    """One logical sent message per row, with attempts and associated events underneath."""
    from .notification_outbox import visible_tasks
    hidden=hidden_models(conn);groups={}
    for raw in conn.execute('SELECT * FROM notification_deliveries ORDER BY id DESC LIMIT 100'):
        row=dict(raw)
        keys=json.loads(row.get('event_keys_json') or '[]')
        if settings.ai_trading_mode=='live_only':
            from .notification_control import event_topic,topics_for_mode
            allowed=topics_for_mode('live_only',conn)
            saved=[r[0] for r in conn.execute('SELECT event_json FROM notification_outbox WHERE event_key IN ('+','.join('?' for _ in keys)+')',keys)] if keys else []
            if not saved or any(event_topic(json.loads(event)) not in allowed for event in saved):continue
        events=[dict(r) for r in conn.execute('SELECT key,title,ts FROM alerts WHERE key IN ('+','.join('?' for _ in keys)+')',keys)] if keys else []
        if any(m in (row['title']+' '+ ' '.join(keys)+' '+' '.join(e['title'] for e in events)).lower() for m in hidden):continue
        group=(row['category'],tuple(sorted(keys)) or (str(row['id']),))
        attempt={k:row.get(k) for k in ('id','ts','status','channel','provider_id','provider_code')}
        if group not in groups:
            groups[group]={**{k:row.get(k) for k in ('id','ts','title','status','category','channel','provider_id','provider_code')},
                           'events':events,'attempts':[]}
        groups[group]['attempts'].append(attempt)
    messages=list(groups.values())[:15]
    represented={e['key'] for m in messages for e in m['events']}
    for task in visible_tasks(conn,settings.ai_trading_mode):
        if any(m in (task['title']+' '+task['key']).lower() for m in hidden):continue
        matching=next((m for m in messages if any(e['key']==task['key'] for e in m['events'])),None)
        if matching:
            matching.setdefault('tasks',[]).append(task)
            priority={'uncertain':0,'sending':1,'retry':2,'pending':3,'failed':4,'cancelled':5}
            matching['status']=min(matching['tasks'],key=lambda t:priority.get(t['status'],6))['status']
            matching['next_attempt_at']=min((t['next_attempt_at'] for t in matching['tasks'] if t['status']=='retry'),default=None)
        elif task['key'] not in represented:
            row=conn.execute('SELECT updated_at FROM notification_outbox WHERE event_key=?',(task['key'],)).fetchone()
            messages.insert(0,{'id':'task:'+task['key'],'ts':row[0] if row else None,'title':task['title'],
                              'status':task['status'],'category':'pending','events':[],'attempts':[],
                              'attempt_count':task['attempts'],'next_attempt_at':task['next_attempt_at']})
    return messages[:25]


def scoped_data(conn,settings,result,page,view,snap,quote,valuation,price):
    from .web import get_state,ai_section
    if getattr(settings, 'jd_live_source', 'web') == 'desktop':
        from .jd_desktop_control import status as control_status
        result['desktop_auto_orders_control'] = control_status(conn)
    if page=='strategies' and (view.endswith('-list') or view.startswith(('live/','simulation/'))):
        if view.startswith('live/'):
            _,bank,section=view.split('/')
            rows=live_accounts(conn,include_advice=section!='holdings',selected_bank=bank)
            if not rows:
                result.update(account_view='live',bank_view=section,live_account=None)
                return True
            account=rows[0];value=live_fields(account)
            if section=='holdings':
                value.update({k:account.get(k) for k in ('cash_balance_cny','cash_scope','holding_details','tracked_tranches')})
            elif section=='advice':
                value.update({k:account.get(k) for k in ('advice','pending_orders','review_status')})
                from .jd_live_presentation import presentation
                value['advice']=[{**a,'presentation':presentation(a)} for a in account.get('advice',[])]
            elif section=='orders':
                value.update(pending_orders=account.get('pending_orders'),order_history=account.get('order_history'),
                             advice=[{k:a.get(k) for k in ('id','analyst','created_at','expires_at','status','action_status','schema_version','lifecycle_status','action','order_management','review_conditions','execution_progress')} for a in account.get('advice',[])])
            else:
                value.update({k:account.get(k) for k in ('order_history','holding_details','closed_positions','recent_trade')})
                value['advice_history']=sorted(account.get('advice',[])+account.get('advice_history',[]),key=lambda a:a['id'],reverse=True)
                from .jd_live_presentation import presentation
                value['advice_history']=[{**a,'presentation':presentation(a)} for a in value['advice_history']]
            result.update(account_view='live',bank_view=section,live_account=value)
            result['live_readonly_sync']=get_state(conn,'jd_live_sync_status') or {}
            result['live_readonly_refresh']=get_state(conn,'jd_live_refresh') or {}
            result.update(desktop_execution(conn, settings, bank))
            if getattr(settings, 'jd_live_source', 'web') == 'desktop':
                from .jd_desktop_auto_orders import MUTATION_PREFIX, STATE_KEY as AUTO_ORDER_STATE
                from .jd_desktop_prefill import STATE_KEY
                prefill = get_state(conn, STATE_KEY) or {}
                if prefill.get('armed_at'):
                    result['desktop_prefill'] = prefill.get('banks', {}).get(bank) or {'status': 'watching'}
                auto_orders = get_state(conn, AUTO_ORDER_STATE) or {}
                if auto_orders.get('armed_at'):
                    status = dict(auto_orders.get('banks', {}).get(bank) or {'status': 'watching'})
                    mutation = get_state(conn, MUTATION_PREFIX + bank) or {}
                    if mutation.get('verification_result') == 'observed_in_waiting_list' and mutation.get('verified_at'):
                        plan = mutation['plan']
                        status['last_verified_submission'] = {
                            'kind': plan['kind'], 'price_cny': float(plan['price']), 'grams': float(plan['grams']),
                            'verified_at': mutation['verified_at'],
                        }
                        if plan.get('loss_price'):
                            status['last_verified_submission']['loss_price_cny'] = float(plan['loss_price'])
                    result['desktop_auto_orders'] = status
            return True
        if view.startswith('simulation/'):
            key=view.removeprefix('simulation/')
            owned=[a for a in summaries(conn,settings,price) if a['key']==key] if enabled(settings) and exists(conn) else []
            result.update(account_view='simulation',portfolio=owned[0] if owned and active(conn,key.split(':')[0]) else None)
            a=result['portfolio']
            if a and a['grams']<=1e-9 and (settings.ai_trading_mode=='risk_six_account' or a['start_mode'].startswith('short_')):
                from .short_review import wait_review
                feedback=wait_review(conn,a.get('plan'),quote,datetime.now(timezone.utc).isoformat())
                if feedback:a['short_wait_review']=feedback
            if a and (settings.ai_trading_mode=='risk_six_account' or a['start_mode'].startswith('short_')):
                from .participation_review import simulation
                a['participation_review']=simulation(conn,a,quote,datetime.now(timezone.utc).isoformat(),settings.sell_fee_rate,settings.spread_cny)
            return True
        rows=live_accounts(conn) if view!='simulation-list' else []
        mode=('live' if settings.ai_trading_mode=='live_only' or any(a.get('fetched_at') for a in rows) else 'simulation') if view=='auto-list' else view.removesuffix('-list')
        result['account_view']=mode
        if mode=='live':
            result.update(live_readonly=[live_summary(a) for a in rows],live_readonly_sync=get_state(conn,'jd_live_sync_status') or {},
                          live_readonly_refresh=get_state(conn,'jd_live_refresh') or {})
            result.update(desktop_execution(conn, settings))
        else:
            data=summaries(conn,settings,price) if enabled(settings) and exists(conn) else []
            result['leaderboard']=[{k:a.get(k) for k in PORTFOLIO_FIELDS} for a in data]
        return True
    if page=='ai' and view in ('research','control','evaluation'):
        result['ai_view']=view
        result['cadence']={'review_minutes':settings.ai_short_review_minutes,'min_move_pct':settings.ai_periodic_min_move_pct,'max_idle_minutes':settings.ai_review_max_idle_minutes}
        if view=='control':return True
        data=ai_section(conn,settings)
        fields=(('analyst','name','ts','model','bias_short','bias_long','confidence','p_up_3d','p_down_3d','p_up_3m','p_down_3m',
                 'summary','drivers','sources','upcoming_events','hard_risk_event','hard_risk_note','_price_guard','_snapshot_at','_started_at','_completed_at')
                if view=='research' else ('analyst','name','ts','model','_performance','wave_input','_snapshot_at','_started_at','_completed_at'))
        analysts=[]
        for original in data['analysts']:
            value={k:original.get(k) for k in fields}
            if view=='research':
                value['action_counts']=dict(Counter(d.get('action') for d in (original.get('account_decisions') or {}).values())) if settings.ai_trading_mode!='live_only' else {}
                value['live_advice_count']=sum(v is not None for v in (original.get('live_account_advice') or {}).values())
            analysts.append(value)
        result['ai']={'enabled':data['enabled'],'analysts':analysts}
        if view=='evaluation':result['ai_inputs']=get_state(conn,'ai_inputs')
        return True
    if page=='notifications' and view in ('settings','history'):
        result['notification_view']=view
        result['notifications']={'configured':bool(settings.pushplus_token or settings.serverchan_sendkey),
                                 'channel':'PushPlus' if settings.pushplus_token else 'Server酱' if settings.serverchan_sendkey else None}
        if view=='settings':
            from .notification_control import visible_subscriptions
            from .jd_login_watch import public_state
            result['notifications']['subscriptions']=visible_subscriptions(conn,settings.ai_trading_mode)
            result['notifications']['login_watch']=public_state(conn)
        else:result['notifications']['messages']=message_history(conn,settings)
        return True
    if page=='me':
        result.update(desktop_execution(conn, settings))
        result['preferences']={'notification_configured':bool(settings.pushplus_token or settings.serverchan_sendkey),
                               'channel':'PushPlus' if settings.pushplus_token else 'Server酱' if settings.serverchan_sendkey else None}
        return True
    if page=='overview' and view=='summary':
        from .page_data import _totals,_plans
        result['execution']={'quote':quote,'valuation_quote':valuation,'ready':quote is not None,'status':snap.get('jd_quote_status')}
        result['snapshot']={k:snap.get(k) for k in ('ts','market_open','jd_session')}
        result['live_readonly']=[live_summary(a) for a in live_accounts(conn)]
        result.update(desktop_execution(conn, settings))
        data=summaries(conn,settings,price) if enabled(settings) and exists(conn) else []
        result['comparison']={'models':_totals(conn,settings,data)}
        plans=_plans(conn,settings)
        result['pending_simulation_count']=len(plans['plans'])
        result['hard_events_24h']=((get_state(conn,'web_macro') or {}).get('hard_events_24h') or [])[:1]
        return True
    return False
