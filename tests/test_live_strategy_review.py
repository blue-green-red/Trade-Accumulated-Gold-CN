"""Historical time anchors and mixed-account transitions, without UI/model calls."""
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from monitor.jd_account_coherence import cash_ahead_of_holdings
from monitor.jd_desktop import parse_product,sync_desktop
from monitor.jd_live_feedback import trade_lifecycle
from monitor.jd_live_readonly import ensure_schema,set_enabled_banks,accounts
from monitor.store import Store


class StrategyReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/'test.db');self.addCleanup(self.store.conn.close)
        ensure_schema(self.store.conn);set_enabled_banks(self.store.conn,['zheshang'])
        self.now=datetime.now(timezone.utc)

    def advice(self,identifier,grams,horizon,trade_id='buy-a',at=None):
        at=at or self.now-timedelta(hours=10-identifier)
        value={'input_state':{'total_grams':grams,'recent_trade':{'trade_id':trade_id}},
               'trade_horizon':horizon,'reassessment':{'thesis':'日线基准可继续兑现。'}}
        self.store.conn.execute('INSERT INTO jd_live_advice VALUES(?,?,?,?,?,?,?,?)',
            (identifier,'zheshang','codex',identifier,at.isoformat(),None,'r',json.dumps(value)))

    def test_target_and_horizon_revisions_do_not_reset_original_clock(self):
        self.advice(1,0,'7d',trade_id='old-sell')
        self.advice(2,200,'7d');self.advice(3,200.0004,'5d');self.advice(4,200.0004,'10d')
        self.advice(5,200.0004,'99d',at=self.now+timedelta(minutes=1))
        value=trade_lifecycle(self.store.conn,{'bank':'zheshang','total_grams':200.0004,
                              'recent_trade':{'trade_id':'buy-a'}},'codex',self.now)
        self.assertEqual(value['first_advice_id'],2)
        self.assertEqual(value['original_horizon'],'7d')
        self.assertEqual(value['latest_horizon'],'10d')
        self.assertEqual(value['elapsed_hours'],8)
        self.assertFalse(value['origin_truncated'])

    def test_same_grams_after_new_trade_starts_new_episode(self):
        self.advice(1,200,'7d');self.advice(2,200,'5d',trade_id='buy-b')
        value=trade_lifecycle(self.store.conn,{'bank':'zheshang','total_grams':200,
                              'recent_trade':{'trade_id':'buy-b'}},'codex',self.now)
        self.assertEqual(value['first_advice_id'],2)

    def test_anchor_is_model_scoped_and_missing_history_stays_unknown(self):
        self.advice(1,200,'7d')
        account={'bank':'zheshang','total_grams':200,'recent_trade':{'trade_id':'buy-a'}}
        self.assertIsNone(trade_lifecycle(self.store.conn,account,'claude',self.now))
        self.assertIsNone(trade_lifecycle(self.store.conn,{**account,'total_grams':0},'codex',self.now))

    def test_bounded_history_does_not_invent_original_horizon(self):
        for identifier in range(1,514):
            self.advice(identifier,200,'5d',at=self.now-timedelta(hours=1))
        value=trade_lifecycle(self.store.conn,{'bank':'zheshang','total_grams':200,
                              'recent_trade':{'trade_id':'buy-a'}},'codex',self.now)
        self.assertTrue(value['origin_truncated'])
        self.assertIsNone(value['original_horizon'])
        self.assertIsNone(value['original_thesis'])
        self.assertEqual(value['latest_horizon'],'5d')

    def core(self,grams,trade=None):
        result=parse_product(['持仓克重',str(grams),'浙商实时金价(元/克)','800'],
                             'zheshang',self.now.isoformat())
        result['recent_trade']=trade
        return result

    def reader(self,grams,cash,trade=None):
        reader=Mock()
        reader.refresh_holdings.return_value=grams
        reader.read.side_effect=lambda banks,at:{'zheshang':self.core(grams,trade)}
        reader.refresh_panels.return_value={'cash':(cash,self.now.isoformat()),'orders':self.now.isoformat()}
        return reader

    def stored(self):
        return json.loads(self.store.conn.execute('SELECT data_json FROM jd_live_snapshots').fetchone()[0])

    def test_balance_credited_before_sell_holdings_update_is_not_double_counted(self):
        self.assertEqual(sync_desktop(self.store,self.reader(300,700000),refresh_panels=True),'completed')
        trade={'trade_id':'sell-new','action':'sell','grams':300,'display_amount_cny':246000}
        reader=self.reader(300,946000,trade)
        self.assertEqual(sync_desktop(self.store,reader,refresh_panels=True),'partial')
        self.assertEqual(reader.refresh_panels.call_count,2)
        self.assertIsNone(self.stored()['cash_cny'])
        self.assertEqual(self.stored()['coverage']['cash_balance'],'inconsistent')
        self.assertEqual(self.stored()['total_grams'],300)
        # A passive poll cannot erase the conflict and validate that same balance.
        sync_desktop(self.store,self.reader(300,946000,trade))
        self.assertIn('cash_coherence_anchor',self.stored())
        failed=self.reader(300,946000,trade);failed.refresh_panels.return_value={}
        self.assertEqual(sync_desktop(self.store,failed,refresh_panels=True),'partial')
        self.assertIn('cash_coherence_anchor',self.stored())
        self.assertEqual(sync_desktop(self.store,self.reader(300,946000,trade),refresh_panels=True),'partial')
        self.assertEqual(sync_desktop(self.store,self.reader(0,946000,trade),refresh_panels=True),'completed')
        self.assertEqual(self.stored()['cash_cny'],946000)
        self.assertNotIn('cash_coherence_anchor',self.stored())

    def test_buy_cash_deduction_before_holdings_update_is_detected(self):
        previous={'total_grams':0,'cash_cny':949000}
        current={'total_grams':0,'recent_trade':{'trade_id':'buy-new','action':'buy','display_amount_cny':162000}}
        self.assertIsNotNone(cash_ahead_of_holdings(previous,current,787000))
        self.assertIsNone(cash_ahead_of_holdings(previous,{**current,'total_grams':200},787000))
        self.assertIsNone(cash_ahead_of_holdings(previous,current,900000))

    def test_passive_new_trade_does_not_preserve_pre_trade_balance(self):
        sync_desktop(self.store,self.reader(0,949000),refresh_panels=True)
        trade={'trade_id':'buy-new','action':'buy','grams':200,'display_amount_cny':162000}
        sync_desktop(self.store,self.reader(0,787000,trade))
        self.assertIsNone(self.stored()['cash_cny'])
        self.assertEqual(self.stored()['cash_coherence_anchor']['cash_cny'],949000)
        self.assertEqual(sync_desktop(self.store,self.reader(0,787000,trade),refresh_panels=True),'partial')
        self.assertIsNone(self.stored()['cash_cny'])

    def test_missing_order_and_cash_transition_detect_stale_trade_banner(self):
        empty={'complete':True,'records':[]}
        for action,grams,price,before,after in [('sell',300,823,700000,945800),
                                               ('buy',200,788,900000,742400)]:
            holding=300 if action=='sell' else .0005
            old={'total_grams':holding,'cash_cny':before,'recent_trade':{'trade_id':'old'},
                 'pending_orders':{'complete':True,'records':[{'order_key':'a'*24,
                     'action':action,'grams':grams,'price_cny':price,'status':'pending'}]}}
            current={'total_grams':holding,'recent_trade':{'trade_id':'old'}}
            anchor=cash_ahead_of_holdings(old,current,after,empty)
            self.assertIsNotNone(anchor)
            self.assertIn('pending_orders',anchor)
            self.assertIsNone(cash_ahead_of_holdings(old,current,before,empty))
            self.assertIsNone(cash_ahead_of_holdings(old,current,after,{'complete':False,'records':[]}))
        old={'total_grams':200,'cash_cny':700000,'pending_orders':{'records':[{
            'order_key':'a'*24,'kind':'take_profit_stop_loss','action':'sell','grams':200,
            'price_cny':833,'loss_price_cny':790,'status':'pending'}]}}
        self.assertIsNotNone(cash_ahead_of_holdings(old,{'total_grams':200},857368,empty))

    def test_full_collection_rejects_missing_order_cash_mix_without_new_banner(self):
        old_trade={'trade_id':'unchanged-banner'}
        for action,holding,after_grams,before,cash in [('sell',300,0,700000,945800),
                                                    ('buy',.0005,200.0005,900000,742400)]:
            initial=self.reader(holding,before,old_trade)
            order={'order_key':'b'*24,'action':action,'kind':'limit_'+action,
                   'grams':300 if action=='sell' else 200,'price_cny':823 if action=='sell' else 788,
                   'expires_at':(self.now+timedelta(days=1)).isoformat(),'status':'pending'}
            initial.refresh_panels.return_value['pending_orders']={'complete':True,'total_count':1,'records':[order]}
            self.assertEqual(sync_desktop(self.store,initial,refresh_panels=True),'completed')
            mixed=self.reader(holding,cash,old_trade)
            mixed.refresh_panels.return_value['pending_orders']={'complete':True,'total_count':0,'records':[]}
            self.assertEqual(sync_desktop(self.store,mixed,refresh_panels=True),'partial')
            self.assertIsNone(self.stored()['cash_cny'])
            resolved=self.reader(after_grams,cash,old_trade)
            resolved.refresh_panels.return_value['pending_orders']={'complete':True,'total_count':0,'records':[]}
            self.assertEqual(sync_desktop(self.store,resolved,refresh_panels=True),'completed')
            self.assertEqual(self.stored()['cash_cny'],cash)

    def test_trade_during_panel_collection_requires_next_detail_verification(self):
        reader=self.reader(200,790000)
        reader.refresh_holdings.side_effect=[0,200]
        reader.read.side_effect=[{'zheshang':self.core(0)}, {'zheshang':self.core(200)},
                                 {'zheshang':self.core(200)}]
        with self.assertLogs('monitor.jd_desktop',level='WARNING'):
            self.assertEqual(sync_desktop(self.store,reader,refresh_panels=True),'unavailable')
        self.assertEqual(reader.refresh_panels.call_count,2)
        reader.refresh_holdings.assert_called_once_with('zheshang')
        reader.read.side_effect=lambda banks,at:{'zheshang':self.core(200)}
        self.assertEqual(sync_desktop(self.store,reader,refresh_panels=True),'completed')
        self.assertEqual(self.stored()['cash_cny'],790000)
        self.assertEqual(self.stored()['total_grams'],200)


if __name__=='__main__':unittest.main()
