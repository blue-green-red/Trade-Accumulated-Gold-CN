"""Detect mixed cash/holdings transitions without inferring fills from order absence."""
from .trade_costs import number


def core_identity(data):
    return (data.get('total_grams'), data.get('average_cost_cny'),
            (data.get('recent_trade') or {}).get('trade_id'))


def cash_ahead_of_holdings(previous, current, cash, pending_orders=None):
    """Do not calculate fills from amounts; only detect a conflicting transition.

    Carry the conflicting anchor across polls so one rejected balance cannot
    become the reference used to accept the same mixed state next time.
    """
    anchor=previous.get('cash_coherence_anchor') or previous
    before,after=number(anchor.get('total_grams')),number(current.get('total_grams'))
    old,new=number(anchor.get('cash_cny')),number(cash)
    if None in (before,after,old,new) or abs(after-before)>.001:
        return None
    delta=new-old
    trade=current.get('recent_trade') or {}
    amount=number(trade.get('display_amount_cny'))
    direction=1 if trade.get('action')=='sell' else -1 if trade.get('action')=='buy' else 0
    # Tolerate the display amount's fee convention; never infer an execution price.
    banner_ahead=(trade.get('trade_id') and trade.get('trade_id')!=(anchor.get('recent_trade') or {}).get('trade_id')
                  and amount is not None and amount>0 and direction and delta*direction>0
                  and abs(delta*direction-amount)<=max(1,amount*.02))
    pending_orders=pending_orders if pending_orders is not None else current.get('pending_orders') or {}
    missing_ahead=False
    if pending_orders.get('complete'):
        keys={o.get('order_key') for o in pending_orders.get('records',[])}
        for order in (anchor.get('pending_orders') or {}).get('records',[]):
            if order.get('order_key') in keys or order.get('status') not in ('pending','partially_filled'):continue
            grams,price=number(order.get('grams')),number(order.get('price_cny'))
            if grams is None or price is None:continue
            if order.get('status')=='partially_filled' and order.get('filled_grams') is None:continue
            grams-=number(order.get('filled_grams')) or 0
            direction=1 if order.get('action')=='sell' else -1 if order.get('action')=='buy' else 0
            prices=[price]
            if order.get('kind')=='take_profit_stop_loss' and (loss:=number(order.get('loss_price_cny'))):
                prices.append(loss)
            if direction and delta*direction>0 and any(expected>0 and abs(delta*direction-expected)<=max(1,expected*.02)
                                                       for expected in (grams*p for p in prices)):
                missing_ahead=True;break
    if banner_ahead or missing_ahead:
        return {key:anchor.get(key) for key in ('total_grams','cash_cny','recent_trade','pending_orders')}
    return None
