"""Validate ownership and quantity of independently planned holding/entry exits."""
from collections import defaultdict
from typing import Literal
from pydantic import BaseModel, Field
from .jd_live_conditions import stamp
from .trade_costs import number

EPS = 0.00001
TAIL_LIMIT = 0.001
STOP_KINDS = ('stop_loss', 'take_profit_stop_loss')


class ExitLayer(BaseModel):
    scope: Literal['existing','new']
    grams: float = Field(gt=0,allow_inf_nan=False)
    boundary_scenario_index: int = Field(ge=0,le=1,strict=True)


def _planned_stop(order, management, grams, now):
    """Use an equal-size successor only for allocation, never for live coverage."""
    if order.get('status') not in ('pending', 'partially_filled'):
        return order
    item = management.get(order.get('order_key'))
    expiry = stamp(order.get('expires_at'))
    if not item or item.get('checks') or not expiry or expiry <= now:
        return None
    if item['action'] == 'keep':
        return order
    successors = item.get('next_orders') or []
    if (item['action'] == 'cancel' and len(successors) == 1
            and successors[0]['kind'] in STOP_KINDS and grams is not None
            and abs(successors[0]['grams'] - grams) <= EPS):
        return successors[0]
    return None


def validate(value, source, protections, now):
    """Resolve planned layers and identify kept buys with a separate exit plan."""
    path = value['position_path']
    path.pop('unallocated_existing_grams', None)
    layers = path.get('exit_layers') or []
    if not layers: return [], [], set()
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
    drafts = [o for o in value.get('suggested_orders', []) if o['kind'] == 'limit_buy']
    added += sum(order['grams'] for order in drafts)
    # Entry validation links only a unique, verified keep for the unfilled quantity.
    retained = {}
    for review in value.get('limit_buy_reviews', []):
        key = review.get('retained_order_key')
        if not key or review.get('checks') or review['decision'] != 'recommend':
            continue
        if key in retained:
            checks.append('同一保留买单不能重复分配新增仓')
            continue
        retained[key] = review
        added += review['grams']
    tail = round(held - totals['existing'], 8) if held is not None else None
    if tail is not None and totals['existing'] > 0 and 0 < tail < TAIL_LIMIT:
        path['unallocated_existing_grams'] = tail
    elif tail != 0:
        checks.append('现仓退出分层的克重合计须等于已知持仓')
    if abs(totals['new']-added) > EPS:
        checks.append('新增退出分层须匹配本轮买入及核实保留的待买克重')
    protected = defaultdict(float)
    from .jd_live_path import remaining
    management = {item['order_key']: item for item in value.get('order_management', [])}
    plan_complete = True
    for order in protections:
        grams = remaining(order) if order.get('status') in ('pending','partially_filled') else number(order.get('grams'))
        planned = _planned_stop(order, management, grams, now)
        if planned is None:
            plan_complete = False
            planned = order
        level = planned.get('price_cny' if planned['kind']=='stop_loss' else 'loss_price_cny')
        if grams is None: checks.append('分层保护剩余克重未知')
        else: protected[level] += grams
    for level, grams in protected.items():
        if grams > allocation[('existing',level)] + EPS:
            checks.append('已有或拟挂保护的价位和克重未归属相应现仓分层')
    expected = defaultdict(float)
    from .jd_live_entry import same_order
    for review in retained.values():
        expected[review['risk_exit_cny']] += review['grams']
    for review in value.get('limit_buy_reviews',[]):
        if review.get('decision') == 'recommend' and any(same_order(review, o) for o in drafts):
            expected[review.get('risk_exit_cny')] += review['grams']
    if value['action']=='buy' and (case := value.get('immediate_buy_case')):
        expected[case.get('risk_exit_cny')] += number(value.get('grams')) or 0
    for level, grams in expected.items():
        if level is None or grams > allocation[('new',level)] + EPS:
            checks.append('新增仓测算退出价及克重须与新增分层一致')
    independent = set()
    boundary = path.get('boundary_price_cny')
    if (not checks and plan_complete and path['exit_scope'] == 'tranche' and boundary and totals['existing'] > 0
            and abs(protected[boundary] - totals['existing']) <= EPS
            and value['action'] in ('hold', 'wait') and not drafts):
        independent = {key for key, review in retained.items()
                       if review['risk_exit_cny'] < review['entry_price_cny'] < boundary}
    return resolved, list(dict.fromkeys(checks)), independent


def active_boundary(path):
    levels = [number(path.get('boundary_price_cny')), *(number(l.get('price_cny')) for l in path.get('layer_boundaries',[]))]
    return max((v for v in levels if v is not None),default=None)
