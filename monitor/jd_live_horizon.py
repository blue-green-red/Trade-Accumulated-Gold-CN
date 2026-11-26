"""Trade thesis duration shared by advice, presentation, and replay."""
import re


TRADE_HORIZON_PATTERN = r'^[1-9][0-9]{0,8}[mhd]$'
DAILY_TRADE_HORIZON_PATTERN = r'^[1-9][0-9]{0,8}d$'
UNITS = {'m': ' 分钟', 'h': ' 小时', 'd': ' 个交易日'}


def trade_horizon_parts(value):
    if isinstance(value, str) and re.fullmatch(TRADE_HORIZON_PATTERN, value):
        return int(value[:-1]), value[-1]
    return None


def trade_horizon_label(value):
    if parts := trade_horizon_parts(value):
        amount, unit = parts
        return f'{amount}{UNITS[unit]}'
    return None
