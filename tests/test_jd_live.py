import copy
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from monitor.config import Settings
from monitor.store import Store
from monitor.jd_live_readonly import ensure_schema,parse_account,record_success,record_failure,accounts,model_input,PRODUCTS,declare_full_position
from monitor.jd_live_advice import LiveAdviceSet,save
from monitor.jd_live_sync import ReadonlyClient,QUERY_PATHS,refresh,request_refresh
from monitor.controls import set_enabled

NOW=datetime.now(timezone.utc)
def payload(bank='zheshang'):
    sku,name,_=PRODUCTS[bank]
    return {'success':True,'resultCode':0,'resultData':{'datas':{'login':True,
        'goldProductInfo':{'productSku':int(sku),'productName':name,'sellRate':.4},
        'goldStockStat':{'productSku':sku,'totalGram':12.5,'availableGram':10,'frozenGram':2.5,
            'avgCostPrice':1100,'totalIncome':-2000,'jrid':'private-id','goldAccount':'private-account'}}}}
def advice():return {'action':'sell','grams':5,'price_condition':'at_or_above','price_cny':850,
                     'valid_for_minutes':60,'reason':'测试建议','risk_note':'需要用户自行确认'}

class LiveAccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'test.db');self.c=self.store.conn;ensure_schema(self.c)
    def tearDown(self):self.c.close();self.tmp.cleanup()
    def test_identity_numeric_boundary_and_private_fields(self):
        for bank in PRODUCTS:
            result=parse_account(bank,payload(bank));self.assertEqual(result['sell_fee_rate'],.004)
            self.assertIsNone(result['cash_cny']);self.assertIsNone(result['orders'])
            self.assertNotIn('private',json.dumps(result))
        bad=payload();bad['resultData']['datas']['login']=False
        with self.assertRaises(PermissionError):parse_account('zheshang',bad)
        with self.assertRaises(ValueError):parse_account('minsheng',payload())
        for value in (float('nan'),float('inf'),-1,True):
            bad=payload();bad['resultData']['datas']['goldStockStat']['totalGram']=value
            with self.assertRaises(ValueError):parse_account('zheshang',bad)
        bad=payload();bad['resultData']['datas']['goldStockStat']['availableGram']=20
        with self.assertRaises(ValueError):parse_account('zheshang',bad)
    def test_failed_refresh_keeps_last_good_and_does_not_fake_zero(self):
        record_success(self.c,'zheshang',parse_account('zheshang',payload()),NOW.isoformat())
        self.assertTrue(accounts(self.c,NOW)[0]['connected'])
        self.assertEqual(accounts(self.c,NOW+timedelta(minutes=31))[0]['status'],'stale')
        record_failure(self.c,'zheshang','login_required',NOW.isoformat())
        row=accounts(self.c,NOW)[0]
        self.assertEqual(row['total_grams'],12.5);self.assertFalse(row['connected'])
        self.assertIsNone(row['cash_cny']);self.assertIsNone(accounts(self.c,NOW)[1]['total_grams'])
        self.assertEqual(model_input(self.c,NOW)['accounts']['zheshang']['status'],'login_required')

    def test_holding_pnl_uses_bank_quote_and_cost_not_cumulative_income(self):
        raw=payload();raw['resultData']['datas']['goldStockStat']['newAvgPrice']=1090
        data=parse_account('zheshang',raw)
        self.assertEqual(data['average_cost_cny'],1090)
        self.assertIsNone(data['holding_pnl_cny'])
        data.update(holding_pnl_cny=999999,quote={'buy_price_cny':850,'sell_price_cny':850,'quoted_at':NOW.isoformat()})
        record_success(self.c,'zheshang',data,NOW.isoformat())
        row=accounts(self.c,NOW)[0]
        self.assertEqual(row['holding_pnl_cny'],-3000)

    def test_model_uses_fresh_bank_buy_quote_and_its_own_fee_for_break_even(self):
        data=parse_account('zheshang',payload())
        data['quote']={'buy_price_cny':852,'sell_price_cny':851,'quoted_at':NOW.isoformat()}
        record_success(self.c,'zheshang',data,NOW.isoformat())
        fresh=model_input(self.c,NOW)['accounts']['zheshang']
        self.assertEqual(fresh['new_buy_break_even_sell_cny'],round(852/.996,2))
        stale=model_input(self.c,NOW+timedelta(minutes=4))['accounts']['zheshang']
        self.assertNotIn('new_buy_break_even_sell_cny',stale)
        data['sell_fee_rate']=None
        record_success(self.c,'zheshang',data,NOW.isoformat())
        unknown=model_input(self.c,NOW)['accounts']['zheshang']
        self.assertNotIn('new_buy_break_even_sell_cny',unknown)

    def test_new_buy_budget_reserves_all_pending_buys_before_limiting_prompt_details(self):
        data=parse_account('zheshang',payload())
        orders=[{'order_key':f'{i:024x}','action':'buy','kind':'limit_buy','status':'pending',
                 'grams':2,'price_cny':800} for i in range(1,7)]
        data.update(cash_cny=15000,cash_source='jd_electronic_account_api',
                    quote={'buy_price_cny':850,'sell_price_cny':850,'quoted_at':NOW.isoformat()},
                    coverage={'pending_orders':'available'},component_times={'pending_orders':NOW.isoformat()},
                    pending_order_count=6,pending_orders={'records':orders,'total_count':6,'complete':True})
        record_success(self.c,'zheshang',data,NOW.isoformat())
        inputs=model_input(self.c,NOW)
        account=inputs['accounts']['zheshang']
        self.assertEqual(len(account['pending_orders']['records']),5)
        self.assertEqual(account['new_buy_capacity_at_input'],{'cash_after_buy_orders_cny':5400,'cash_limited_grams':6.35,
            'buy_cost_pct':round(9600/25625*100,4),'free_cash_pct':round(5400/25625*100,4),
            'pending_buy_exposure':{'grams':12,'cost_cny':9600}})
        save(self.c,'codex',1,{'zheshang':{**advice(),'action':'buy','grams':6.36,
             'price_cny':849,'price_condition':'reference'}},inputs,NOW)
        current=accounts(self.c,NOW)[0]['advice'][0]
        self.assertIn('新增买入与待成交买单的预算合计超过本户可用资金',current['checks'])
        self.assertEqual(current['action_status'],'review_required')
        sizing,=current['buy_sizing_at_input']
        self.assertEqual(sizing['combined_buys']['total_buy_grams'],18.36)
        self.assertFalse(sizing['combined_buys']['cash_covers_all'])
        save(self.c,'codex',2,{'zheshang':{**advice(),'action':'buy','grams':6.36,
             'price_cny':849,'price_condition':'at_or_below'}},inputs,NOW)
        current=accounts(self.c,NOW)[0]['advice'][0]
        self.assertNotIn('新增买入与待成交买单的预算合计超过本户可用资金',current['checks'])

        data['pending_orders']['complete']=False
        record_success(self.c,'zheshang',data,NOW.isoformat())
        self.assertNotIn('new_buy_capacity_at_input',model_input(self.c,NOW)['accounts']['zheshang'])

    def test_live_prompt_splits_current_gold_pending_buys_and_unreserved_cash_once(self):
        from monitor.ai_inputs import compact_context, without_live_horizon_anchors
        data=parse_account('zheshang',payload())
        pending={'order_key':'b'*24,'action':'buy','kind':'limit_buy','status':'partially_filled',
                 'grams':5,'filled_grams':2,'price_cny':750}
        sell={'order_key':'c'*24,'action':'sell','kind':'limit_sell','status':'pending','grams':4,'price_cny':830}
        data.update(cash_cny=15000,cash_source='jd_electronic_account_api',
                    quote={'buy_price_cny':801,'sell_price_cny':800,'quoted_at':NOW.isoformat()},
                    coverage={'pending_orders':'available'},component_times={'pending_orders':NOW.isoformat()},
                    pending_order_count=2,pending_orders={'records':[pending,sell],'total_count':2,'complete':True})
        def inputs():
            record_success(self.c,'zheshang',data,NOW.isoformat())
            ctx=compact_context({'live_readonly_accounts':model_input(self.c,NOW)})
            return without_live_horizon_anchors(ctx)['live_readonly_accounts']['accounts']['zheshang']
        account=inputs()
        budget=account['new_buy_capacity_at_input']
        self.assertEqual((account['position_pct'],budget['buy_cost_pct'],budget['free_cash_pct']),(40,9,51))
        self.assertEqual(budget['cash_after_buy_orders_cny'],12750)
        pending['filled_grams']=None
        self.assertNotIn('new_buy_capacity_at_input',inputs())

    def test_advice_expiry_account_revision_and_model_switch(self):
        data=parse_account('zheshang',payload());record_success(self.c,'zheshang',data,NOW.isoformat())
        inputs=model_input(self.c,NOW);value=LiveAdviceSet(zheshang={**advice(),
            'position_path':{'target_position_pct':None,'boundary_scenario_index':None,'exit_scope':'plan','continuation':'按新账户快照重评，尚无可量化边界。'}}).model_dump()
        save(self.c,'codex',1,value,inputs,NOW);self.c.commit()
        row=accounts(self.c,NOW)[0];self.assertEqual(row['advice'][0]['status'],'current')
        self.assertEqual(accounts(self.c,NOW+timedelta(minutes=61))[0]['advice'][0]['status'],'expired')
        data['total_grams']=15;record_success(self.c,'zheshang',data,NOW.isoformat())
        self.assertEqual(accounts(self.c,NOW)[0]['advice'][0]['status'],'account_changed')
        set_enabled(self.c,'codex',False);self.assertEqual(accounts(self.c,NOW)[0]['advice'],[])
        set_enabled(self.c,'codex',True);self.assertEqual(accounts(self.c,NOW)[0]['advice'],[])
    def test_invalid_sell_is_marked_for_manual_review_not_executed(self):
        record_success(self.c,'zheshang',parse_account('zheshang',payload()),NOW.isoformat())
        value=advice();value['grams']=100
        save(self.c,'codex',1,{'zheshang':value},model_input(self.c,NOW),NOW);self.c.commit()
        row=accounts(self.c,NOW)[0]
        self.assertIn('超过',row['advice'][0]['checks'][0]);self.assertFalse(row['order_submission_enabled'])
        self.assertEqual(self.c.execute('select count(*) from paper_trades').fetchone()[0],0)
    def test_refresh_read_only_routes_and_optional_failures(self):
        client=Mock()
        def query(op,bank):
            if op in ('indexData','indexDataStd'):return payload(bank)
            raise ValueError('component unavailable')
        client.query.side_effect=query;refresh(self.store,client)
        for row in accounts(self.c):
            self.assertTrue(row['connected']);self.assertIsNone(row['pending_order_count'])
        methods={c.args[0] for c in client.query.call_args_list}
        self.assertEqual(methods,{'indexData','indexDataStd','quote','recent_trade','pending_count','pending_orders','order_records','holding_details','closed_positions','cash_balance'})
        http=ReadonlyClient();http.session=Mock()
        http.session.post.return_value.status_code=200
        http.session.post.return_value.json.return_value=payload()
        http.query('indexDataStd','zheshang')
        call=http.session.post.call_args
        self.assertFalse(call.kwargs['allow_redirects']);self.assertIn('/indexDataStd',call.args[0])
        with self.assertRaises(KeyError):http.query('submitOrder','zheshang')
        self.assertEqual(http.session.post.call_count,1)
    def test_refresh_requests_coalesce(self):
        self.assertEqual(request_refresh(self.c),request_refresh(self.c))

    def test_user_declared_cash_is_not_api_cash_and_expires_on_trade_change(self):
        data=parse_account('zheshang',payload());record_success(self.c,'zheshang',data,NOW.isoformat())
        self.assertIsNone(accounts(self.c,NOW)[0]['cash_cny'])
        declare_full_position(self.c,'zheshang',NOW.isoformat())
        row=accounts(self.c,NOW)[0]
        self.assertEqual(row['cash_cny'],0);self.assertEqual(row['position_pct'],100)
        self.assertEqual(row['cash_source'],'user_declared_full_position')
        self.assertEqual(model_input(self.c,NOW)['risk_profile']['key'],'high')
        original=copy.deepcopy(data);data['quote']={'buy_price_cny':850,'sell_price_cny':850,'quoted_at':NOW.isoformat()}
        record_success(self.c,'zheshang',data,NOW.isoformat())
        self.assertEqual(accounts(self.c,NOW)[0]['cash_cny'],0)
        data['total_grams']=10;data['sellable_grams']=7.5;record_success(self.c,'zheshang',data,NOW.isoformat())
        self.assertIsNone(accounts(self.c,NOW)[0]['cash_cny'])
        record_success(self.c,'zheshang',original,NOW.isoformat())
        self.assertIsNone(accounts(self.c,NOW)[0]['cash_cny'])

class LiveModelIntegrationTests(unittest.TestCase):
    @patch('monitor.execution.trading_session',return_value={'is_open':True})
    def test_existing_analysis_round_saves_separate_manual_advice(self,_session):
        import test_risk_accounts as fixtures
        from monitor.ai import RiskAccountResult
        from test_autonomous import response
        fixture=fixtures.RiskAccountTests();fixture.setUp()
        try:
            c=fixture.m.store.conn;record_success(c,'zheshang',parse_account('zheshang',payload()))
            context={'snapshot_at':fixture.snap['ts'].isoformat(),'xauusd':4000,
                'trading_accounts':fixture.m.portfolios.input('codex',fixture.snap['execution_quote']),
                'live_readonly_accounts':model_input(c)}
            base=response().model_dump();base.update(account_decisions=fixture.decisions(),live_account_advice={'zheshang':advice()})
            result=RiskAccountResult(**base)
            before=c.execute('select count(*) from ai_portfolio_fills').fetchone()[0]
            fixture.a._run_codex=Mock(return_value=('notes',[],result))
            output=fixture.a.analyze(context,'test',run_id='live-test')
            self.assertIsNotNone(output);self.assertEqual(len(output['account_decisions']),6)
            self.assertEqual(c.execute('select count(*) from jd_live_advice').fetchone()[0],1)
            self.assertEqual(c.execute('select count(*) from ai_portfolio_fills').fetchone()[0],before)
            self.assertFalse(accounts(c)[0]['order_submission_enabled'])
            sent=fixture.a._run_codex.call_args.args[0]
            self.assertIn('live_readonly_accounts',sent)
            self.assertNotIn('private',json.dumps(sent['live_readonly_accounts']))
        finally:fixture.tearDown()

class LiveDashboardTests(unittest.TestCase):
    @patch('monitor.execution.trading_session',return_value={'is_open':True})
    def test_mobile_data_advice_and_refresh_queue(self,_session):
        import threading
        from dataclasses import replace
        import test_risk_accounts as fixtures
        from monitor.web import Handler,ThreadingHTTPServer
        from playwright.sync_api import sync_playwright
        f=fixtures.RiskAccountTests();f.setUp()
        class Local(Handler):
            password=''
            from test_dashboard_browser import STATIC as static_root
            def log_message(self,*args):pass
        Local.settings=replace(f.settings,ai_trading_mode='live_only')
        server=ThreadingHTTPServer(('127.0.0.1',0),Local)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            c=f.m.store.conn
            for bank in PRODUCTS:
                data=parse_account(bank,payload(bank));data['pending_order_count']=0
                record_success(c,bank,data)
            save(c,'codex',1,{'zheshang':advice()},model_input(c));c.commit()
            f.m.publish_for_web(f.snap,None)
            before=c.execute('SELECT COUNT(*) FROM ai_portfolio_fills').fetchone()[0]
            with sync_playwright() as p:
                browser=p.chromium.launch(headless=True,args=['--no-sandbox'])
                try:
                    page=browser.new_page(viewport={'width':390,'height':844});errors=[]
                    page.on('pageerror',lambda e:errors.append(str(e)))
                    root=f'http://127.0.0.1:{server.server_port}/'
                    page.goto(root+'#strategies/live')
                    page.locator('#panel-strategies[data-page-ready="true"]').wait_for()
                    self.assertEqual(page.get_by_role('combobox',name='切换银行').input_value(),'zheshang')
                    text=page.locator('#panel-strategies').inner_text()
                    self.assertIn('12.5000 克',text);self.assertNotIn('private-account',text)
                    self.assertNotIn('模拟账户',page.locator('body').inner_text())
                    with page.expect_response(lambda r:'/api/live-readonly/refresh' in r.url) as response:
                        page.get_by_role('button',name='刷新真实账户',exact=True).click()
                    self.assertEqual(response.value.status,202)
                    self.assertEqual(f.m.store.get_state('jd_live_refresh')['status'],'queued')
                    page.goto(root+'#strategies/simulation')
                    page.wait_for_url('**/#strategies/live/zheshang/holdings')
                    self.assertNotIn('模拟账户',page.locator('body').inner_text())
                    page.goto(root+'#strategies/live/zheshang/advice')
                    page.get_by_text('研究依据、仓位与风险测算',exact=True).click()
                    page.locator('[data-advice-basis]').wait_for()
                    text=page.locator('#panel-strategies').inner_text()
                    self.assertIn('关键依据',text)
                    self.assertIn('测试建议',text)
                    self.assertEqual(page.locator('[data-limit-buy-review]').count(),0)
                    self.assertEqual(page.locator('details').filter(has_text='查看依据与风险').count(),0)
                    page.goto(root+'#overview')
                    page.get_by_role('heading',name='最新 AI 结论',exact=True).wait_for()
                    self.assertNotIn('模拟成绩',page.locator('body').inner_text())
                    self.assertNotIn('成绩对比',page.locator('body').inner_text())
                    page.goto(root+'#notifications/settings')
                    page.get_by_text('真实账户建议',exact=True).wait_for()
                    self.assertNotIn('模拟盘',page.locator('body').inner_text())
                    self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
                    self.assertEqual(errors,[])
                finally:browser.close()
            self.assertEqual(c.execute('SELECT COUNT(*) FROM ai_portfolio_fills').fetchone()[0],before)
        finally:server.shutdown();server.server_close();thread.join();f.tearDown()

class LiveCashAndNotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/'live.db');self.c=self.store.conn;ensure_schema(self.c)
    def tearDown(self):self.c.close();self.tmp.cleanup()
    def test_two_bank_cash_fields_and_api_precedence(self):
        from monitor.jd_live_sync import parse_cash
        samples={'zheshang':{'resultData':{'errorCode':'00000','datas':{'availBalance':'12.30','balance':'20.00'}}},
                 'minsheng':{'resultData':{'datas':{'code':'DS00000','availableBalance':'45.60','totalBalance':'50.00'}}}}
        for bank in PRODUCTS:
            data=parse_account(bank,payload(bank));record_success(self.c,bank,data)
            declare_full_position(self.c,bank)
            data.update(parse_cash(samples[bank],bank));record_success(self.c,bank,data)
        rows=accounts(self.c)
        self.assertEqual([r['cash_cny'] for r in rows],[12.3,45.6])
        self.assertTrue(all(r['cash_source']=='jd_electronic_account_api' for r in rows))
        self.assertEqual(model_input(self.c)['unknown'],['完整待成交委托列表','完整成交历史'])
        with self.assertRaises(ValueError):parse_cash(samples['zheshang'],'minsheng')
    def test_cash_change_queues_new_analysis(self):
        from monitor.ai_events import read
        data=parse_account('zheshang',payload());data.update(cash_cny=10,cash_source='jd_electronic_account_api')
        record_success(self.c,'zheshang',data);save(self.c,'codex',1,{'zheshang':advice()},model_input(self.c));self.c.commit()
        self.store.set_state('ai_status:codex',{'available':True})
        client=Mock()
        def query(op,bank):
            if op in ('indexData','indexDataStd'):return payload(bank)
            if op=='cash_balance':return {'resultData':{'errorCode':'00000','datas':{'availBalance':20}}} if bank=='zheshang' else {'resultData':{'datas':{'code':'DS00000','availableBalance':30}}}
            raise ValueError('not provided')
        client.query.side_effect=query;refresh(self.store,client)
        self.assertTrue(any(e['data']['bank']=='zheshang' for e in read(self.c,'codex')['pending']))
    def test_notification_topics_dedup_expiry_and_existing_channel(self):
        from monitor.jd_live_advice import notification_events
        from monitor.notification_control import visible_subscriptions,set_subscription,selected_events
        from monitor.__main__ import Monitor
        for bank in PRODUCTS:record_success(self.c,bank,parse_account(bank,payload(bank)))
        topics=[r for r in visible_subscriptions(self.c,'risk_six_account') if ':live_' in r['key']]
        self.assertEqual(len(topics),4);self.assertTrue(all(not r['enabled'] for r in topics))
        save(self.c,'codex',1,{'zheshang':advice(),'minsheng':advice()},model_input(self.c));self.c.commit()
        events=notification_events(self.c,'codex',1);self.assertEqual(len(events),2)
        self.assertTrue(all('程序未自动下单' in e['body'] for e in events))
        self.assertEqual(selected_events(self.c,events),[])
        for bank in PRODUCTS:set_subscription(self.c,'codex:live_'+bank,True)
        m=object.__new__(Monitor);m.settings=Settings();m.store=self.store;m.notifier=Mock();m.notifier.send.return_value=True
        m.dispatch(events);m.notifier.send.assert_called_once()
        self.assertEqual(notification_events(self.c,'codex',1),[])
        save(self.c,'codex',2,{'zheshang':advice(),'minsheng':advice()},model_input(self.c));self.c.commit()
        self.assertEqual(notification_events(self.c,'codex',2),[])
        changed=advice();changed['price_cny']=860
        save(self.c,'codex',3,{'zheshang':changed},model_input(self.c));self.c.commit()
        updated=notification_events(self.c,'codex',3);self.assertEqual(len(updated),1)
        self.c.execute("UPDATE jd_live_advice SET expires_at='2000-01-01T00:00:00+00:00'");self.c.commit()
        self.assertEqual(selected_events(self.c,updated),[])
    def test_history_redaction_and_time_normalization(self):
        from monitor.jd_live_sync import parse_history
        rows={'resultData':{'datas':{'totalCount':30,'holdingList':[{'orderId':'private-id','jrid':'private-user','createTime':'2026-11-02 09:00:00','buyPrice':'850','orderGram':10}]}}}
        value=parse_history(rows,'holding_details');text=json.dumps(value)
        self.assertNotIn('private',text);self.assertEqual(value['total_count'],30)
        self.assertEqual(value['records'][0]['time'],'2026-11-02T01:00:00+00:00')
