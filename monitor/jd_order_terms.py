"""Compare economic order terms without changing bank identities or extending validity."""
from .jd_live_conditions import stamp


def same_expiry(original, proposed):
    left, right = stamp(original.get('expires_at')), stamp(proposed.get('expires_at'))
    if not left or not right:
        return left == right and original.get('expires_at') == proposed.get('expires_at')
    if original.get('expires_at_precision') == 'minute':
        return left.replace(second=0, microsecond=0) == right.replace(second=0, microsecond=0)
    return left == right


def same_order(original, proposed):
    grams = original.get('grams')
    if original.get('status') == 'partially_filled':
        if grams is None or original.get('filled_grams') is None:
            return False
        grams = max(0,grams-original['filled_grams'])
    return (grams == proposed.get('grams')
            and all(original.get(k) == proposed.get(k) for k in ('kind','price_cny','loss_price_cny'))
            and same_expiry(original, proposed))
