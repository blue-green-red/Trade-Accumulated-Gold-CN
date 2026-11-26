"""Value profit taking and retention under identical bank price scenarios."""
from pydantic import BaseModel, Field

from .jd_live_risk import quote_price
from .trade_costs import number


class ExitCases(BaseModel):
    partial_sell_grams: float = Field(gt=0, allow_inf_nan=False, description='用于比较部分兑现的克重')
    continuation_sell_cny: float = Field(gt=0, allow_inf_nan=False, description='继续上涨情景的本行卖价')
    giveback_sell_cny: float = Field(gt=0, allow_inf_nan=False, description='回吐情景的本行卖价')


def exit_comparison(account, cases):
    if not cases:
        return None
    current = quote_price(account)
    fee = number(account.get('sell_fee_rate'))
    holding = number(account.get('total_grams'))
    sellable = number(account.get('sellable_grams'))
    if current is None or fee is None or not 0 <= fee < 1 or holding is None or holding <= 0:
        return {'status': 'valuation_unavailable'}
    upper, lower = cases['continuation_sell_cny'], cases['giveback_sell_cny']
    if not 0 < lower < current < upper:
        return {'status': 'scenarios_do_not_bracket_current_quote'}
    partial = cases['partial_sell_grams']
    candidates = {'hold': 0.}
    if sellable is not None and 0 < partial < holding and partial <= sellable:
        candidates['partial_sale'] = partial
    if sellable is not None and sellable >= holding:
        candidates['full_exit'] = holding
    current_net = holding * current * (1 - fee)
    alternatives = {}
    for name, sold in candidates.items():
        proceeds = sold * current * (1 - fee)
        remaining = holding - sold
        alternatives[name] = {
            'sold_grams': sold, 'remaining_grams': remaining, 'net_proceeds_cny': round(proceeds, 2),
            'continuation_net_change_cny': round(proceeds + remaining * upper * (1 - fee) - current_net, 2),
            'giveback_net_change_cny': round(proceeds + remaining * lower * (1 - fee) - current_net, 2),
        }
    return {'status': 'available' if len(alternatives) == 3 else 'limited_by_sellable_grams',
            'reference_sell_cny': current, 'continuation_sell_cny': upper, 'giveback_sell_cny': lower,
            'alternatives': alternatives}
