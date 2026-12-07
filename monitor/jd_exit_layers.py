"""Validate ownership and quantity of independently planned holding/entry exits."""
from collections import defaultdict
from typing import Literal
from pydantic import BaseModel, Field
from .trade_costs import number


class ExitLayer(BaseModel):
    scope: Literal['existing','new']
    grams: float = Field(gt=0,allow_inf_nan=False)
    boundary_scenario_index: int = Field(ge=0,le=1,strict=True)


def validate(value, source, protections):
    path = value['position_path']
    layers = path.get('exit_layers') or []
    if not layers: return [], []
    checks, resolved = [], []
    scenarios = value.get('downside_scenarios',[])
    totals = defaultdict(float)
    allocation = defaultdict(float)
    for layer in layers:
        index = layer['boundary_scenario_index']
        scenario = scenarios[index] if index < len(scenarios) else {}
        if (not scenario or scenario.get('checks') or scenario.get('price_role') not in ('risk_limit','thesis_invalidation')
                or scenario.get('preferred_action') != 'sell'):
            checks.append('分层退出须引用有效且选择卖出的失效或风控情景')
            continue
        scope, grams, price = layer['scope'], layer['grams'], scenario['price_cny']
        totals[scope] += grams
        allocation[(scope,price)] += grams
        resolved.append({'scope':scope,'grams':grams,'price_cny':price,'price_role':scenario['price_role']})
    held = number(source.get('total_grams'))
    added = (number(value.get('grams')) or 0) if value['action'] == 'buy' else 0
    added += sum(order['grams'] for order in value.get('suggested_orders',[]) if order['kind']=='limit_buy')
    if held is None or abs(totals['existing']-held) > 0.00001:
        checks.append('现仓退出分层的克重合计须等于已知持仓')
    if abs(totals['new']-added) > 0.00001:
        checks.append('新增退出分层的克重合计须等于本轮新增克重')
    protected = defaultdict(float)
    from .jd_live_path import remaining
    for order in protections:
        grams = remaining(order) if order.get('status') in ('pending','partially_filled') else number(order.get('grams'))
        level = order.get('price_cny' if order['kind']=='stop_loss' else 'loss_price_cny')
        if grams is None: checks.append('分层保护剩余克重未知')
        else: protected[level] += grams
    for level, grams in protected.items():
        if grams > allocation[('existing',level)] + 0.00001:
            checks.append('已有或拟挂保护的价位和克重未归属相应现仓分层')
    expected = defaultdict(float)
    for review in value.get('limit_buy_reviews',[]):
        if review.get('decision') == 'recommend' and review.get('grams'):
            if any(o['kind']=='limit_buy' and o['price_cny']==review.get('entry_price_cny') and o['grams']==review['grams'] for o in value.get('suggested_orders',[])):
                expected[review.get('risk_exit_cny')] += review['grams']
    if value['action']=='buy' and (case := value.get('immediate_buy_case')):
        expected[case.get('risk_exit_cny')] += number(value.get('grams')) or 0
    for level, grams in expected.items():
        if level is None or grams > allocation[('new',level)] + 0.00001:
            checks.append('新增仓测算退出价及克重须与新增分层一致')
    return resolved, list(dict.fromkeys(checks))


def active_boundary(path):
    levels = [number(path.get('boundary_price_cny')), *(number(l.get('price_cny')) for l in path.get('layer_boundaries',[]))]
    return max((v for v in levels if v is not None),default=None)
