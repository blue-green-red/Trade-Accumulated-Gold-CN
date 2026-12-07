"""Retained pending buys satisfy reviews without creating or double-counting new orders."""
from copy import deepcopy
from datetime import timedelta
import unittest

from monitor.jd_live_entry import format_reviews,signature,retained_order
from monitor.jd_live_readonly import model_input
from monitor.jd_live_semantics import notification_parts
from test_live_entry import review
import test_live_proposals as fixtures


class RetainedBuyTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LiveProposalTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.review=review()
        self.old={**self.f.proposal(kind='limit_buy',price_cny=self.review['entry_price_cny'],
                  grams=self.review['grams'],expires_at=self.review['expires_at']),
                  'order_key':'a'*24,'action':'buy','status':'pending','filled_grams':None,
                  'price_condition':'at_or_below','expires_at_precision':'minute'}
        self.management=[{'order_key':self.old['order_key'],'action':'keep','reason':'保留已核实买单，不重复提交。'}]
        self.f.data['pending_orders'].update(records=[self.old],total_count=1)
        self.f.data['pending_order_count']=1
        self.f.snapshot()

    def saved(self,candidate=None,**changes):
        value=self.f.value(limit_buy_reviews=[candidate or self.review],suggested_orders=[],order_management=deepcopy(self.management))
        value.update(changes)
        self.f.saved(value)
        return self.f.latest()

    def test_explicitly_kept_existing_buy_clears_false_warning_without_new_order(self):
        value=self.saved()
        self.assertEqual(value['checks'],[])
        self.assertEqual(value['limit_buy_reviews'][0]['retained_order_key'],self.old['order_key'])
        self.assertEqual(value['suggested_orders'],[])
        self.assertEqual(signature(value),[])
        self.assertIn('保留已有买单',format_reviews(value))
        self.assertEqual(notification_parts(value)['suggested_orders'],[])
        self.assertEqual(self.f.s.conn.execute('SELECT COUNT(*) FROM jd_live_orders').fetchone()[0],0)

    def test_display_minute_precision_and_known_partial_remaining_are_matched(self):
        minute=fixtures.NOW.replace(second=0,microsecond=0)+timedelta(hours=2)
        self.old.update(status='partially_filled',grams=8,filled_grams=3,expires_at=minute.isoformat())
        self.f.snapshot()
        candidate={**self.review,'expires_at':(minute+timedelta(seconds=59)).isoformat()}
        value=self.saved(candidate)
        self.assertEqual(value['checks'],[])
        self.assertEqual(value['limit_buy_reviews'][0]['grams'],5)
        self.assertEqual(value['limit_buy_reviews'][0]['retained_order_key'],self.old['order_key'])
        wrong=self.saved({**candidate,'grams':8})
        self.assertTrue(wrong['limit_buy_reviews'][0]['checks'])

    def test_cancel_replace_or_missing_keep_cannot_stand_in_for_a_retained_buy(self):
        for action in ('cancel','replace'):
            value=self.saved(order_management=[{**self.management[0],'action':action}])
            self.assertTrue(value['limit_buy_reviews'][0]['checks'])
            self.assertNotIn('retained_order_key',value['limit_buy_reviews'][0])
        self.assertTrue(self.saved(order_management=[])['limit_buy_reviews'][0]['checks'])

    def test_existing_partial_remainder_is_not_a_new_below_minimum_order(self):
        from monitor.jd_live_readonly import BUY_MINIMUMS_KEY
        self.f.s.set_state(BUY_MINIMUMS_KEY,{'zheshang':1})
        self.old.update(status='partially_filled',grams=5,filled_grams=4.5)
        self.f.snapshot()
        value=self.saved({**self.review,'grams':.5})
        self.assertEqual(value['checks'],[])
        self.assertEqual(value['suggested_orders'],[])
        self.assertEqual(value['limit_buy_reviews'][0]['grams'],.5)
        # An equally small new draft remains subject to the creation minimum.
        candidate={**self.review,'entry_price_cny':830,'grams':.5}
        draft=self.f.proposal(kind='limit_buy',price_cny=830,grams=.5,expires_at=candidate['expires_at'])
        value=self.saved(candidate,suggested_orders=[draft])
        self.assertTrue(any('至少1克' in check for check in value['checks']))

    def test_price_quantity_deadline_and_partial_fill_must_be_known_and_match(self):
        for changes in ({'grams':4},{'entry_price_cny':839},
                        {'expires_at':(fixtures.NOW+timedelta(days=2)).isoformat()}):
            self.assertTrue(self.saved({**self.review,**changes})['limit_buy_reviews'][0]['checks'])
        self.old.update(status='partially_filled',filled_grams=None)
        self.f.snapshot()
        self.assertTrue(self.saved()['limit_buy_reviews'][0]['checks'])

    def test_stale_incomplete_ambiguous_or_invalid_keep_never_matches(self):
        source=model_input(self.f.s.conn,fixtures.NOW)['accounts']['zheshang']
        value={'order_management':[{**self.management[0],'checks':[]}]}
        for field in ('status','quote','pending_orders'):
            changed=deepcopy(source)
            if field=='status':changed[field]='stale'
            else:changed[field]['status']='stale'
            self.assertIsNone(retained_order(self.review,value,changed,fixtures.NOW))
        for complete in (False,None):
            changed=deepcopy(source);changed['pending_orders']['complete']=complete
            self.assertIsNone(retained_order(self.review,value,changed,fixtures.NOW))
        changed=deepcopy(source);changed['pending_orders']['records']*=2
        self.assertIsNone(retained_order(self.review,value,changed,fixtures.NOW))
        value['order_management'][0]['checks']=['invalid identity']
        self.assertIsNone(retained_order(self.review,value,source,fixtures.NOW))

    def test_duplicate_new_draft_stays_blocked_even_when_existing_buy_is_kept(self):
        draft=self.f.proposal(kind='limit_buy',price_cny=self.review['entry_price_cny'],
                              grams=self.review['grams'],expires_at=self.review['expires_at'])
        value=self.saved(suggested_orders=[draft])
        self.assertTrue(value['suggested_orders'][0]['checks'])
        self.assertEqual(notification_parts(value)['suggested_orders'],[])

    def test_buy_sizing_counts_own_reservation_once_and_preserves_other_buy(self):
        value=self.saved()
        sized,=value['buy_sizing_at_input']
        self.assertEqual(sized['suggested_grams'],5)
        self.assertEqual(sized['retained_order_key'],self.old['order_key'])
        self.assertNotIn('combined_buys',sized)
        self.assertEqual(sized['cash_cap_grams'],int(20000/840*100)/100)
        self.f.data['pending_orders']['records'].append({**self.old,'order_key':'b'*24,'grams':2,'price_cny':830})
        self.f.data['pending_orders']['total_count']=2;self.f.data['pending_order_count']=2
        self.management.append({'order_key':'b'*24,'action':'keep','reason':'保留另一个独立价位。'})
        self.f.snapshot()
        value=self.saved()
        sized,=value['buy_sizing_at_input']
        self.assertEqual(sized['combined_buys']['other_buy_grams'],2)
        self.assertEqual(sized['combined_buys']['total_buy_grams'],7)
        self.assertEqual(sized['combined_buys']['total_spending_cny'],5860)


if __name__=='__main__': unittest.main()
