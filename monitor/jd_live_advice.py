"""Advisory output schema; no executable orders or financial API operations."""
import json
from datetime import datetime,timedelta,timezone
from typing import Literal,Optional
from pydantic import BaseModel,Field
from .jd_live_proposals import MAX_PENDING_CONDITIONAL_ORDERS,SuggestedOrder,validate_proposals,proposal_signature
from .jd_live_semantics import (immediate_signature, live_notification_parts, management_signature,
                                minimum_buy_checks, notification_parts, retest_buy_waiting)
from .jd_live_entry import LimitBuyReview
from .jd_live_entry_band import EntryBand, validate_entry_band
from .jd_live_exit_comparison import ExitCases, exit_comparison
from .jd_live_horizon import DAILY_TRADE_HORIZON_PATTERN, TRADE_HORIZON_PATTERN
from .jd_live_path import PositionPath
from .jd_order_types import ORDER_LABELS

class AdviceReassessment(BaseModel):
    change_summary:str=Field(min_length=1,max_length=120,description='相对上一轮的新增事实；无实质变化直说，不重复余额')
    thesis_status:Literal['new','valid','weakened','invalidated']
    thesis:str=Field(min_length=1,max_length=180,description='说明最可能的走势、使判断改变的证据及备选情景。观望时也写。')
    price_basis:str=Field(min_length=1,max_length=1200,description='约200字，说明报价品种、交易日范围、目标及退出价的推导与失效依据；测算另列保守回补价。完整句收尾。')

class ReplacementOrder(BaseModel):
    grams:Optional[float]=Field(default=None,gt=0,allow_inf_nan=False)
    price_condition:Optional[Literal['at_or_above','at_or_below']]=None
    price_cny:Optional[float]=Field(default=None,gt=0,allow_inf_nan=False)
    expires_at:Optional[str]=Field(default=None,max_length=40,description='含时区的ISO8601截止时间；null保留原单期限')

class OrderManagement(BaseModel):
    order_key:str=Field(min_length=24,max_length=24,pattern='^[0-9a-f]{24}$',description='pending_orders中的订单摘要标识')
    action:Literal['keep','cancel','replace']
    replacement:Optional[ReplacementOrder]=Field(default=None,description='replace时填写需修改的参数；null字段保留原值，方向沿用原单')
    next_orders:list[SuggestedOrder]=Field(default_factory=list,max_length=2,description='cancel为换单时记录拟换完整方案，仅供撤后新分析重验，不直接提交；纯撤单填[]')
    reason:str=Field(max_length=500)

class BuyReviewZone(BaseModel):
    floor_cny:float=Field(gt=0,allow_inf_nan=False,description='回调或突破后回踩区间下缘，跌穿则放弃本路径')
    weak_target_cny:float=Field(gt=0,allow_inf_nan=False,description='本路径较弱反弹目标价')
    risk_exit_cny:float=Field(gt=0,allow_inf_nan=False,description='本路径新增仓的退出测算价')
    basis:str=Field(min_length=1,max_length=180,description='引用本行哪段近期报价作为区间与目标依据')

class BuyReview(BaseModel):
    grams:Optional[float]=Field(default=None,gt=0,allow_inf_nan=False,description='具体待复评候选量；纯观察填null，到价再定量')
    recovery_price_cny:float=Field(gt=0,allow_inf_nan=False,description='本银行买价回收后须守住的价位')
    hold_minutes:int=Field(ge=1,le=60,description='用至少两笔有时间的有效本行买价核对，本轮有效期内可观察的分钟数')
    max_buy_price_cny:float=Field(gt=0,allow_inf_nan=False,description='复评时可接受的最高本行买价，按费后空间和失守风险选择')
    zone:Optional[BuyReviewZone]=None

class PriceReviewCondition(BaseModel):
    condition:Literal['at_or_above','at_or_below']
    price_cny:float=Field(gt=0,allow_inf_nan=False)
    quote_side:Literal['sell','buy']='sell'
    order_key:Optional[str]=Field(default=None,min_length=24,max_length=24,pattern='^[0-9a-f]{24}$',description='只针对某挂单复评时填写；null为账户级条件')
    buy_review:Optional[BuyReview]=Field(default=None,description='达到价位后可考虑买入时填写，仅限账户级买价复评；卖出、风控或只观察填null')
    reason:str=Field(max_length=500)

class DownsideScenario(BaseModel):
    price_cny:float=Field(gt=0,allow_inf_nan=False,description='自主选择有依据的下跌候选价，元/克；仅为情景，不等于下单')
    price_role:Literal['stress_test','thesis_invalidation','risk_limit','entry_reference']
    basis:str=Field(min_length=1,max_length=160,description='来源及该价格为何属于此用途；失效说明哪个假设被推翻，风险限制说明自选损失及理由')
    buy_case:str=Field(min_length=1,max_length=120,description='下跌到此价加仓的价值或不合适原因，不套用现价拒买理由')
    hold_case:str=Field(min_length=1,max_length=120,description='维持现仓的收益与风险取舍')
    sell_case:str=Field(min_length=1,max_length=120,description='继续减仓/退出的必要性或不合适原因，考虑当前已低/高仓位')
    preferred_action:Literal['buy','hold','sell','reassess']

class ImmediateBuyCase(BaseModel):
    base_target_cny: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    weak_target_cny:float=Field(gt=0,allow_inf_nan=False,description='弱反弹情景的本行卖价，可低于回本价')
    risk_exit_cny:float=Field(gt=0,allow_inf_nan=False,description='这批新增仓退出测算使用的本行卖价')

class LiveAdvice(BaseModel):
    action:Literal['buy','sell','hold','wait']
    trade_horizon:Optional[str]=Field(default=None,strict=True,pattern=TRADE_HORIZON_PATTERN,description='自行选择正整数加单位。m为分钟、h为小时、d为交易日。即时买入必填，缺乏可用判断时填null。与建议有效期独立。')
    grams:Optional[float]=Field(default=None,ge=0,allow_inf_nan=False)
    price_condition:Literal['at_or_above','at_or_below','reference','none']='none'
    price_cny:Optional[float]=Field(default=None,gt=0,allow_inf_nan=False)
    entry_trigger_key:Optional[str]=Field(default=None,min_length=1,max_length=64,description='加仓所依赖的复评 condition_key，独立判断填 null')
    immediate_buy_case:Optional[ImmediateBuyCase]=Field(default=None,description='即时buy必填；其余填null。价位依据写入reassessment')
    entry_band:Optional[EntryBand]=Field(default=None,description='即时buy的授权买入区间和最低费后空间；其余填null')
    valid_for_minutes:Optional[int]=Field(default=None,ge=1,strict=True,description='通常填null，表示不按固定时间到期。仅有明确时间边界时填写距发布的正整数分钟数。')
    reason:str=Field(max_length=1600,description='用每克费后空间与整仓影响解释选量及多买一档的取舍，留现说明理由。省略余额、委托参数和价位推导。')
    risk_note:str=Field(max_length=800,description='一句说明会改变本轮建议的风险')
    reassessment:Optional[AdviceReassessment]=None
    position_path:Optional[PositionPath]=Field(default=None,description='新分析填写建仓与退出的关联；无有效账户时null，复用下跌情景，不重复算式')
    downside_scenarios:list[DownsideScenario]=Field(default_factory=list,max_length=2,description='独立比较候选下跌价的加仓/持有/退出；无可支持价位填[]并在reason说明，禁止凑单')
    exit_cases:Optional[ExitCases]=Field(default=None,description='有可比较的现仓兑现机会时，给部分兑现克重、上涨延续和利润回吐价；无可靠情景填null')
    limit_buy_reviews:list[LimitBuyReview]=Field(default_factory=list,max_length=2,description='新版独立评估低位提前买入方案；无可靠候选也说明具体缺口，未知参数null，不强制买入')
    suggested_orders:list[SuggestedOrder]=Field(default_factory=list,max_length=2,description='本轮适合提前设置的条件单建议；互相独立、同时预留资金和克数。无合适机会填[]，不表示已挂单')
    order_management:list[OrderManagement]=Field(default_factory=list,max_length=5,description='对输入可见的已有挂单逐单给keep/cancel/replace建议，cancel须引用确切的order_key')
    review_conditions:list[PriceReviewCondition]=Field(default_factory=list,max_length=4,description='用本银行报价触发AI复评；区间买入观察由程序另计时，其他条件沿用建议期限')

class LiveAdviceSet(BaseModel):
    zheshang:Optional[LiveAdvice]=None
    minsheng:Optional[LiveAdvice]=None


class DailyImmediateBuyCase(ImmediateBuyCase):
    base_target_cny: float = Field(gt=0, allow_inf_nan=False, description='从日线基准路径推导的本行卖价，用于核算入场费后空间')


class DailyLiveAdvice(LiveAdvice):
    trade_horizon:Optional[str]=Field(default=None,strict=True,pattern=DAILY_TRADE_HORIZON_PATTERN,
        description='以交易日为单位自选预期兑现周期，填写正整数加d。新增买入需要日线依据。无足够依据填null。风险可盘中复评。')
    reassessment:AdviceReassessment=Field(description='给出独立的日线预判与推导，观望也必填。')
    immediate_buy_case: Optional[DailyImmediateBuyCase] = Field(default=None, description='即时买入填基准目标、弱反弹价和退出价')


class DailyLiveAdviceSet(LiveAdviceSet):
    zheshang:Optional[DailyLiveAdvice]=None
    minsheng:Optional[DailyLiveAdvice]=None


ACCOUNT_HORIZON = "按日线制定波段策略，自选交易日数，机会少时可长期等待，风控可盘中执行。"

ACCOUNT_INPUT_RULES="""- 核对各户报价、持仓、卖费、挂单和风险预算。cash_after_buy_orders_cny已扣待买，勿重复扣款或拼接异步余额与持仓。按trade_lifecycle核对起点、周期、等待与成交。
- query_market_history自选范围：已完成的黄金9999日K推演波段，浙商当天分时核对执行；当前成交用本行双边价与费率。"""

ACCOUNT_ENTRY_MANUAL = (
    "participate账户若日线逻辑成立、基准费后为正、退出明确且整仓损失可控，默认建议现价买入；"
    "现价不划算而低位方案成立时，建议提前挂限价单。"
)
ACCOUNT_ENTRY_DESKTOP = (
    "participate账户日线逻辑成立、基准费后为正、退出及整仓风险可控即可参与，不必等趋势完全确认。"
    "现价有优势给即时买入，浅回调更优给限价，依赖信号才给复评。"
)
ACCOUNT_EXIT_MANUAL = "失效时明确人工减仓、退出或复评。"
ACCOUNT_EXIT_DESKTOP = "失效价和减仓克重明确时提前挂止损单。同一批克重的止盈、止损均明确时优先用组合单。仍需信号时给复评，已越过触发价时按新价复评。"

_ACCOUNT_STRATEGY_RULES="""1. 先处理失守、现仓与旧单。风险合计现仓、待单、新仓及跳空，预算仅作上限。比较剩余现金再投与等待的机会成本，给下笔克重及触发条件或留现理由，不强求用满。
2. 用日K、波动和驱动独立推导目标、交易日数与失效，观望也写price_basis。黄金9999目标同值视为浙商情景卖价，可推演采样外目标。沿用原起点，延长须有新依据。
3. 同一基准、弱反弹、失效情景下比较不增、小增、大增的增量费后得失。现仓贡献与新增成本分开。按机会和整仓损失定量，先独立选目标总仓位再拆单，已有小仓、历史克重和旧单不作上限。重入重估目标和价量，补查旧数据不单独支持追高或加量。
4. {entry_rule}优势充分时首笔、重入均可大仓。balanced均衡比较，wait在分歧时偏等待。加仓说明新增优势，弱反弹不回本不单独否决入场。
5. 防踏空比较浅回调、突破延续和趋势回踩。错过低位后核清旧单，按新支撑独立评估新增仓失效价，空间和风险支持时可提价、加量。仍等深跌须给上行复评点及理由。观望说明反证和错过空间。
6. 以当前净卖出价值比较续持、部分与全部兑现。假设转弱或目标下调时重选退出价与克重。到价可兑现给限价卖单。{exit_rule}"""

ACCOUNT_STRATEGY_RULES = _ACCOUNT_STRATEGY_RULES.format(entry_rule=ACCOUNT_ENTRY_MANUAL, exit_rule=ACCOUNT_EXIT_MANUAL)
DESKTOP_ACCOUNT_STRATEGY_RULES = _ACCOUNT_STRATEGY_RULES.format(entry_rule=ACCOUNT_ENTRY_DESKTOP, exit_rule=ACCOUNT_EXIT_DESKTOP)

ACCOUNT_OUTPUT_RULES="""- 只给启用账户提供建议。无输入填null，数据过期填wait。trade_horizon用交易日数；无交易路径填null，仍给市场预判。
- 即时buy填写immediate_buy_case及entry_band。用区间上限核算费用、预算和风险，price_condition填none、price_cny填null。
- 可提前挂买时用基准目标填写limit_buy_reviews及匹配的suggested_orders。上涨或回调复评条件填review_conditions，超原买价上限按新双边重估。
- valid_for_minutes通常填null。目标、周期、规模变化在change_summary说明新增依据；退出取舍落实到订单或复评条件，留单说明为何更优。保护边界或假设失效可当天退出。"""

DESKTOP_ORDER_OUTPUT_RULES = f"""- suggested_orders用于自动挂单，expires_at按京东1日；同批主动作hold或wait。支持{'、'.join(ORDER_LABELS)}，按价格和克重执行。
- 每户待成交最多{MAX_PENDING_CONDITIONAL_ORDERS}笔，满额优先保留必要保护。组合/部分成交各占一笔，组合两腿均占触发价，新旧单不得同价或重复占用现金、克重。
- limit_buy低于本行买价，匹配limit_buy_reviews的recommend价、量、截止及日线周期。limit_sell/take_profit高于卖价，stop_loss低于卖价，三者loss_price_cny=null。
- take_profit_stop_loss须止损＜卖价＜止盈，loss_price_cny填止损，任一腿只卖同一份grams；止损引用同价且选sell的失效/风控情景。不同仓位退出价用exit_layers分配，未成交新增不算已有保护。
- 每轮独立重估；收益、风险或仓位实质改善才撤换，噪声和显示精度差异不换单。换单用cancel引用确切order_key并填next_orders，不用replace；撤成刷新后由新分析重验，改价、量或退出范围在change_summary说明新依据。纯撤单next_orders=[]。即时买卖不自动执行。"""

PROMPT="\n" + "\n".join(("真实账户规则（live_readonly_accounts）", ACCOUNT_HORIZON,
                         ACCOUNT_INPUT_RULES, ACCOUNT_STRATEGY_RULES, ACCOUNT_OUTPUT_RULES))


def prompt_for(context):
    return PROMPT if context.get('live_readonly_accounts') else ''



def validate_order_plan(value,source,now,minimum=None,*,downside=False,entry=False,path=False):
    """Shared pure validation for publication and bounded model correction."""
    from .jd_live_conditions import validate_structure
    from .jd_live_risk import validate_downside
    from .jd_live_entry import validate as validate_entry
    from .jd_live_path import validate as validate_path
    return [*validate_structure(value,source,now,minimum_buy_grams=minimum),
            *validate_proposals(value,source,now),
            *validate_downside(value,source,require=downside),
            *validate_entry(value,source,now,require=entry),
            *minimum_buy_checks(value,minimum),
            *validate_path(value,source,now,require=path)]


def save(conn,analyst,view_id,advice,inputs,now=None,invalidation_note=None,entry_warnings=None,entry_routes=None,
         submitted_price_events=(),bank_price_guards=None,*,require_buy_payoff=False,require_trade_horizon=False,
         require_entry_band=False, require_daily_horizon=False,order_repairs=None):
    if not inputs:return
    now=now or datetime.now(timezone.utc)
    from .jd_live_readonly import enabled_banks,buy_minimums,effective_buy_minimum
    enabled=set(enabled_banks(conn))
    minimums=buy_minimums(conn)
    for bank,raw in advice.items():
        if bank not in enabled:continue
        source=(inputs.get('accounts') or {}).get(bank)
        if raw is None or not source or not source.get('revision'):continue
        minimum=effective_buy_minimum(minimums.get(bank),source.get('minimum_buy_grams'))
        strict_downside='downside_scenarios' in raw
        strict_entry='limit_buy_reviews' in raw
        strict_path='position_path' in raw
        value=LiveAdvice.model_validate(raw).model_dump();warnings=[]
        if value['trade_horizon'] is None:
            value.pop('trade_horizon')
            if require_trade_horizon and not require_daily_horizon and value['action']=='buy':
                warnings.append('即时买入缺少交易依据期限，需按所选周期复评')
        if value['action']=='buy' and (require_buy_payoff or value['immediate_buy_case'] is not None):
            value['requires_buy_payoff']=True
        else:
            value.pop('immediate_buy_case')
        if band_warning := validate_entry_band(value,source,require_entry_band):
            warnings.append(band_warning)
        for condition in value['review_conditions']:
            review=condition.get('buy_review')
            if review and review.get('zone') is None:
                review.pop('zone',None)
        if inputs.get('text_contract')=='complete_sentences_v1':
            from .jd_live_text import incomplete_fields
            fields=incomplete_fields(value)
            if fields:warnings.append('分析文字未完整结束，需复核：'+'、'.join(fields))
        if invalidation_note:warnings.append(invalidation_note)
        if bank_guard := (bank_price_guards or {}).get(bank):
            warnings.append(bank_guard['reason'])
        value['risk_profile']={**(inputs.get('risk_profile') or {}),'risk_budget_cny':(source.get('account_risk') or {}).get('risk_budget_cny')}
        value['input_account_risk']=source.get('account_risk')
        value['input_position_pct']=source.get('position_pct')
        value['input_quote_status']=(source.get('quote') or {}).get('status')
        value['input_sell_fee_rate']=source.get('sell_fee_rate')
        value['input_minimum_buy_grams']=minimum
        value['input_quote_at']=(source.get('quote') or {}).get('quoted_at')
        from .jd_live_feedback import price
        value['input_quote_cny']=price((source.get('quote') or {}).get('sell_price_cny')) if value['input_quote_status']=='fresh' else None
        value['input_buy_quote_cny']=price((source.get('quote') or {}).get('buy_price_cny')) if value['input_quote_status']=='fresh' else None
        previous=next((v for v in source.get('previous_advice',[]) if v.get('analyst')==analyst),{})
        if previous.get('strategy_review') is not None:value['input_strategy_review']=previous['strategy_review']
        from .participation_review import bank_cash,pending_buy_exposure
        value['input_participation_cash_cny']=bank_cash(source)
        value['input_pending_buy_exposure']=pending_buy_exposure(source)
        input_orders=source.get('pending_orders') or {}
        value['input_data_status']={'account':source.get('status'),'orders':input_orders.get('status'),
            'orders_complete':input_orders.get('source_complete',input_orders.get('complete')),
            'orders_at':(source.get('component_times') or {}).get('pending_orders')}
        value['schema_version']=6 if strict_path else 5 if strict_entry else 4 if strict_downside else 3 if value.get('reassessment') is not None or value.get('suggested_orders') else 2
        value['input_state']={k:source.get(k) for k in ('total_grams','cash_cny','pending_order_count','recent_trade')}
        if source.get('status')!='fresh':warnings.append('输入账户数据不可用或过期')
        if value['action']=='sell' and (value['grams'] is None or value['grams']<=0 or value['grams']>(source.get('sellable_grams') or 0)+1e-8):warnings.append('卖出数量未填写或超过可卖克数')
        if value['action']=='buy':
            if source.get('cash_cny') is None:warnings.append('可用资金未知，执行前需确认预算')
            elif source['cash_cny']<=0:warnings.append('当前确认现金为0，买入需先明确资金来源或卖出后再评估')
            elif value['grams'] and value['price_cny'] and value['grams']*value['price_cny']>source['cash_cny']+1e-8:warnings.append('建议数量按参考价估算超过本账户可用资金')
            elif ((free_cash:=value.get('input_participation_cash_cny')) is not None and value['grams']):
                from .jd_live_risk import immediate_entry_price
                entry = immediate_entry_price(value)
                if entry and value['grams']*entry>free_cash+1e-8:
                    warnings.append('新增买入与待成交买单的预算合计超过本户可用资金')
        if value['action'] in ('buy','sell') and value['price_condition']!='none' and value['price_cny'] is None:warnings.append('价格条件缺少价格')
        warnings.extend(validate_order_plan(value,source,now,minimum,downside=strict_downside,
                                            entry=strict_entry,path=strict_path))
        from .jd_live_risk import annotate,buy_sizing,protection_state
        if value.get('requires_buy_payoff'):
            from .jd_live_buy_guard import buy_payoff_warning
            cap = (value.get('entry_band') or {}).get('upper_buy_cny')
            if payoff_warning:=buy_payoff_warning(value,source,entry_cap=cap):
                warnings.append(payoff_warning)
        annotate(value,source)
        if exit_result := exit_comparison(source,value.pop('exit_cases',None)):
            value['exit_comparison']=exit_result
        value['input_protection']=protection_state(source)
        value['checks']=warnings
        if require_daily_horizon and not (value.get('trade_horizon') or '').endswith('d'):
            from .jd_live_buy_guard import block_entries
            block_entries(value,'新增买入缺少以交易日计的日线依据，需复评')
        warning = (entry_warnings or {}).get(bank)
        routes=(entry_routes or {}).get(bank,[])
        basis=value.get('entry_trigger_key')
        if basis and not any(r['condition_key']==basis for r in routes):
            from .jd_live_buy_guard import explicit_price_basis
            if touch:=explicit_price_basis(conn,analyst,bank,source,submitted_price_events,basis,now):
                routes=[*routes,touch]
                warning=None
        if routes or basis:
            from .jd_live_buy_guard import publication_entry_basis
            selected, basis_warning = publication_entry_basis(conn, bank, value, routes, now)
            warning = warning or basis_warning
            if not warning:
                value['entry_trigger_routes'] = selected
        if warning:
            from .jd_live_buy_guard import block_entries
            block_entries(value,warning,include_reviews=bank in (entry_warnings or {}))
        if require_entry_band:
            from .jd_live_entry_band import publication_check
            value['publication_entry']=publication_check(conn,bank,value,source,now)
        # Include only orders that passed the final daily-horizon and entry checks.
        if value.get('position_path') is not None:
            from .jd_live_path import coverage
            value['position_path']['coverage'] = coverage(value,source,now)
        value['buy_sizing_at_input']=buy_sizing(value)
        from .jd_live_buy_watch import set_watch
        if not bank_guard:
            set_watch(conn,bank,analyst,value,source,now,minimum,include_sampled_breakouts=not require_daily_horizon)
        value['validation_version']=1
        if (order_repairs or {}).get(bank):value['order_repair']=order_repairs[bank]
        duration = value['valid_for_minutes']
        expires_at = (now + timedelta(minutes=duration)).isoformat() if duration is not None else None
        cursor=conn.execute('INSERT OR IGNORE INTO jd_live_advice(bank,analyst,view_id,created_at,expires_at,snapshot_revision,advice_json) VALUES(?,?,?,?,?,?,?)',
            (bank,analyst,view_id,now.isoformat(),expires_at,source['revision'],json.dumps(value,ensure_ascii=False)))
        if cursor.rowcount:
            from .jd_replacement_intents import register, review
            review(conn,bank,analyst,cursor.lastrowid,value,source,now.isoformat())
            register(conn,bank,analyst,cursor.lastrowid,value,now.isoformat())
            conn.execute('UPDATE jd_live_advice SET advice_json=? WHERE id=?',(json.dumps(value,ensure_ascii=False),cursor.lastrowid))


def notification_events(conn,analyst,view_id,*,now=None,selected_bank=None,include_recorded=False):
    """Route advice through the existing dispatcher; wording never implies an executed bank trade."""
    if not view_id:return []
    from .jd_live_readonly import accounts
    events=[]
    current_time=now or datetime.now(timezone.utc)
    for account in accounts(conn,now,selected_bank=selected_bank):
        row=conn.execute('SELECT id,advice_json,snapshot_revision,expires_at FROM jd_live_advice WHERE bank=? AND analyst=? AND view_id=?',
                         (account['bank'],analyst,view_id)).fetchone()
        if not row:continue
        current=next((a for a in account['advice'] if a['id']==row[0]),None)
        if not current:continue
        raw_value=json.loads(row[1]);value=live_notification_parts(current,account,current_time)
        deferred=value is None and retest_buy_waiting(current)
        if deferred:value=notification_parts(raw_value)
        if value is None:continue
        if value.get('notification_partial') and value['action'] in ('hold','wait') and not value['suggested_orders'] and not any(o['action'] in ('cancel','replace') for o in value['order_management']):continue
        from .jd_live_notice_rules import reasons
        notice_reasons=reasons(conn,analyst,account['bank'],row[0],current['created_at'],raw_value)
        previous=conn.execute("""SELECT a.advice_json,a.snapshot_revision,a.created_at,json_extract(o.event_json,'$.live_buy_deferred')
            FROM jd_live_advice a LEFT JOIN notification_outbox o ON o.event_key='live-advice:'||a.id
            WHERE a.bank=? AND a.analyst=? AND a.id<? ORDER BY a.id DESC LIMIT 1""",
                              (account['bank'],analyst,row[0])).fetchone()
        raw_old=json.loads(previous[0]) if previous else None
        old=notification_parts(raw_old) if raw_old else None
        from .jd_live_semantics import plan_terms,same_plan
        last_notice=conn.execute("""SELECT a.advice_json,a.snapshot_revision FROM jd_live_advice a
            JOIN alerts n ON n.key='live-advice:'||a.id LEFT JOIN notification_outbox o ON o.event_key=n.key
            WHERE a.bank=? AND a.analyst=? AND a.id<? AND COALESCE(json_extract(o.event_json,'$.live_buy_deferred'),0)=0
            ORDER BY a.id DESC LIMIT 1""",(account['bank'],analyst,row[0])).fetchone()
        previous_deferred=previous and previous[3]
        anchor=notification_parts(json.loads(last_notice[0])) if last_notice else (None if previous_deferred else old)
        anchor_revision=last_notice[1] if last_notice else previous[1] if previous else None
        validation_recovered=bool(raw_old and raw_old.get('checks') and not raw_old.get('validation_version') and raw_value.get('validation_version'))
        orders_changed=management_signature(old)!=management_signature(value)
        from .jd_live_entry import signature as entry_signature
        proposed_changed=proposal_signature(old)!=proposal_signature(value) or entry_signature(old)!=entry_signature(value)
        from .jd_live_conditions import stamp
        from .jd_live_orders import proposal_progress
        old_drafts=[p for p in (old or {}).get('suggested_orders',[]) if proposal_progress(p,previous[2],account['order_history'],old.get('valid_for_minutes',240))['status']=='not_observed']
        renewed=bool(value.get('suggested_orders')) and any(stamp(p.get('expires_at')) and stamp(p['expires_at'])<=current_time for p in old_drafts)
        proposal_notice=(proposed_changed or renewed) and bool(old_drafts or value.get('suggested_orders'))
        manual_order_action=any(o['action'] in ('cancel','replace') for v in (old,value) if v for o in v.get('order_management',[]))
        order_notice=manual_order_action and (orders_changed or (previous and previous[1]!=row[2]))
        if not notice_reasons and old and same_plan(plan_terms(anchor),plan_terms(value)) and not orders_changed and not proposal_notice and not validation_recovered and anchor_revision==row[2]:continue
        if not notice_reasons and not order_notice and not proposal_notice and value['action'] in ('hold','wait') and (not old or old.get('action') not in ('buy','sell')):continue
        key=f'live-advice:{row[0]}'
        if not include_recorded and conn.execute('SELECT 1 FROM alerts WHERE key=? LIMIT 1',(key,)).fetchone():continue
        action={'buy':'买入建议','sell':'卖出建议','hold':'持有','wait':'观望'}[value['action']]
        if order_notice:
            actionable=[o for o in value.get('order_management',[]) if o['action'] in ('cancel','replace')]
            action=({'cancel':'撤单建议','replace':'改单建议'}[actionable[0]['action']] if len(actionable)==1 else '挂单处理建议' if actionable else '挂单处理建议更新')
        elif proposal_notice:
            action='条件单建议' if value.get('suggested_orders') else '条件单方案更新'
        elif notice_reasons and value['action'] in ('hold','wait'):
            if 'position_changed' in notice_reasons:
                action='仓位变化复评'
            elif 'two_hour_update' in notice_reasons:
                action='定期复评'
            else:
                action='当日首次评估'
        if value['action'] in ('buy','sell') and (order_notice or proposal_notice):
            action={'buy':'买入建议','sell':'卖出建议'}[value['action']]+'＋'+action
        if value['action'] in ('hold','wait') and action not in ('持有','观望') and not value.get('immediate_buy_paused'):
            action={'hold':'持有','wait':'观望'}[value['action']]+'·'+action
        from .jd_live_notice import body as notification_body
        if deferred:
            action='买入提醒待确认'
            body=(current.get('entry_pause_reason') or '当前报价已涨出本轮分析的回踩区') + '。建议恢复可执行后会发送买入提醒。'
        else:
            body=notification_body(account,current,value,notice_reasons,proposal_notice and not value.get('suggested_orders')
                                   and not value.get('immediate_buy_paused'))
        events.append({'key':key,'live_advice_id':row[0],'notification_reasons':notice_reasons,'notification_topic':f"{analyst}:live_{account['bank']}",
                       'title':f"💡{analyst.title()}账户建议｜{account['name'].removesuffix('积存金')}｜{action}",'body':body,
                       **({'live_buy_paused': True} if value.get('immediate_buy_paused') else {}),
                       **({'live_buy_deferred': True} if deferred else {})})
    return events


def resumed_buy_notice(conn, advice_id, now):
    """Send the buy portion once when an earlier delivered notice only contained protection."""
    from .jd_live_notice import body
    from .jd_live_readonly import accounts
    row = conn.execute("""SELECT a.bank,a.analyst,n.expires_at FROM notification_outbox n
        JOIN jd_live_advice a ON a.id=? WHERE n.event_key='live-advice:'||a.id AND n.status='accepted'
        AND json_extract(n.event_json,'$.live_buy_paused')=1 AND julianday(n.expires_at)>julianday(?)""",
                       (advice_id, now.isoformat())).fetchone()
    if not row:
        return None
    bank, model, expires_at = row
    account = next(iter(accounts(conn,now,selected_bank=bank)),{})
    advice = next((v for v in account.get('advice',[]) if v['id']==advice_id),None)
    if (not advice or advice['action']!='buy' or advice.get('action_status')!='current'
            or (advice.get('position_path') or {}).get('state')=='boundary_reached'
            or not (value := notification_parts(advice))):
        return None
    value.update(immediate_buy_resumed=True, notification_partial=True, suggested_orders=[], order_management=[], review_conditions=[])
    return {'key':f'live-advice:{advice_id}:buy-resumed','live_advice_id':advice_id,'live_buy_resumed':True,
            'entry_expires_at':expires_at,'notification_topic':f'{model}:live_{bank}',
            'title':f"💡{model.title()}账户建议｜{account['name'].removesuffix('积存金')}｜买入条件恢复",
            'body':body(account,advice,value)}


def resumed_buy_notices(conn, now):
    rows = conn.execute("""SELECT json_extract(n.event_json,'$.live_advice_id') FROM notification_outbox n
        WHERE n.status='accepted' AND n.event_key LIKE 'live-advice:%' AND julianday(n.expires_at)>julianday(?)
        AND json_extract(n.event_json,'$.live_buy_paused')=1 AND NOT EXISTS (
            SELECT 1 FROM alerts WHERE key='live-advice:'||json_extract(n.event_json,'$.live_advice_id')||':buy-resumed')""",
                        (now.isoformat(),)).fetchall()
    return [event for advice_id, in rows if (event:=resumed_buy_notice(conn,advice_id,now))]
