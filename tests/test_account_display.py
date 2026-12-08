"""Account display contracts, isolated data only; no desktop or model operations."""
from copy import deepcopy
from datetime import timedelta
import unittest

from monitor.jd_desktop import parse_product
from monitor.jd_live_readonly import accounts, model_input, record_success, declare_full_position, review_context_current
from monitor.mobile_data import live_summary, live_fields
import test_live_proposals as fixtures


class AccountDisplayTests(unittest.TestCase):
    def test_current_home_cost_labels_and_signed_pnl_are_read_without_guessing(self):
        for title in ('整仓均价', '持仓均价', '成本均价'):
            for text, expected in (('+1,234.50', 1234.5), ('-12.30', -12.3), ('0.00', 0)):
                data = parse_product(['持仓克重', '2', title+'(元/克)', '790.50',
                    '持仓收益(元)', text], 'zheshang', fixtures.NOW.isoformat())
                self.assertEqual(data['average_cost_cny'], 790.5)
                self.assertEqual(data['average_cost_label'], title)
                self.assertEqual(data['holding_pnl_cny'], expected)
                self.assertIsNone(data['frozen_grams'])
        ambiguous = parse_product(['持仓克重','2','整仓均价(元/克)','700',
            '成本均价(元/克)','710','持仓收益(元)','--'], 'zheshang', fixtures.NOW.isoformat())
        self.assertIsNone(ambiguous['average_cost_cny'])
        self.assertIsNone(ambiguous['holding_pnl_cny'])

    def test_verified_balance_has_no_time_expiry_and_keeps_original_observation(self):
        f=fixtures.LiveProposalTests();f.setUp();self.addCleanup(f.tearDown)
        data=deepcopy(f.data)
        data.update(source='desktop',cash_source='jd_desktop_gold_account',cash_cny=1200)
        for minutes in (8, 60, 30*24*60):
            observed=(fixtures.NOW-timedelta(minutes=minutes)).isoformat()
            data['component_times']={**data.get('component_times',{}),'cash_balance':observed}
            record_success(f.s.conn,'zheshang',data,fixtures.NOW.isoformat())
            row=accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]
            self.assertEqual(row['cash_cny'],1200)
            self.assertEqual(row['cash_observation'],{'status':'fresh','amount_cny':1200,'observed_at':observed})
            self.assertEqual(live_fields(row)['cash_observation']['observed_at'],observed)
            sent=model_input(f.s.conn,fixtures.NOW)['accounts']['zheshang']
            self.assertEqual(sent['cash_cny'],1200)
            self.assertNotIn('cash_observation',sent)
        data['cash_cny']=0;data['component_times']['cash_balance']=fixtures.NOW.isoformat()
        record_success(f.s.conn,'zheshang',data,fixtures.NOW.isoformat())
        self.assertEqual(accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]['cash_observation']['status'],'fresh')

    def test_old_electronic_balance_does_not_fall_back_to_an_invalid_cash_declaration(self):
        f=fixtures.LiveProposalTests();f.setUp();self.addCleanup(f.tearDown)
        f.data.update(source='desktop',cash_source='jd_desktop_gold_account',cash_cny=1200)
        f.data['component_times']['cash_balance']=(fixtures.NOW-timedelta(days=1)).isoformat()
        f.snapshot()
        declare_full_position(f.s.conn,'zheshang',fixtures.NOW.isoformat())
        f.saved()
        value=f.latest()
        account=accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]
        self.assertEqual(account['cash_cny'],1200)
        self.assertEqual(account['cash_source'],'jd_desktop_gold_account')
        self.assertTrue(review_context_current(f.s.conn,account,value))

    def test_compact_summary_keeps_freshness_and_complete_reason_without_full_orders(self):
        reason='比较增持、持有和减仓的费后结果。'*20+'结束。'
        account={'pending_order_count':1,'component_times':{'pending_orders':fixtures.NOW.isoformat()},
            'pending_orders':{'status':'stale','complete':False,'freshness_reason':'cache_old','records':[{'private':'detail'}]},
            'advice':[{'reason':reason}]}
        result=live_summary(account)
        self.assertEqual(result['advice_summary'][0]['summary'],reason)
        self.assertEqual(result['pending_order_summary']['status'],'stale')
        self.assertFalse(result['pending_order_summary']['complete'])
        self.assertEqual(result['pending_order_summary']['observed_at'],fixtures.NOW.isoformat())
        self.assertNotIn('pending_orders',result)

    def test_complete_pending_list_has_no_time_expiry_but_collection_failures_still_matter(self):
        f=fixtures.LiveProposalTests();f.setUp();self.addCleanup(f.tearDown)
        for minutes in (16,60,30*24*60):
            observed=(fixtures.NOW-timedelta(minutes=minutes)).isoformat()
            f.data['component_times']['pending_orders']=observed
            f.snapshot()
            account=accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]
            part=account['pending_orders']
            self.assertEqual(part['status'],'fresh')
            self.assertTrue(part['complete'])
            self.assertIsNone(part['freshness_reason'])
            self.assertEqual(live_fields(account)['pending_order_summary']['observed_at'],observed)
            sent=model_input(f.s.conn,fixtures.NOW)['accounts']['zheshang']['pending_orders']
            self.assertEqual(sent['status'],'fresh')
            self.assertTrue(sent['complete'])
        f.data['coverage']['pending_orders']='unavailable:ReadError';f.snapshot()
        part=accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]['pending_orders']
        self.assertFalse(part['complete'])
        self.assertEqual(part['freshness_reason'],'refresh_failed')
        f.data['coverage']['pending_orders']='available'
        f.data['pending_orders']['complete']=False;f.snapshot()
        part=accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]['pending_orders']
        self.assertFalse(part['complete'])
        self.assertEqual(part['freshness_reason'],'incomplete')


if __name__=='__main__':unittest.main()
