"""Account display contracts, isolated data only; no desktop or model operations."""
from copy import deepcopy
from datetime import timedelta
import unittest

from monitor.jd_desktop import parse_product
from monitor.jd_live_readonly import accounts, model_input, record_success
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

    def test_stale_balance_has_display_observation_but_cannot_enter_model_budget(self):
        f=fixtures.LiveProposalTests();f.setUp();self.addCleanup(f.tearDown)
        stale=(fixtures.NOW-timedelta(minutes=8)).isoformat()
        data=deepcopy(f.data)
        data.update(source='desktop',cash_source='jd_desktop_gold_account',cash_cny=1200)
        data['component_times']={**data.get('component_times',{}),'cash_balance':stale}
        record_success(f.s.conn,'zheshang',data,fixtures.NOW.isoformat())
        row=accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]
        self.assertIsNone(row['cash_cny'])
        self.assertEqual(row['cash_observation'],{'status':'stale','amount_cny':1200,'observed_at':stale})
        self.assertEqual(live_fields(row)['cash_observation']['status'],'stale')
        sent=model_input(f.s.conn,fixtures.NOW)['accounts']['zheshang']
        self.assertIsNone(sent['cash_cny'])
        self.assertNotIn('cash_observation',sent)
        data['cash_cny']=0;data['component_times']['cash_balance']=fixtures.NOW.isoformat()
        record_success(f.s.conn,'zheshang',data,fixtures.NOW.isoformat())
        self.assertEqual(accounts(f.s.conn,fixtures.NOW,selected_bank='zheshang')[0]['cash_observation']['status'],'fresh')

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


if __name__=='__main__':unittest.main()
