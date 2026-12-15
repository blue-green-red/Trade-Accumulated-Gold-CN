"""Detect the specific mixed cash/holdings state around a newly observed fill."""
from .trade_costs import number


def core_identity(data):
    return (data.get('total_grams'), data.get('average_cost_cny'),
            (data.get('recent_trade') or {}).get('trade_id'))


def cash_ahead_of_holdings(previous, current, cash):
    """Do not calculate fills from amounts; only detect a conflicting transition.

    Carry the conflicting anchor across polls so one rejected balance cannot
    become the reference used to accept the same mixed state next time.
    """
    anchor=previous.get('cash_coherence_anchor') or previous
    trade=current.get('recent_trade') or {}
    if not trade.get('trade_id') or trade.get('trade_id')==(anchor.get('recent_trade') or {}).get('trade_id'):
        return None
    before,after=number(anchor.get('total_grams')),number(current.get('total_grams'))
    old,new=number(anchor.get('cash_cny')),number(cash)
    amount=number(trade.get('display_amount_cny'))
    if None in (before,after,old,new,amount) or amount<=0 or abs(after-before)>.001:
        return None
    direction=1 if trade.get('action')=='sell' else -1 if trade.get('action')=='buy' else 0
    delta=(new-old)*direction
    # Tolerate the display amount's fee convention; never infer an execution price.
    if not direction or delta<=0 or abs(delta-amount)>max(1,amount*.02):
        return None
    return {key:anchor.get(key) for key in ('total_grams','cash_cny','recent_trade')}
