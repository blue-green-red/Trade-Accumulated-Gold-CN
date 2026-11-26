"""A model-authorized price interval and fee floor for immediate manual buys."""
from pydantic import BaseModel, Field

from .trade_costs import immediate_buy_unit_payoff, number


class EntryBand(BaseModel):
    lower_buy_cny: float = Field(gt=0, allow_inf_nan=False, description="最低允许买价，跌破表示入场假设需重评")
    upper_buy_cny: float = Field(gt=0, allow_inf_nan=False, description="仍愿执行该克重的最高买价，允许有依据的报价缓冲")
    min_net_cny_per_gram: float = Field(gt=0, allow_inf_nan=False, description="基准目标在买价上限处扣费后须保留的每克净收益")


def validate_entry_band(advice, account, required):
    band = advice.get('entry_band')
    if advice['action'] != 'buy':
        advice.pop('entry_band', None)
        return None
    if band is None:
        advice.pop('entry_band', None)
        return '即时买入缺少授权买价区间及最低费后空间' if required else None

    lower, upper = band['lower_buy_cny'], band['upper_buy_cny']
    case = advice.get('immediate_buy_case') or {}
    exit_price = number(case.get('risk_exit_cny'))
    if exit_price is None or not exit_price < lower < upper:
        return '买入区间必须有有效上下限，并且下限高于该批退出价'
    condition = advice['price_condition']
    if condition not in ('none', 'reference') and (condition != 'at_or_below' or advice['price_cny'] != upper):
        return '原价格条件与买入区间上限冲突，请按同一入场区间复评'
    payoff = immediate_buy_unit_payoff(upper, case, account.get('sell_fee_rate'))
    if payoff is None or payoff['decision_target_net_cny_per_gram'] + 1e-8 < band['min_net_cny_per_gram']:
        return '买入上限按本行卖费结算后未达到模型要求的最低收益空间'
    advice.update(price_condition='at_or_below', price_cny=upper)
    quote = account.get('quote') or {}
    if quote.get('status') == 'fresh':
        status = entry_band_status(advice, quote.get('buy_price_cny'), quote.get('sell_price_cny'),
                                   account.get('sell_fee_rate'))
        if status != 'in_band':
            return '分析时的有效双边价不满足买入区间及费后空间，请按观察条件复评'
    return None


def entry_band_status(advice, buy, sell, fee):
    band = advice.get('entry_band')
    if not band:
        return 'no_band'
    buy, sell = number(buy), number(sell)
    case = advice.get('immediate_buy_case') or {}
    exit_price = number(case.get('risk_exit_cny'))
    payoff = immediate_buy_unit_payoff(buy, case, fee)
    if buy is None or sell is None or exit_price is None or payoff is None:
        return 'quote_unavailable'
    if min(buy, sell) <= exit_price:
        return 'exit_boundary'
    if buy < band['lower_buy_cny']:
        return 'below_band'
    if buy > band['upper_buy_cny']:
        return 'above_band'
    if payoff['decision_target_net_cny_per_gram'] + 1e-8 < band['min_net_cny_per_gram']:
        return 'fee_floor_not_met'
    return 'in_band'


def publication_check(conn, bank, advice, source, now):
    """Record what was knowable at publication, even when no notification was eligible."""
    from .jd_live_readonly import accounts
    from .jd_live_semantics import blocking_checks
    from .jd_live_buy_guard import current_entry_state

    status = 'strategy_wait' if advice['action'] in ('wait', 'hold') else 'outside_buy_scope'
    if source.get('status') != 'fresh' or (source.get('quote') or {}).get('status') != 'fresh':
        return {'status': 'input_data_unavailable'}
    if advice['action'] != 'buy':
        return {'status': status}
    if blocking_checks(advice):
        return {'status': 'advice_validation_failed'}
    account = next(iter(accounts(conn, now, selected_bank=bank, include_advice=False)), None)
    if not account or not account.get('connected') or account.get('revision') != source['revision']:
        return {'status': 'account_changed_or_unavailable'}
    quote = account.get('quote') or {}
    current = {**advice, 'lifecycle_status': 'current', 'action_status': 'current', 'checks': list(advice['checks'])}
    current_entry_state(conn, account, current, now)
    status = 'ready' if current['action_status'] == 'current' else current.get('entry_guard_status', 'review_required')
    return {'status': status, 'observed_at': quote.get('quoted_at'), 'buy_price_cny': quote.get('buy_price_cny'),
            'sell_price_cny': quote.get('sell_price_cny'), 'reason': current.get('entry_pause_reason')}
