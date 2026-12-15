"""One bounded, account-only correction before publication; never submits orders."""
from copy import deepcopy
from dataclasses import replace
import json
import logging
import time
from types import SimpleNamespace
from pydantic import BaseModel

from .jd_live_advice import (LiveAdvice,DailyLiveAdviceSet,validate_order_plan,
    ACCOUNT_HORIZON,DESKTOP_ACCOUNT_STRATEGY_RULES,ACCOUNT_OUTPUT_RULES,DESKTOP_ORDER_OUTPUT_RULES)
from .jd_live_proposals import trigger_prices,MAX_PENDING_CONDITIONAL_ORDERS
from .store import utc_now

log=logging.getLogger(__name__)
REPAIR_RULE = ('这是同轮账户委托修正，不重新研究市场。按原快照和校验反馈修正出错银行，保留参与或保护目的；'
    '可先撤旧单并用next_orders保存后继方案，未核实撤成前不能预支释放。无可行方案时说明具体缺口。'
    '保持原即时动作、克重、入场字段、判断周期和有效期不变；不为消除冲突而无依据挪价或删去保护。'
    '只返回账户Schema，不调用工具、不猜测新成交。')


class PlanRepairResult(BaseModel):
    live_account_advice:DailyLiveAdviceSet

    # The common CLI runner also serves research results. Keep its return contract
    # without adding research or source fields to this account-only schema.
    @property
    def research_notes(self):return ''

    @property
    def sources(self):return []


def preview(raw,source,now,minimum=None):
    value=LiveAdvice.model_validate(raw).model_dump()
    warnings=validate_order_plan(value,deepcopy(source),now,minimum,
        downside='downside_scenarios' in raw,entry='limit_buy_reviews' in raw,path='position_path' in raw)
    return value,list(dict.fromkeys(warnings))


def feedback(raw,source,now,minimum=None):
    part=source.get('pending_orders') or {}
    if (source.get('status')!='fresh' or (source.get('quote') or {}).get('status')!='fresh'
            or part.get('status')!='fresh' or part.get('complete') is not True):return None
    has_plan=raw.get('suggested_orders') or any(i.get('next_orders') or i.get('action')=='replace'
                                             for i in raw.get('order_management',[]))
    if not has_plan:return None
    _,warnings=preview(raw,source,now,minimum)
    if not warnings:return None
    # Unknown observations require collection, not invented values from another model call.
    plans=[*raw.get('suggested_orders',[]),*(o for i in raw.get('order_management',[]) for o in i.get('next_orders',[]))]
    if source.get('cash_cny') is None and any(o.get('kind')=='limit_buy' for o in plans):
        return None
    records=[o for o in part.get('records',[]) if o.get('status') in ('pending','partially_filled')]
    if any(o.get('status')=='partially_filled' and o.get('filled_grams') is None for o in records):return None
    occupied=[{'order_key':o['order_key'],'kind':o['kind'],'grams':o.get('grams'),
               'filled_grams':o.get('filled_grams'),'trigger_prices_cny':[float(p) for p in sorted(trigger_prices(o))]}
              for o in records]
    return {'errors':warnings,'occupied_orders':occupied,'maximum_pending_orders':MAX_PENDING_CONDITIONAL_ORDERS,
            'previous_plan':deepcopy(raw)}


def unchanged(conn,model,generation,inputs,banks,settings,now):
    from .controls import active
    from .price_guard import read,bank_moves_during_analysis
    if not active(conn,model,generation):return '模型开关已变化'
    if read(conn,'ai_price_guard:'+model).get('invalidated_at'):return '行情保护已使本轮失效'
    for bank in banks:
        row=conn.execute('SELECT revision FROM jd_live_snapshots WHERE bank=?',(bank,)).fetchone()
        if not row or row[0] != inputs['accounts'][bank].get('revision'):return '账户或委托已变化，需新快照分析'
    moves=bank_moves_during_analysis(conn,inputs,now,settings.ai_inflight_max_move_pct)
    if any(bank in moves for bank in banks):return '银行报价已明显变化，需新快照分析'
    return None


def run_model(analyst,store,inputs,reports,context,usage):
    from .codex_runtime import run
    usage['_frozen_no_tools']=True
    # Reuse the existing strategy/contract. Only an error-triggered invocation gets
    # the short correction instruction; normal analysis prompts remain unchanged.
    system='\n'.join((REPAIR_RULE,ACCOUNT_HORIZON,DESKTOP_ACCOUNT_STRATEGY_RULES,
                      ACCOUNT_OUTPUT_RULES,DESKTOP_ORDER_OUTPUT_RULES))
    settings=replace(analyst.settings,ai_max_searches=0,ai_history_max_queries=0,
                     ai_page_fetch_max_calls=0,codex_resume_enabled=False)
    adapter=SimpleNamespace(settings=settings,analyst=analyst.analyst,model=analyst.model,
        store=store,_generation=analyst._generation,result_type=lambda _:PlanRepairResult,
        analysis_system=lambda _:system,_run_process=analyst._run_process)
    repair_context={'snapshot_at':context.get('snapshot_at'),'now_bj':context.get('now_bj'),
        'live_readonly_accounts':{**inputs,'accounts':{bank:deepcopy(inputs['accounts'][bank]) for bank in reports}},
        'order_plan_feedback':reports}
    return run(adapter,repair_context,usage)[2]


def repair(analyst,store,view,inputs,context,usage,parent_attempt,*,clock=utc_now):
    """At most one extra call, regular quota only, no publication until it returns."""
    if (analyst.backend!='codex' or analyst.settings.ai_trading_mode!='live_only'
            or analyst.settings.jd_live_source!='desktop' or not inputs):return view,{}
    from .jd_live_readonly import buy_minimums,effective_buy_minimum,enabled_banks
    from .analysis_archive import record
    from .controls import active
    from .cadence import allowed
    minimums=buy_minimums(store.conn)
    enabled=set(enabled_banks(store.conn))
    original=view.live_account_advice.model_dump()
    reports={};limits={}
    now=clock()
    for bank,raw in original.items():
        source=(inputs.get('accounts') or {}).get(bank)
        if bank not in enabled or not raw or not source:continue
        limits[bank]=effective_buy_minimum(minimums.get(bank),source.get('minimum_buy_grams'))
        if error:=feedback(raw,source,now,limits[bank]):reports[bank]=error
    if not reports:return view,{}
    record(usage,'order_plan_repair_feedback',{'parent_attempt_id':parent_attempt,'maximum_extra_calls':1,'banks':reports})
    reason=unchanged(store.conn,analyst.analyst,analyst._generation,inputs,reports,analyst.settings,now)
    if reason:
        result={bank:{'status':'skipped','attempts':0,'reason':reason} for bank in reports}
        record(usage,'order_plan_repair_result',result)
        return view,result
    # Count the extra model invocation once without charging it to a new published view.
    with store.conn:
        store.conn.execute('BEGIN IMMEDIATE')
        if not active(store.conn,analyst.analyst,analyst._generation) or not allowed(analyst.settings,store.conn,analyst.analyst,clock()):
            result={bank:{'status':'skipped','attempts':0,'reason':'模型已关闭或普通分析额度不足，保留原校验阻断'} for bank in reports}
            extra_attempt=None
        else:
            extra_attempt=store.conn.execute("INSERT INTO ai_runs(analyst,started_at,trigger,run_id,status) VALUES(?,?,?,?,'running')",
                (analyst.analyst,clock().isoformat(),'委托方案修正',f'order-plan-repair:{parent_attempt}')).lastrowid
    if extra_attempt is None:
        record(usage,'order_plan_repair_result',result)
        return view,result
    extra={'input':0,'output':0,'searches':0,'_frozen_no_tools':True,'_archive':usage.get('_archive')}
    started=time.monotonic();state='completed';updated={}
    try:
        log.info('账户委托校验未通过，进行一次方案修正：%s','、'.join(reports))
        response=run_model(analyst,store,inputs,reports,context,extra)
        record(usage,'order_plan_repair_output',response.model_dump())
        reason=unchanged(store.conn,analyst.analyst,analyst._generation,inputs,reports,analyst.settings,clock())
        if reason:
            if not active(store.conn,analyst.analyst,analyst._generation):state='cancelled'
            result={bank:{'status':'discarded','attempts':1,'reason':reason} for bank in reports}
        else:
            proposed=response.live_account_advice.model_dump()
            result={}
            for bank in reports:
                raw=proposed.get(bank)
                if raw is None:
                    result[bank]={'status':'unresolved','attempts':1,'reason':'修正未返回该银行方案'}
                    continue
                core=('action','grams','price_condition','price_cny','entry_band','immediate_buy_case',
                      'entry_trigger_key','trade_horizon','valid_for_minutes')
                if any(raw.get(k)!=original[bank].get(k) for k in core):
                    result[bank]={'status':'unresolved','attempts':1,'reason':'委托修正改变了原即时动作、判断周期或有效期，需新一轮分析'}
                    continue
                _,errors=preview(raw,inputs['accounts'][bank],clock(),limits[bank])
                if errors:
                    result[bank]={'status':'unresolved','attempts':1,'reason':'一次修正仍未通过，停止重试','errors':errors}
                    continue
                actionable=bool(raw.get('suggested_orders') or any(i['action']=='cancel' and i.get('next_orders') for i in raw.get('order_management',[])))
                if not actionable:
                    result[bank]={'status':'deferred','attempts':1,'reason':'模型未给可执行替代方案，保留原校验阻断；未自动补价或补单'}
                    continue
                updated[bank]=getattr(response.live_account_advice,bank)
                result[bank]={'status':'resolved','attempts':1,'reason':'修正方案通过同一校验器'}
    except Exception as exc:
        state='failed' if active(store.conn,analyst.analyst,analyst._generation) else 'cancelled'
        result={bank:{'status':'failed','attempts':1,'reason':'方案修正调用未完成，保留原校验阻断','error_type':type(exc).__name__} for bank in reports}
        log.warning('账户委托方案修正未完成 (%s)',type(exc).__name__)
    finally:
        for key in ('input','output','searches'):
            usage[key]=usage.get(key,0)+extra.get(key,0)
        if extra.get('cached') is not None:usage['cached']=(usage.get('cached') or 0)+extra['cached']
        duration=round(time.monotonic()-started,3)
        usage.setdefault('performance',{}).update(order_plan_repair_calls=1,order_plan_repair_seconds=duration)
        # Parent metrics include both calls; don't double-count tokens in this quota-only row.
        with store.conn:
            store.conn.execute('UPDATE ai_runs SET status=?,completed_at=?,metrics_json=? WHERE id=?',
                (state,clock().isoformat(),json.dumps({'parent_attempt_id':parent_attempt,'phase':'order_plan_repair',
                    'tokens_reported_in_parent':True,'elapsed_seconds':duration}),extra_attempt))
    record(usage,'order_plan_repair_result',{'banks':result,'usage':{k:v for k,v in extra.items() if not k.startswith('_')}})
    if updated:
        view=view.model_copy(update={'live_account_advice':view.live_account_advice.model_copy(update=updated)})
    return view,result
