"""Shared conditional-order capabilities for schema, planning and desktop execution."""
from typing import Literal, get_args

OrderKind = Literal['limit_buy', 'limit_sell', 'take_profit', 'stop_loss', 'take_profit_stop_loss']
ORDER_KINDS = get_args(OrderKind)
MONITOR_TYPES = {'take_profit': '止盈', 'stop_loss': '止损', 'take_profit_stop_loss': '止盈止损'}
ORDER_LABELS = {'limit_buy': '限价买入', 'limit_sell': '限价卖出',
                **{kind: label + '卖出' for kind, label in MONITOR_TYPES.items()}}
