import copy
import json
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import Mock,patch

from monitor.config import Settings
from monitor.store import Store
from monitor.jd_live_readonly import ensure_schema,parse_account,record_success,model_input,accounts
from monitor.jd_live_advice import LiveAdvice,save,notification_events
from monitor.jd_live_review import request_reviews
from monitor.ai_events import read,acknowledge
from monitor.notification_control import set_subscription
from monitor.__main__ import Monitor
from test_jd_live import payload,advice

NOW=datetime.now(timezone.utc)
KEY='a'*24


class StructuredAdviceTests(unittest.TestCase):
    def setUp(self):
        market=patch('monitor.trading_hours.trading_session',return_value={'is_open':True})
        market.start();self.addCleanup(market.stop)
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'test.db'
        self.s=Store(self.path);ensure_schema(self.s.conn)
        self.s.set_state('ai_status:codex',{'available':True})
        self.s.set_state('model_control:claude',{'enabled':False,'generation':0,'changed_at':None})
        self.order={'order_key':KEY,'action':'sell','kind':'limit_sell','grams':5.,'price_cny':850.,
                    'price_condition':'at_or_above','status':'pending','created_at':(NOW-timedelta(minutes=2)).isoformat(),
                    'expires_at':(NOW+timedelta(days=1)).isoformat(),'filled_grams':None}
        self.data=parse_account('zheshang',payload());self.data.update(cash_cny=100.,
            quote={'buy_price_cny':855.,'sell_price_cny':855.,'quoted_at':NOW.isoformat()},
            pending_order_count=1,pending_orders={'records':[self.order],'total_count':1,'complete':True},
            coverage={'pending_orders':'available'},component_times={'pending_orders':NOW.isoformat()})
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
    def tearDown(self):self.s.conn.close();self.tmp.cleanup()
    def value(self,action='keep',**changes):
        value=advice();value.update(action='hold',grams=None,order_management=[{'order_key':KEY,'action':action,'replacement':None,'reason':'处理现有单'}],review_conditions=[])
        value.update(changes);return value
    def condition(self,**changes):
        result=dict(condition='at_or_below',price_cny=850.,quote_side='sell',order_key=None,reason='达到阈值复评')
        result.update(changes);return result
    def saved(self,value=None,now=NOW):
        view=self.s.conn.execute('SELECT COALESCE(MAX(view_id),0)+1 FROM jd_live_advice').fetchone()[0]
        save(self.s.conn,'codex',view,{'zheshang':value or self.value()},model_input(self.s.conn,now),now=now)
        self.s.conn.commit();return view
    def latest(self,now=NOW):return accounts(self.s.conn,now)[0]['advice'][0]
    def price(self,sell,seconds,buy=None):
        self.data=copy.deepcopy(self.data)
        self.data['quote']={'buy_price_cny':sell if buy is None else buy,'sell_price_cny':sell,'quoted_at':(NOW+timedelta(seconds=seconds)).isoformat()}
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
    def price_events(self):return [e for e in read(self.s.conn,'codex')['pending'] if e['id'].startswith('live-price:')]
    def cover(self):
        with self.s.conn:acknowledge(self.s.conn,'codex',[e['id'] for e in read(self.s.conn,'codex')['pending']])

    def test_legacy_output_and_numeric_schema_boundaries(self):
        from monitor.jd_live_conditions import stamp
        self.assertIsNone(stamp(None));self.assertIsNotNone(stamp(NOW.isoformat().replace('+00:00','Z')))
        value=LiveAdvice.model_validate(advice())
        self.assertEqual(value.order_management,[]);self.assertEqual(value.review_conditions,[])
        for bad in (0,-1,float('nan'),float('inf')):
            with self.assertRaises(ValueError):LiveAdvice.model_validate(self.value(review_conditions=[{'condition':'at_or_below','price_cny':bad,'reason':'test'}]))
        with self.assertRaises(ValueError):LiveAdvice.model_validate(self.value(order_management=[{'order_key':'raw-bank-id','action':'cancel','reason':'test'}]))

    def test_keep_and_replace_preserve_original_values_and_validate(self):
        self.saved();self.assertEqual(self.latest()['order_management'][0]['state'],'current')
        value=self.value('replace');value['order_management'][0]['replacement']={'price_cny':848.}
        self.saved(value);entry=self.latest();item=entry['order_management'][0]
        self.assertEqual(entry['checks'],[]);self.assertEqual(item['input_order']['price_cny'],850)
        self.assertEqual(item['effective_replacement']['grams'],5)
        self.assertEqual(item['effective_replacement']['expires_at'],self.order['expires_at'])
        self.assertEqual(item['effective_replacement']['price_cny'],848)

    def test_invalid_replacement_unknown_target_and_omitted_order_are_flagged(self):
        for replacement in (None,{}, {'price_cny':850}, {'grams':100}, {'expires_at':'2020-01-01'}, {'expires_at':(NOW-timedelta(hours=1)).isoformat()}):
            value=self.value('replace');value['order_management'][0]['replacement']=replacement
            self.saved(value);self.assertEqual(self.latest()['status'],'review_required')
        value=self.value('cancel');value['order_management'][0]['order_key']='b'*24
        self.saved(value);self.assertEqual(self.latest()['status'],'review_required')
        self.saved(self.value(order_management=[]));self.assertTrue(self.latest()['checks'])

    def test_price_hit_exact_threshold_is_persistent_and_read_only_gets_do_not_trigger(self):
        self.saved(self.value(review_conditions=[self.condition()]))
        request_reviews(self.s,NOW);self.assertFalse(self.price_events())
        self.price(850,10)
        self.latest(NOW+timedelta(seconds=10));self.assertFalse(self.price_events())
        request_reviews(self.s,NOW+timedelta(seconds=10));request_reviews(self.s,NOW+timedelta(seconds=11))
        events=self.price_events();self.assertEqual(len(events),1)
        self.assertEqual(events[0]['data']['bank'],'zheshang');self.assertEqual(events[0]['data']['price_cny'],850)
        self.assertEqual(self.latest(NOW+timedelta(seconds=11))['review_conditions'][0]['monitoring']['status'],'queued')
        self.s.conn.close();self.s=Store(self.path)
        request_reviews(self.s,NOW+timedelta(seconds=12));self.assertEqual(len(self.price_events()),1)

    def test_cross_round_latch_prevents_loops_and_rearms_after_price_recovers(self):
        value=self.value(review_conditions=[self.condition()]);self.saved(value)
        self.price(850,10);request_reviews(self.s,NOW+timedelta(seconds=10));self.cover()
        self.saved(value,NOW+timedelta(seconds=20));self.price(849,30)
        request_reviews(self.s,NOW+timedelta(seconds=30));self.assertFalse(self.price_events())
        self.assertEqual(self.latest(NOW+timedelta(seconds=30))['review_conditions'][0]['monitoring']['status'],'latched')
        self.price(851,40);request_reviews(self.s,NOW+timedelta(seconds=40))
        self.price(850,50);request_reviews(self.s,NOW+timedelta(seconds=50));self.assertEqual(len(self.price_events()),1)

    def test_only_selected_bank_quote_side_is_used(self):
        condition=self.condition();condition.update(condition='at_or_above',quote_side='buy')
        self.data['quote'].update(buy_price_cny=840,sell_price_cny=860)
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat());self.saved(self.value(review_conditions=[condition]))
        request_reviews(self.s,NOW);self.assertFalse(self.price_events())
        self.price(840,10,buy=850);request_reviews(self.s,NOW+timedelta(seconds=10));self.assertEqual(len(self.price_events()),1)
        self.assertEqual(self.price_events()[0]['data']['quote_side'],'buy')

    def test_already_seen_buy_price_waits_for_a_new_crossing(self):
        from monitor.jd_live_buy_watch import record
        buy = self.condition(condition='at_or_above', price_cny=855., quote_side='buy')
        sell = self.condition(price_cny=855.)
        self.saved(self.value(review_conditions=[buy, sell]))
        self.price(855.1, 10)
        request_reviews(self.s, NOW + timedelta(seconds=10))
        self.assertFalse(self.price_events())
        self.assertEqual(self.latest(NOW + timedelta(seconds=10))['review_conditions'][0]['monitoring']['status'], 'latched')

        intermediate = NOW + timedelta(seconds=20)
        record(self.s.conn, 'zheshang', (intermediate, intermediate, 854.9, 854.9))
        self.price(855.2, 30)
        request_reviews(self.s, NOW + timedelta(seconds=30))
        event, = self.price_events()
        self.assertEqual(event['data']['quote_side'], 'buy')
        self.assertEqual(event['data']['price_cny'], 855.2)

    def test_new_buy_crossing_before_first_poll_and_already_met_sell_can_trigger(self):
        from monitor.jd_live_buy_watch import record
        buy = self.condition(price_cny=855., quote_side='buy')
        sell = self.condition(price_cny=855.)
        intermediate = NOW + timedelta(seconds=10)
        record(self.s.conn, 'zheshang', (intermediate, intermediate, 855.1, 855.1))
        self.saved(self.value(review_conditions=[buy, sell]), NOW + timedelta(seconds=15))
        self.price(854.9, 20)
        now = NOW + timedelta(seconds=20)
        request_reviews(self.s, now)
        from monitor.jd_live_buy_watch import pending_events
        events = pending_events(self.s.conn, 'codex', now)
        self.assertCountEqual([e['data']['quote_side'] for e in events if e['id'].startswith('live-price:')], ['buy', 'sell'])

    def test_dispatch_drops_a_touch_queued_by_an_older_collector(self):
        from monitor.jd_live_buy_watch import pending_events
        buy = self.condition(condition='at_or_above', price_cny=855., quote_side='buy')
        self.saved(self.value(review_conditions=[buy]))
        self.price(855.1, 10)
        now = NOW + timedelta(seconds=10)
        with patch('monitor.jd_live_conditions.buy_observation_latch_reason', return_value=None):
            request_reviews(self.s, now)
        self.assertEqual(len(self.price_events()), 1)
        self.assertFalse(any(e['id'].startswith('live-price:') for e in pending_events(self.s.conn, 'codex', now)))
        self.assertFalse(self.price_events())

    def test_rejected_low_price_can_be_reviewed_after_expiry_when_fee_room_improves(self):
        from monitor.jd_live_buy_watch import pending_events, record

        condition = self.condition(price_cny=850, quote_side='buy')
        candidate = {'decision': 'not_worthwhile', 'entry_price_cny': 850, 'target_price_cny': 853,
                     'risk_exit_cny': 840, 'grams': 10, 'basis': '旧回补幅度有限。', 'reason': '扣费空间不足。'}
        for seconds, price in ((-180, 851), (-120, 852), (-60, 854)):
            at = NOW + timedelta(seconds=seconds)
            record(self.s.conn, 'zheshang', (at, at, price, price))
        self.saved(self.value(valid_for_minutes=15, review_conditions=[condition], limit_buy_reviews=[candidate]))
        self.assertIsNotNone(self.latest()['buy_watch'])
        self.price(849, 16 * 60)
        request_reviews(self.s, NOW + timedelta(minutes=16))
        self.assertFalse(self.price_events())

        high_at = NOW + timedelta(minutes=17)
        record(self.s.conn, 'zheshang', (high_at, high_at, 860, 860))
        self.price(849, 18 * 60)
        now = NOW + timedelta(minutes=18)
        request_reviews(self.s, now)
        request_reviews(self.s, now)
        event, = self.price_events()
        self.assertTrue(event['data']['renewed_pullback'])
        self.assertEqual(event['data']['price_cny'], 849)
        self.assertIn(event['id'], [event['id'] for event in pending_events(self.s.conn, 'codex', now)])
        row = self.latest(now)
        self.assertEqual(row['status'], 'expired')
        self.assertTrue(row['review_conditions'][0]['monitoring']['renewed_pullback'])
        cutoff = datetime.fromisoformat(row['buy_watch']['expires_at'])
        self.assertFalse(any(e['id'] == event['id'] for e in pending_events(self.s.conn, 'codex', cutoff)))

    def test_stale_quote_changed_account_and_closed_session_do_not_trigger(self):
        self.saved(self.value(review_conditions=[self.condition()]));self.price(849,10)
        request_reviews(self.s,NOW+timedelta(seconds=200));self.assertFalse(self.price_events())
        with patch('monitor.trading_hours.trading_session',return_value={'is_open':False}):request_reviews(self.s,NOW+timedelta(seconds=10))
        self.assertFalse(self.price_events())
        self.data['cash_cny']=101;record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        request_reviews(self.s,NOW+timedelta(seconds=11));self.assertFalse(self.price_events())

    def test_order_specific_condition_pauses_when_order_disappears(self):
        c=self.condition(order_key=KEY);self.saved(self.value(review_conditions=[c]))
        self.data['pending_orders']['records']=[];self.data['pending_orders']['total_count']=0;self.data['pending_order_count']=0
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat());self.price(849,10)
        request_reviews(self.s,NOW+timedelta(seconds=10));self.assertFalse(self.price_events())

    def test_expiry_of_hold_with_price_conditions_schedules_one_review(self):
        self.saved(self.value(review_conditions=[self.condition()],valid_for_minutes=15))
        now=NOW+timedelta(minutes=16);self.price(855,16*60)
        self.data['component_times']['pending_orders']=now.isoformat()
        record_success(self.s.conn,'zheshang',self.data,now.isoformat())
        request_reviews(self.s,now);request_reviews(self.s,now)
        pending=read(self.s.conn,'codex')['pending'];self.assertEqual(len(pending),1)
        self.assertIn('到期复评',pending[0]['reason']);self.assertFalse(self.price_events())

    def test_open_ended_advice_stays_live_until_replaced_and_keeps_price_review(self):
        value = self.value(review_conditions=[self.condition()], valid_for_minutes=None)
        self.saved(value)
        now = NOW + timedelta(hours=5)
        self.price(849, 5 * 3600)
        self.data['component_times']['pending_orders'] = now.isoformat()
        record_success(self.s.conn, 'zheshang', self.data, now.isoformat())
        current = self.latest(now)
        self.assertIsNone(current['expires_at'])
        self.assertEqual(current['status'], 'current')
        request_reviews(self.s, now)
        self.assertEqual(len(self.price_events()), 1)
        self.assertFalse(any('到期复评' in e['reason'] for e in read(self.s.conn, 'codex')['pending']))
        self.saved(self.value(valid_for_minutes=None), now)
        account = accounts(self.s.conn, now)[0]
        self.assertEqual(account['advice_history'][0]['status'], 'superseded')
        self.assertEqual(account['advice'][0]['status'], 'current')

    def test_open_ended_advice_delivers_without_a_timed_expiry(self):
        from monitor.notification_outbox import dispatch
        set_subscription(self.s.conn, 'codex:live_zheshang', True)
        view = self.saved(self.value(valid_for_minutes=None))
        events = notification_events(self.s.conn, 'codex', view, now=NOW)
        self.assertIn('建议随行情和账户变化复评', events[0]['body'])
        notifier = Mock()
        notifier.send.return_value = True
        dispatch(self.s, notifier, events, now=NOW, mode='live_only')
        notifier.send.assert_called_once()

    def test_old_schema_upgrade_is_queued_once_without_parsing_legacy_risk_text(self):
        self.saved();row=self.s.conn.execute('SELECT id,advice_json FROM jd_live_advice').fetchone();value=json.loads(row[1])
        for k in ('schema_version','order_management','review_conditions'):value.pop(k,None)
        value['risk_note']='跌到830.59再复评'
        with self.s.conn:self.s.conn.execute('UPDATE jd_live_advice SET advice_json=? WHERE id=?',(json.dumps(value),row[0]))
        request_reviews(self.s,NOW);request_reviews(self.s,NOW)
        pending=read(self.s.conn,'codex')['pending'];self.assertEqual(len(pending),1)
        self.assertTrue(pending[0]['id'].startswith('live-schema-v2:'));self.assertFalse(self.price_events())

    def test_hold_with_cancel_or_replace_notifies_and_keep_only_is_quiet(self):
        set_subscription(self.s.conn,'codex:live_zheshang',True)
        view=self.saved();events=notification_events(self.s.conn,'codex',view)
        self.assertEqual(events[0]['notification_reasons'],['daily_first'])
        view=self.saved();self.assertEqual(notification_events(self.s.conn,'codex',view),[])
        view=self.saved(self.value('cancel'));events=notification_events(self.s.conn,'codex',view)
        self.assertEqual(len(events),1);self.assertIn('撤单建议',events[0]['title'])
        m=object.__new__(Monitor);m.settings=Settings();m.store=self.s;m.notifier=Mock();m.notifier.send.return_value=True;m.dispatch(events)
        view=self.saved(self.value('cancel'));self.assertEqual(notification_events(self.s.conn,'codex',view),[])
        value=self.value('replace',review_conditions=[self.condition()]);value['order_management'][0]['replacement']={'price_cny':848.}
        view=self.saved(value);events=notification_events(self.s.conn,'codex',view)
        self.assertIn('改单建议',events[0]['title']);self.assertIn('修改后',events[0]['body']);self.assertIn('什么时候重新分析',events[0]['body'])
        view=self.saved();events=notification_events(self.s.conn,'codex',view)
        self.assertIn('挂单处理建议更新',events[0]['title'])

    def test_invalid_order_management_never_produces_a_manual_action_notification(self):
        value=self.value('cancel');value['order_management'][0]['order_key']='b'*24
        view=self.saved(value);self.assertEqual(notification_events(self.s.conn,'codex',view),[])

    def test_combo_expiry_only_preserves_all_terms_without_reusing_frozen_quantity(self):
        self.order.update(kind='take_profit_stop_loss',price_cny=880.,loss_price_cny=830.,
                          status='partially_filled',filled_grams=None)
        self.data['sellable_grams']=0.
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        value=self.value('replace');value['order_management'][0]['replacement']={'expires_at':(NOW+timedelta(hours=8)).isoformat()}
        view=self.saved(value);entry=self.latest();item=entry['order_management'][0]
        self.assertEqual(entry['checks'],[])
        for field in ('kind','action','grams','price_cny','loss_price_cny'):
            self.assertEqual(item['effective_replacement'][field],self.order[field])
        events=notification_events(self.s.conn,'codex',view)
        self.assertEqual(len(events),1);self.assertIn('止盈 ≥ 880',events[0]['body']);self.assertIn('止损 ≤ 830',events[0]['body'])
        value['order_management'][0]['replacement']['price_cny']=879.
        self.saved(value);self.assertEqual(self.latest()['order_management'][0]['state'],'review_required')

    def test_partial_validation_notifies_only_safe_parts_and_dispatches_once(self):
        from monitor.notification_control import selected_events
        set_subscription(self.s.conn,'codex:live_zheshang',True)
        value=self.value('replace',grams=2.,price_condition='reference',price_cny=855.,
                         reason='UNSAFE_MIXED_REASON',risk_note='UNSAFE_MIXED_RISK',review_conditions=[self.condition()])
        value['action']='sell'
        value['order_management'][0]['replacement']={'grams':100.,'price_cny':848.}
        view=self.saved(value);entry=self.latest()
        self.assertEqual(entry['status'],'review_required');self.assertEqual(entry['action_status'],'current')
        self.assertEqual(entry['order_management'][0]['state'],'review_required')
        self.assertEqual(entry['review_conditions'][0]['monitoring']['status'],'monitoring')
        events=notification_events(self.s.conn,'codex',view);self.assertEqual(len(events),1)
        body=events[0]['body'];self.assertIn('2克',body);self.assertIn('已通过独立校验',body)
        for unsafe in ('100克','UNSAFE_MIXED_REASON','UNSAFE_MIXED_RISK','建议改单'):self.assertNotIn(unsafe,body)
        self.assertEqual(selected_events(self.s.conn,events),events)
        m=object.__new__(Monitor);m.settings=Settings();m.store=self.s;m.notifier=Mock();m.notifier.send.return_value=True
        m.dispatch(events);m.dispatch(notification_events(self.s.conn,'codex',view));self.assertEqual(m.notifier.send.call_count,1)
        value['price_cny']=854.5
        view=self.saved(value);self.assertEqual(notification_events(self.s.conn,'codex',view),[])
        # Account-level overcommit cannot be bypassed by removing a bad local item.
        value['grams']=10.
        view=self.saved(value);self.assertEqual(self.latest()['action_status'],'review_required')
        self.assertEqual(notification_events(self.s.conn,'codex',view),[])
        value['grams']=2.;value['order_management'][0]['replacement']={'grams':3.,'price_cny':848.}
        view=self.saved(value);events=notification_events(self.s.conn,'codex',view)
        self.assertEqual(len(events),1);self.assertIn('卖出建议＋改单建议',events[0]['title'])
        self.assertIn('这次怎么做：卖出 2克',events[0]['body'])

    def test_unrecognized_global_checks_keep_notifications_blocked_and_history_intact(self):
        value=self.value(grams=2.,price_condition='reference',price_cny=855.);value['action']='sell'
        view=self.saved(value);row=self.s.conn.execute('SELECT id,advice_json FROM jd_live_advice WHERE view_id=?',(view,)).fetchone()
        raw=json.loads(row[1]);raw['checks']=['未知校验失败'];raw['order_management'][0]['checks']=[]
        with self.s.conn:self.s.conn.execute('UPDATE jd_live_advice SET advice_json=? WHERE id=?',(json.dumps(raw),row[0]))
        self.assertEqual(notification_events(self.s.conn,'codex',view),[])
        self.assertEqual(self.latest()['checks'],['未知校验失败'])

    def test_cancel_recommendation_does_not_release_actual_reserved_holdings(self):
        value=self.value('cancel',grams=10.,price_condition='reference',price_cny=855.);value['action']='sell'
        view=self.saved(value);self.assertEqual(self.latest()['action_status'],'review_required')
        self.assertEqual(notification_events(self.s.conn,'codex',view),[])

    def test_partial_valid_proposal_survives_mobile_summary_and_invalid_management(self):
        from monitor.mobile_data import live_summary,scoped_data
        from monitor.notification_control import selected_events
        set_subscription(self.s.conn,'codex:live_zheshang',True)
        draft={'kind':'limit_sell','grams':2.,'price_cny':880.,'expires_at':(NOW+timedelta(hours=8)).isoformat(),'reason':'分批减仓'}
        value=self.value('replace',suggested_orders=[draft]);value['order_management'][0]['replacement']={'grams':100.}
        view=self.saved(value);entry=self.latest()
        summary=live_summary(accounts(self.s.conn,NOW)[0])['advice_summary'][0]
        self.assertEqual(summary['action_status'],'current');self.assertEqual(summary['suggested_order_count'],1)
        scoped={};scoped_data(self.s.conn,Settings(),scoped,'strategies','live/zheshang/orders',{},None,None,None)
        self.assertEqual(scoped['live_account']['advice'][0]['action_status'],'current')
        events=notification_events(self.s.conn,'codex',view);self.assertEqual(len(events),1)
        self.assertIn('条件单建议',events[0]['title'])
        # A retry must still stop when the source account changes.
        self.data['cash_cny']=102.;record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        self.assertEqual(selected_events(self.s.conn,events),[])

    def test_all_conflicting_management_items_are_excluded(self):
        value=self.value('cancel');value['order_management'].append({**value['order_management'][0],'action':'keep'})
        self.saved(value);self.assertTrue(all(i['checks'] for i in self.latest()['order_management']))

    def fresh_at(self,now):
        self.price(855,(now-NOW).total_seconds())
        self.data['component_times']['pending_orders']=now.isoformat()
        record_success(self.s.conn,'zheshang',self.data,now.isoformat())

    def expiry_events(self):return [e for e in read(self.s.conn,'codex')['pending'] if e['id'].startswith('live-expired:')]

    def expiring_orders(self, now):
        from monitor.jd_live_buy_watch import pending_events
        from monitor.jd_live_expiry import ORDER_EXPIRY_PREFIX
        return [e for e in pending_events(self.s.conn, 'codex', now) if e['id'].startswith(ORDER_EXPIRY_PREFIX)]

    def test_order_expiry_review_once_per_deadline_across_reports_and_restart(self):
        deadline = NOW + timedelta(minutes=30, seconds=1)
        self.order['expires_at'] = deadline.isoformat()
        self.fresh_at(NOW)
        self.saved(self.value(valid_for_minutes=None))
        request_reviews(self.s, NOW)
        self.assertEqual(self.expiring_orders(NOW), [])
        at = NOW + timedelta(seconds=1)
        request_reviews(self.s, at, after_sync=True)
        request_reviews(self.s, at)
        event, = self.expiring_orders(at)
        self.assertEqual(event['min_gap_minutes'], 0)
        self.assertEqual(event['data']['order_key'], KEY)
        self.assertEqual(event['data']['expires_at'], deadline.isoformat())
        self.assertIn('续挂', event['data']['review'])
        self.assertIsNone(self.s.get_state('jd_desktop_review'))
        self.cover()
        self.saved(self.value(valid_for_minutes=None), at)
        self.s.conn.close()
        self.s = Store(self.path)
        request_reviews(self.s, at)
        self.assertEqual(self.expiring_orders(at), [])
        self.data['pending_orders']['records'][0]['expires_at'] = (deadline + timedelta(days=1)).isoformat()
        at += timedelta(days=1)
        self.fresh_at(at)
        request_reviews(self.s, at)
        renewed, = self.expiring_orders(at)
        self.assertNotEqual(renewed['id'], event['id'])

    def expired_buy(self):
        self.order.update(kind='limit_buy', action='buy', price_condition='at_or_below',
                          expires_at=NOW.isoformat(), expires_at_precision='second')
        self.fresh_at(NOW)
        self.saved(self.value(valid_for_minutes=None))

    def quote_review(self, seconds, buy, sell=855.):
        at = NOW + timedelta(seconds=seconds)
        self.price(sell, seconds, buy)
        self.data['component_times']['pending_orders'] = at.isoformat()
        record_success(self.s.conn,'zheshang',self.data,at.isoformat())
        request_reviews(self.s, at)
        return self.expiring_orders(at)

    def test_post_expiry_recovery_survives_order_removal_and_is_covered_once(self):
        self.expired_buy()
        self.assertEqual(self.quote_review(60, 849), [])
        self.assertEqual(self.quote_review(120, 851), [])
        event, = self.quote_review(180, 852)
        self.assertIn('触价回升', event['reason'])
        self.assertIn('recovery:', event['id'])
        self.data['pending_orders'].update(records=[], total_count=0)
        self.data['pending_order_count'] = 0
        self.assertEqual(self.quote_review(240, 853), [event])
        now = NOW + timedelta(seconds=240)
        source = model_input(self.s.conn,now)['accounts']['zheshang']
        facts = source['previous_advice'][0]['strategy_review']['post_expiry_buy_recovery']
        self.assertEqual(facts['touch_buy_cny'], 849)
        self.assertEqual(facts['above_limit_samples'], 3)
        self.assertFalse(facts['still_listed'])
        self.assertEqual(facts['rebound_pct'], round(400/849, 3))
        self.assertIsNone(self.s.get_state('jd_desktop_review'))
        self.cover()
        self.saved(self.value(order_management=[]),now)
        self.s.conn.close()
        self.s = Store(self.path)
        self.assertEqual(self.quote_review(300, 854), [])
        self.assertEqual(self.quote_review(360, 849), [])
        self.assertEqual(self.quote_review(420, 851), [])
        self.assertEqual(self.quote_review(480, 852), [])

    def test_recovery_needs_buy_side_touch_after_deadline_and_continuous_samples(self):
        self.expired_buy()
        self.assertEqual(self.quote_review(0, 849), [])
        self.assertEqual(self.quote_review(60, 851, sell=849), [])
        self.assertEqual(self.quote_review(120, 852), [])
        self.assertEqual(self.quote_review(180, 850), [])
        self.assertEqual(self.quote_review(370, 851), [])
        self.assertEqual(self.quote_review(430, 852), [])
        self.assertEqual(self.quote_review(490, 850), [])
        self.assertEqual(self.quote_review(550, 851), [])
        self.assertEqual(len(self.quote_review(610, 852)), 1)
        self.assertEqual(self.quote_review(670, 849), [])

    def test_minute_precision_excludes_touches_during_last_displayed_minute(self):
        deadline = NOW.replace(second=0, microsecond=0) + timedelta(minutes=1)
        self.order.update(kind='limit_buy', action='buy', price_condition='at_or_below',
                          expires_at=deadline.isoformat(), expires_at_precision='minute')
        self.fresh_at(NOW)
        self.saved(self.value(valid_for_minutes=None))
        offset = (deadline-NOW).total_seconds()
        self.assertEqual(self.quote_review(offset+59, 849), [])
        self.assertEqual(self.quote_review(offset+60, 851), [])
        self.assertEqual(self.quote_review(offset+120, 852), [])
        self.assertEqual(self.quote_review(offset+180, 850), [])
        self.assertEqual(self.quote_review(offset+240, 851), [])
        self.assertEqual(len(self.quote_review(offset+300, 852)), 1)

    def test_recovery_pruned_for_fill_new_buy_or_incomplete_snapshot(self):
        self.expired_buy()
        self.quote_review(60, 849)
        self.quote_review(120, 851)
        self.assertEqual(len(self.quote_review(180, 852)), 1)
        original = copy.deepcopy(self.data)
        for change in ('grams','trade','renewed','another','partial','incomplete'):
            with self.subTest(change=change):
                self.data = copy.deepcopy(original)
                pending = self.data['pending_orders']
                order = pending['records'][0]
                if change == 'grams': self.data['total_grams'] += 5
                if change == 'trade': self.data['recent_trade'] = {'trade_id':'new-fill'}
                if change == 'renewed': order['expires_at'] = (NOW+timedelta(days=1)).isoformat()
                if change == 'another': order['order_key'] = 'c'*24
                if change == 'partial': order.update(status='partially_filled',filled_grams=1)
                if change == 'incomplete': pending['complete'] = False
                self.assertEqual(self.quote_review(240, 853), [])

    def test_two_due_orders_share_review_and_removed_or_expired_orders_are_pruned(self):
        deadline = NOW + timedelta(seconds=90)
        self.order.update(expires_at=deadline.isoformat(), kind='take_profit_stop_loss', loss_price_cny=795.)
        buy = {**self.order, 'kind':'limit_buy', 'action':'buy', 'order_key':'b'*24,
               'price_cny':840., 'loss_price_cny':None, 'price_condition':'at_or_below',
               'status':'partially_filled', 'filled_grams':1.}
        self.data['pending_orders'].update(records=[self.order, buy], total_count=2)
        self.data['pending_order_count'] = 2
        self.fresh_at(NOW)
        request_reviews(self.s, NOW)
        events = self.expiring_orders(NOW)
        self.assertEqual({e['data']['order_key'] for e in events}, {KEY, buy['order_key']})
        self.assertEqual(len({e['reason'] for e in events}), 1)
        self.data['pending_orders'].update(records=[self.order], total_count=1)
        self.data['pending_order_count'] = 1
        self.fresh_at(NOW)
        remaining, = self.expiring_orders(NOW)
        self.assertEqual(remaining['data']['order_key'], KEY)
        self.assertEqual(self.expiring_orders(deadline), [])
        request_reviews(self.s, deadline)
        self.assertEqual(self.expiring_orders(deadline), [])

    def test_order_expiry_review_requires_current_complete_pending_list(self):
        deadline = (NOW + timedelta(minutes=15)).isoformat()
        for changes in ({'status':'filled'}, {'status':'cancelled'}, {'expires_at':None},
                        {'expires_at':NOW.isoformat()}, {'expires_at':'invalid'}):
            self.order.update(status='pending', expires_at=deadline)
            self.order.update(changes)
            record_success(self.s.conn, 'zheshang', self.data, NOW.isoformat())
            request_reviews(self.s, NOW)
            self.assertEqual(self.expiring_orders(NOW), [])
        self.order['expires_at'] = deadline
        self.data['pending_orders']['complete'] = False
        self.fresh_at(NOW)
        request_reviews(self.s, NOW)
        self.assertEqual(self.expiring_orders(NOW), [])
        self.data['pending_orders']['complete'] = True
        self.fresh_at(NOW)
        request_reviews(self.s, NOW)
        self.assertEqual(len(self.expiring_orders(NOW)), 1)
        self.data['pending_orders']['records'][0]['expires_at'] = (NOW + timedelta(days=1)).isoformat()
        self.fresh_at(NOW)
        self.assertEqual(self.expiring_orders(NOW), [])

    def test_expiry_review_persists_across_rounds_restart_and_does_not_extend_validity(self):
        value=self.value(review_conditions=[self.condition()],valid_for_minutes=15)
        self.saved(value)
        for minutes in (16,32,48):
            now=NOW+timedelta(minutes=minutes);self.fresh_at(now);request_reviews(self.s,now)
            if minutes==16:self.assertEqual(len(self.expiry_events()),1)
            else:self.assertEqual(self.expiry_events(),[])
            self.assertEqual(self.latest(now)['status'],'expired')
            self.assertEqual(self.latest(now)['review_conditions'][0]['monitoring']['status'],'expired')
            self.cover();value['price_cny']=855+minutes/100;value['reason']='解释更新'
            self.saved(value,now)
            self.s.conn.close();self.s=Store(self.path)
        # A different review threshold is a real plan transition and gets its own expiry.
        now=NOW+timedelta(minutes=49);self.fresh_at(now)
        changed=self.value(review_conditions=[self.condition(price_cny=840.)],valid_for_minutes=15)
        self.saved(changed,now);request_reviews(self.s,now)
        now+=timedelta(minutes=16);self.fresh_at(now);request_reviews(self.s,now)
        self.assertEqual(len(self.expiry_events()),1);self.cover()
        # Returning to a previous plan is a new consecutive phase, not suppressed forever.
        self.saved(value,now);request_reviews(self.s,now)
        now+=timedelta(minutes=16);self.fresh_at(now);request_reviews(self.s,now)
        self.assertEqual(len(self.expiry_events()),1)

    def test_expiry_review_account_and_generation_changes_start_new_phase(self):
        value=self.value(review_conditions=[self.condition()],valid_for_minutes=15);self.saved(value)
        now=NOW+timedelta(minutes=16);self.fresh_at(now);request_reviews(self.s,now);self.cover()
        self.data['cash_cny']=101.;record_success(self.s.conn,'zheshang',self.data,now.isoformat())
        request_reviews(self.s,now);self.assertEqual(self.expiry_events(),[]);self.cover()
        self.saved(value,now)
        now+=timedelta(minutes=16);self.fresh_at(now);request_reviews(self.s,now)
        self.assertEqual(len(self.expiry_events()),1);self.cover()
        self.s.set_state('model_control:codex',{'enabled':True,'generation':2,'changed_at':None})
        request_reviews(self.s,now);self.assertEqual(len(self.expiry_events()),1)

    def test_expiry_collector_monitor_race_keeps_one_event_and_persistent_marker(self):
        import threading
        from monitor.jd_live_expiry import request_expiry_review
        self.saved(self.value(review_conditions=[self.condition()],valid_for_minutes=15))
        now=NOW+timedelta(minutes=16);self.fresh_at(now)
        account=accounts(self.s.conn,now)[0];entry=account['advice'][0]
        barrier=threading.Barrier(2);errors=[]
        def run():
            store=Store(self.path)
            try:barrier.wait(timeout=5);request_expiry_review(store,account,entry,now)
            except Exception as error:errors.append(error)
            finally:store.conn.close()
        threads=[threading.Thread(target=run) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(timeout=10)
        self.assertEqual(errors,[]);self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(len(self.expiry_events()),1)

    def test_expiry_uses_declared_cash_revision_and_waits_until_login_is_verified(self):
        from monitor.jd_live_expiry import request_expiry_review
        from monitor.jd_live_readonly import declare_full_position,record_failure
        self.data['cash_cny']=None
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        declare_full_position(self.s.conn,'zheshang',NOW.isoformat())
        self.saved(self.value(review_conditions=[self.condition()],valid_for_minutes=15))
        now=NOW+timedelta(minutes=16)
        self.fresh_at(now)
        account=accounts(self.s.conn,now)[0];entry=account['advice'][0]
        self.assertEqual(account['cash_source'],'user_declared_full_position')
        record_failure(self.s.conn,'zheshang','login_required',now.isoformat())
        request_expiry_review(self.s,account,entry,now)
        self.assertEqual(self.expiry_events(),[])
        self.fresh_at(now)
        request_expiry_review(self.s,account,entry,now)
        self.assertEqual(len(self.expiry_events()),1)

    def test_model_input_keeps_compact_structured_previous_advice(self):
        self.saved(self.value(review_conditions=[self.condition()]))
        previous=model_input(self.s.conn,NOW)['accounts']['zheshang']['previous_advice'][0]
        self.assertEqual(previous['order_management'][0]['action'],'keep')
        self.assertEqual(previous['review_conditions'][0]['price_cny'],850)
        self.assertNotIn('input_order',previous['order_management'][0])

    def test_bank_cost_comparison_requires_fresh_bank_quote_and_known_bank_fee(self):
        self.data['sell_fee_rate']=.004;record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        account=model_input(self.s.conn,NOW)['accounts']['zheshang']
        value=account['position_comparison']
        self.assertEqual(value['net_sell_price_cny'],851.58)
        self.assertAlmostEqual(value['position_liquidation_cny'],round(account['total_grams']*851.58,2))
        self.data['sell_fee_rate']=None;record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        self.assertNotIn('position_comparison',model_input(self.s.conn,NOW)['accounts']['zheshang'])
        self.data['sell_fee_rate']=.004;self.data['quote']['quoted_at']=(NOW-timedelta(minutes=10)).isoformat()
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        self.assertNotIn('position_comparison',model_input(self.s.conn,NOW)['accounts']['zheshang'])

    def test_partial_fill_replacement_uses_remaining_quantity_and_overcommit_is_flagged(self):
        self.order.update(status='partially_filled',filled_grams=2.)
        record_success(self.s.conn,'zheshang',self.data,NOW.isoformat())
        value=self.value('replace');value['order_management'][0]['replacement']={'price_cny':848}
        self.saved(value);item=self.latest()['order_management'][0]
        self.assertEqual(item['effective_replacement']['grams'],3)
        self.assertFalse(item['checks'])
        value=self.value(action='keep',grams=10.)
        value['action']='sell';self.saved(value)
        self.assertTrue(any('合计超过' in c for c in self.latest()['checks']))

    def test_duplicate_conditions_and_unknown_condition_order_are_not_activated(self):
        self.saved(self.value(review_conditions=[self.condition(),self.condition()]))
        self.assertEqual(self.latest()['status'],'review_required')
        self.price(849,10);request_reviews(self.s,NOW+timedelta(seconds=10));self.assertFalse(self.price_events())
        self.saved(self.value(review_conditions=[self.condition(order_key='b'*24)]))
        self.assertEqual(self.latest()['status'],'review_required')

    def test_disabled_model_has_no_price_events_and_reenable_uses_new_generation(self):
        from monitor.controls import set_enabled
        value=self.value(review_conditions=[self.condition()]);self.saved(value)
        set_enabled(self.s.conn,'codex',False);self.price(849,10)
        request_reviews(self.s,NOW+timedelta(seconds=10));self.assertFalse(self.price_events())
        set_enabled(self.s.conn,'codex',True)
        reopened=max(NOW+timedelta(seconds=20),datetime.now(timezone.utc)+timedelta(seconds=1))
        self.price(849,(reopened-NOW).total_seconds())
        self.saved(value,reopened)
        request_reviews(self.s,reopened);self.assertEqual(len(self.price_events()),1)

    def test_collector_and_monitor_race_preserves_one_event_and_its_trigger_state(self):
        import threading
        from monitor.jd_live_conditions import monitor_prices
        self.saved(self.value(review_conditions=[self.condition()]))
        self.price(850,10);now=NOW+timedelta(seconds=10)
        account=accounts(self.s.conn,now)[0];value=account['advice'][0]
        barrier=threading.Barrier(2);errors=[]
        def run():
            store=Store(self.path)
            try:
                barrier.wait(timeout=5);monitor_prices(store,account,value,now)
            except Exception as error:errors.append(error)
            finally:store.conn.close()
        threads=[threading.Thread(target=run) for _ in range(2)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(timeout=10)
        self.assertFalse(any(thread.is_alive() for thread in threads));self.assertEqual(errors,[])
        self.assertEqual(len(self.price_events()),1)
        state=self.latest(now)['review_conditions'][0]['monitoring']
        self.assertEqual(state['status'],'queued');self.assertIsNotNone(state['triggered_at'])
