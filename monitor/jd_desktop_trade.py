"""Read the scoped product home's explicit successful trade banner, never infer a fill."""
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
import re
from .config import BJ
from .jd_live_conditions import stamp


def parse_recent_trade(labels, bank, observed_at):
    now = stamp(observed_at)
    if now is None: return None
    now = now.astimezone(BJ)
    matches = []
    for index, label in enumerate(labels):
        title = re.fullmatch(r'(\d{2}-\d{2} \d{2}:\d{2}) 条件单(买入|卖出)',label)
        if not title or index+2 >= len(labels) or labels[index+2] != '成功': continue
        amount = re.fullmatch(r'[¥￥]([0-9,]+(?:\.[0-9]+)?)\s*[(（]([0-9]+(?:\.[0-9]+)?)g[)）]',labels[index+1])
        if not amount: continue
        try:
            at = datetime.strptime(f'{now.year}-{title[1]}','%Y-%m-%d %H:%M').replace(tzinfo=now.tzinfo)
            if at > now+timedelta(minutes=2): at = at.replace(year=at.year-1)
            value, grams = float(amount[1].replace(',','')), float(amount[2])
            if not isfinite(value) or not isfinite(grams) or value <= 0 or grams <= 0: continue
        except (ValueError,OverflowError): continue
        action = 'buy' if title[2] == '买入' else 'sell'
        identity = f'{bank}:{at.isoformat()}:{action}:{grams}:{value}'
        matches.append({'trade_id':sha256(identity.encode()).hexdigest()[:24], 'action':action,'status':'filled',
                        'grams':grams,'executed_at':at.isoformat(),'time_precision':'minute',
                        'display_time':title[1],'year_inferred':True,
                        'display_amount_cny':value,'execution_price_cny':None,'fee_cny':None,
                        'source':'jd_desktop_home_trade_banner'})
    return matches[0] if len(matches) == 1 else None
