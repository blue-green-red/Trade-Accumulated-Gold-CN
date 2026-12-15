"""Monitor order variants based on JD's visible forms and public limit-trade bundle."""
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock, patch

from monitor.jd_desktop_limit_buy import monitor_number_control, monitor_term_prices
from monitor.jd_live_orders import parse_order, proposal_progress
from monitor.jd_live_proposals import SuggestedOrder, validate_proposals


class MonitorOrdersTests(unittest.TestCase):
    def test_combo_weight_field_is_revealed_when_both_prices_push_it_below_the_viewport(self):
        from monitor.jd_desktop_limit_buy import fill_number

        reader, page, field = Mock(), object(), object()
        old = "最多可卖出830.0010克"
        reader.visible_controls.return_value = []
        keys = {key: object() for key in ('2', '0', 'done')}
        module = 'monitor.jd_desktop_limit_buy'
        with (patch(module+'.form_fields', side_effect=[(page, [], '788', old), (page, [], '788', '200')]),
              patch(module+'.monitor_number_control', return_value=None),
              patch(module+'.order_page', return_value=page),
              patch(module+'.invoker', side_effect=[None, field]),
              patch(module+'.reveal_control') as reveal,
              patch(module+'.keypad', side_effect=[keys, keys, keys, keys, None])):
            fill_number(reader, 'zheshang', 1, '200', 'take_profit_stop_loss')
        reveal.assert_called_once_with(reader, page, old)
        self.assertIs(reader.invoke.call_args_list[0].args[0], field)
        self.assertEqual(reader.invoke.call_count, 5)

    def test_public_order_variants_keep_their_kind_and_trigger_direction(self):
        now = datetime.now(timezone.utc)
        raw = {'uuid': 'fixture', 'productSku': '1961543816', 'ruleType': 3, 'status': 1,
               'orderGram': '2', 'orderPrice': '800', 'lossPrice': '755'}
        for kind, changes, condition, price in (
            ('take_profit_stop_loss', {}, 'none', 800),
            ('take_profit', {'lossPrice': '0'}, 'at_or_above', 800),
            ('stop_loss', {'orderPrice': '0'}, 'at_or_below', 755),
        ):
            order = parse_order({**raw, **changes}, 'zheshang')
            self.assertEqual((order['kind'], order['price_condition'], order['price_cny']), (kind, condition, price))
            self.assertEqual(order['loss_price_cny'], 755 if kind == 'take_profit_stop_loss' else None)
            order['created_at'] = (now + timedelta(seconds=1)).isoformat()
            proposal = SuggestedOrder(kind=kind, grams=2, price_cny=price,
                                      loss_price_cny=order['loss_price_cny'], reason='测试退出边界。',
                                      expires_at=(now + timedelta(days=1)).isoformat()).model_dump()
            self.assertEqual(proposal_progress(proposal, now.isoformat(), [order])['match'], 'exact_parameters')

    def test_combo_reserves_grams_once_and_one_slot(self):
        now = datetime.now(timezone.utc)
        proposal = SuggestedOrder(kind='take_profit_stop_loss', grams=12, price_cny=800, loss_price_cny=755,
                                  expires_at=(now + timedelta(days=1)).isoformat(), reason='共用一份克重。').model_dump()
        source = {'status': 'fresh', 'quote': {'status': 'fresh', 'sell_price_cny': 775},
                  'sellable_grams': 12, 'total_grams': 12,
                  'pending_orders': {'status': 'fresh', 'complete': True, 'total_count': 1, 'records': [
                      {'order_key': 'a'*24, 'status': 'pending', 'action': 'buy', 'kind': 'limit_buy',
                       'grams': 1, 'price_cny': 750}]} }
        value = {'action': 'hold', 'order_management': [], 'suggested_orders': [proposal]}
        self.assertEqual(validate_proposals(value, source, now), [])
        # A shared trigger would invalidate the combo before it can reserve the second slot.
        value['suggested_orders'].append({**proposal, 'kind': 'take_profit', 'price_cny': 805,
                                          'grams': 1, 'loss_price_cny': None})
        checks = validate_proposals(value, source, now)
        self.assertTrue(any('合计超过本户持仓' in check for check in checks))
        self.assertTrue(any('上限为2笔' in check for check in checks))

    def test_number_control_addresses_the_second_price_without_using_only_visible_order(self):
        reader, page = Mock(), object()
        first = Mock(CurrentIsEnabled=True, CurrentIsOffscreen=False, CurrentClassName='stepper-con')
        second = Mock(CurrentIsEnabled=True, CurrentIsOffscreen=False, CurrentClassName='stepper-con')
        grams = Mock(CurrentIsEnabled=True, CurrentIsOffscreen=False, CurrentClassName='gold-weight-input-con')
        reader.elements.return_value = [first, second, grams]
        self.assertIs(monitor_number_control(reader, page, 0, 'take_profit_stop_loss'), first)
        self.assertIs(monitor_number_control(reader, page, 2, 'take_profit_stop_loss'), second)
        self.assertIs(monitor_number_control(reader, page, 1, 'take_profit_stop_loss'), grams)
        reader.elements.return_value = [first, second, second, grams]
        self.assertIsNone(monitor_number_control(reader, page, 2, 'take_profit_stop_loss'))

    def test_receipt_rejects_repeated_and_malformed_price_rows(self):
        receipt = ['预约卖出金价', '损≤755.00元/克', '盈≥800.00元/克', '预约卖出金额',
                   '1510 - 1600元', '预约卖出克重', '2克']
        self.assertEqual(monitor_term_prices(receipt), {'profit': Decimal('800'), 'loss': Decimal('755')})
        self.assertIsNone(monitor_term_prices([*receipt[:3], '损≤754.00元/克', *receipt[3:]]))
        self.assertIsNone(monitor_term_prices([*receipt[:2], '盈≤800.00元/克', *receipt[3:]]))
        self.assertIsNone(monitor_term_prices(['止盈价 ≥', '800元/克', '止盈价 ≥', '801元/克']))
