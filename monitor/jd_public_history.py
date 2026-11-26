"""Public, unauthenticated chart series used by the legacy JD Finance website."""
from datetime import datetime, time, timedelta, timezone
import json
import math
from urllib.parse import urlencode
from urllib.request import Request, urlopen


JD_ORIGIN = 'https://jdjr.jd.com'
JD_API = 'https://ms.jr.jd.com/gw2/generic'
BEIJING = timezone(timedelta(hours=8))
BANK_INTRADAY = 'jd_zheshang_intraday'
SGE_DAILY = 'sge_au9999_daily'
PUBLIC_SERIES = {
    BANK_INTRADAY: {'source': 'jd_finance_zheshang_intraday', 'resolution': 'minute_reference',
                    'field': 'reference_price_cny'},
    SGE_DAILY: {'source': 'jd_finance_sge_au9999_candles', 'resolution': 'daily_candle',
                'field': 'market_price_cny'},
}
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
HEADERS = {'Origin': JD_ORIGIN, 'Referer': JD_ORIGIN + '/',
           'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'}


def day_start(value):
    return datetime.combine(value.astimezone(BEIJING).date(), time.min, BEIJING)


def read_data(url, data=None):
    body = json.dumps(data, separators=(',', ':')).encode() if data is not None else None
    headers = {**HEADERS, 'Content-Type': 'application/json'} if body is not None else HEADERS
    with urlopen(Request(url, data=body, headers=headers), timeout=3) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError('JD chart response too large')
    result = json.loads(raw).get('resultData')
    if not isinstance(result, dict) or str(result.get('code')) != ('1000' if data is not None else '0'):
        raise ValueError('JD chart request failed')
    return result.get('data')


def positive_prices(*values):
    prices = tuple(float(value) for value in values if type(value) in (int, float, str))
    if len(prices) != len(values) or not all(math.isfinite(value) and value > 0 for value in prices):
        raise ValueError('Invalid JD chart price')
    return prices


def bank_intraday():
    query = urlencode({'reqData': '{"goldType":"2"}'})
    data = read_data(f'{JD_API}/CreatorSer/pc/m/pcQueryGoldProduct?{query}')
    if not isinstance(data, dict) or str(data.get('productId')) != '1961543816':
        raise ValueError('Unexpected JD bank product')
    rows = data.get('goldChartDataVOS')
    if not isinstance(rows, list):
        raise ValueError('Missing JD bank chart')
    points = {}
    for row in rows:
        try:
            value_at, price = row['value']
            at = datetime.strptime(value_at, '%Y-%m-%d %H:%M:%S').replace(tzinfo=BEIJING)
            prices = positive_prices(price) * 4
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        points[at] = (at, at, prices)
    return [points[at] for at in sorted(points)]


def sge_daily(before):
    data = read_data(f'{JD_API}/CaiFuPC/pc/m/getCandleDotsByNumsUseUniqueCode', {
        'ticket': 'jd-jr-pc', 'uniqueCode': 'SGE-Au99.99', 'kType': 'day', 'afType': 'AF_NO',
        'from': before.astimezone(BEIJING).strftime('%Y-%m-%d %H:%M:%S'), 'nums': -1000})
    if data is None:
        return []
    if not isinstance(data, list):
        raise ValueError('Missing JD market candles')
    candles = {}
    for row in data:
        try:
            stamp = row['tradeDateTime']
            at = datetime(stamp['year'], stamp['monthValue'], stamp['dayOfMonth'],
                          stamp['hour'], stamp['minute'], stamp['second'], tzinfo=BEIJING)
            prices = positive_prices(*(row[key] for key in ('openPrice', 'highPrice', 'lowPrice', 'closePrice')))
            if prices[2] > min(prices[0], prices[3]) or prices[1] < max(prices[0], prices[3]):
                continue
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        candles[at.date()] = (day_start(at), at, prices)
    return [candles[day] for day in sorted(candles)]
