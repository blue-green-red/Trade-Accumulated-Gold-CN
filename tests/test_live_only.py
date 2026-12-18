"""Retiring simulation must preserve ledgers and remove it from actual model requests."""
from dataclasses import replace
from pathlib import Path
import json
import unittest
from pydantic import ValidationError
from monitor.config import Settings
from monitor.ai import AIAnalyst
from monitor.ai_inputs import without_live_horizon_anchors
from monitor.autonomous import enabled,keys
from monitor.controls import daily_keys,short_labels,set_enabled
from monitor.history_access import enabled as history_enabled
from monitor.jd_live_advice import DailyLiveAdvice, LiveAdvice
from monitor.jd_live_readonly import model_input
from monitor.notification_control import topics_for_mode
from monitor.page_data import validate_page
import test_live_proposals as fixtures


class LiveOnlyTests(unittest.TestCase):
    def setUp(self):
        self.settings=replace(Settings(),ai_trading_mode='live_only')

    def test_request_has_no_simulation_instructions_schema_or_history_tool(self):
        a=AIAnalyst.__new__(AIAnalyst);a.settings=self.settings
        context={'live_readonly_accounts':{'accounts':{'zheshang':{'status':'fresh'}}}}
        request=a.analysis_system(context)
        schema=a.result_type(context).model_json_schema()
        for forbidden in ('模拟','六户','六账户','trading_accounts','account_decisions','query_account_history'):
            self.assertNotIn(forbidden,request+json.dumps(schema,ensure_ascii=False))
        self.assertIn('public_content',schema['properties'])
        self.assertIn('live_account_advice',schema['properties'])
        self.assertFalse(history_enabled(a,{'trading_accounts':{'accounts':{}}}))
        self.assertEqual(a.trading_system({'trading_accounts':{'accounts':{'high_empty':{}}}}),'')
        self.assertNotIn('account_decisions',a.result_type({'trading_accounts':{'accounts':{'high_empty':{}}}}).model_fields)
        headings=[line for line in request.splitlines() if line.startswith('# ')]
        self.assertEqual(headings,['# 任务与优先级','# 信息输入','# 交易策略','# 输出要求'])
        self.assertEqual(request.count('公众输出public_content'),1)
        before_output, output=request.split('# 输出要求')
        info=before_output.split('# 信息输入')[1].split('# 交易策略')[0]
        self.assertIn('本轮时钟取输入的now_bj，缺失时取snapshot_at',info)
        self.assertIn('历史回放也按快照当时判断',info)
        strategy_section=before_output.split('# 交易策略')[1]
        self.assertIn('防踏空比较浅回调、突破延续和趋势回踩',strategy_section)
        self.assertIn('仍等深跌须给上行复评点',strategy_section)
        self.assertIn('比较续持、部分与全部兑现',strategy_section)
        self.assertIn('到价可兑现给限价卖单',strategy_section)
        self.assertIn('失效时明确人工减仓、退出或复评',strategy_section)
        self.assertIn('可推演采样外目标',strategy_section)
        self.assertIn('独立推导目标、交易日数与失效，观望也写price_basis',strategy_section)
        self.assertIn('同一基准、弱反弹、失效情景下比较不增、小增、大增的增量费后得失',strategy_section)
        self.assertIn('现仓贡献与新增成本分开',strategy_section)
        self.assertIn('加仓说明新增优势',strategy_section)
        stages=('先处理失守、现仓与旧单','独立推导目标','增量费后得失','首笔、重入均可大仓','防踏空比较','比较续持')
        offsets=[strategy_section.index(stage) for stage in stages]
        self.assertEqual(offsets, sorted(offsets))
        self.assertIn('风险合计现仓、待单、新仓及跳空',strategy_section)
        self.assertIn('日线逻辑成立',strategy_section)
        self.assertIn('基准费后为正、退出明确且整仓损失可控，默认建议现价买入',strategy_section)
        self.assertIn('弱反弹不回本不单独否决入场',strategy_section)
        self.assertIn('观望说明反证和错过空间',strategy_section)
        self.assertIn('按日线制定波段策略',request)
        self.assertIn('机会少时可长期等待',request)
        self.assertIn('已完成的黄金9999日K推演波段',info)
        self.assertIn('当前成交用本行双边价与费率',info)
        self.assertIn('黄金9999目标同值视为浙商情景卖价',strategy_section)
        self.assertIn('保护边界或假设失效可当天退出',output)
        horizon = schema['$defs']['DailyLiveAdvice']['properties']['trade_horizon']
        self.assertEqual(next(v['pattern'] for v in horizon['anyOf'] if 'pattern' in v), r'^[1-9][0-9]{0,8}d$')
        self.assertIn('reassessment', schema['$defs']['DailyLiveAdvice']['required'])
        self.assertIn('base_target_cny', schema['$defs']['DailyImmediateBuyCase']['required'])
        self.assertNotIn('分别判断2小时、4小时和1个交易日',strategy_section)
        self.assertNotIn('首笔小仓',strategy_section)
        self.assertEqual(strategy_section.count('每克卖出净回款N(P)'),1)
        self.assertIn('即时buy填写immediate_buy_case',output)
        self.assertIn('trade_horizon用交易日数',output)
        self.assertIn('浙商当天分时核对执行',info)
        self.assertNotIn('先调用query_market_history并取得本行历史报价',output)
        self.assertIn('valid_for_minutes通常填null',output)
        self.assertIn('上涨或回调复评条件',output)
        self.assertIn('禁止引用私人账户',output)
        self.assertNotIn('防踏空',a.analysis_system({}))

    def test_live_allocation_and_repricing_use_the_same_rules_in_both_modes(self):
        analyst=AIAnalyst.__new__(AIAnalyst)
        for source,auto in (('web',False),('desktop',True)):
            with self.subTest(source=source):
                analyst.settings=replace(self.settings,jd_live_source=source,jd_desktop_auto_limit_orders=auto)
                ctx={'live_readonly_accounts':{'accounts':{'zheshang':{'status':'fresh'}}}}
                system=analyst.analysis_system(ctx)
                inputs,rest=system.split('# 交易策略')
                strategy,output=rest.split('# 输出要求')
                self.assertIn('cash_after_buy_orders_cny已扣待买',inputs)
                for rule in ('先独立选目标总仓位再拆单','已有小仓、历史克重和旧单不作上限',
                             '空间和风险支持时可提价、加量','剩余现金再投与等待的机会成本',
                             '下笔克重及触发条件或留现理由','不强求用满'):
                    self.assertEqual(strategy.count(rule),1)
                self.assertIn('上涨或回调复评条件填review_conditions',output)
                if auto:
                    self.assertIn('满额优先保留必要保护',output)
                    self.assertIn('撤成刷新后由新分析重验',output)
                schema=analyst.result_type(ctx).model_json_schema()['$defs']
                position=schema['PositionPath']['properties']
                self.assertIn('勿按订单金额倒推',position['target_position_pct']['description'])
                self.assertIn('下一笔克重与触发条件',position['continuation']['description'])
                self.assertIn('多买一档',schema['DailyLiveAdvice']['properties']['reason']['description'])

    def test_live_output_accepts_self_selected_trading_days_and_legacy_hours_remain_readable(self):
        value = {'action': 'wait', 'reason': '等待日线机会。', 'risk_note': '保护价触发即复评。',
                 'reassessment': {'change_summary': '日线延续条件未变。', 'thesis_status': 'valid',
                                  'thesis': '基准情景是复测前低。', 'price_basis': '等待下一根日K确认。'}}
        for horizon in ('3d', '21d', None):
            self.assertEqual(DailyLiveAdvice.model_validate({**value, 'trade_horizon': horizon}).trade_horizon, horizon)
        with self.assertRaises(ValidationError):
            DailyLiveAdvice.model_validate({**value, 'trade_horizon': '2h'})
        with self.assertRaises(ValidationError):
            DailyLiveAdvice.model_validate({**value, 'reassessment': None})
        self.assertEqual(LiveAdvice.model_validate({**value, 'trade_horizon': '2h'}).trade_horizon, '2h')

    def test_desktop_reprices_recoveries_without_forcing_a_limit_buy_or_duplicate_exposure(self):
        analyst = AIAnalyst.__new__(AIAnalyst)
        analyst.settings = replace(self.settings, jd_live_source="desktop", jd_desktop_auto_limit_orders=True)
        context = {"now_bj": "2026-11-26 21:30", "live_readonly_accounts": {"accounts": {"zheshang": {"status": "fresh"}}}}
        prompt = analyst.analysis_system(context)
        self.assertNotIn("即使现价也值得买", prompt)
        self.assertIn("不必等趋势完全确认", prompt)
        self.assertIn("现价有优势给即时买入，浅回调更优给限价，依赖信号才给复评", prompt)
        self.assertIn("按新支撑独立评估新增仓失效价", prompt)
        self.assertIn("仍等深跌须给上行复评点", prompt)
        self.assertIn("匹配limit_buy_reviews的recommend价、量、截止", prompt)
        self.assertIn("同批主动作hold或wait", prompt)
        self.assertIn("limit_sell/take_profit高于卖价，stop_loss低于卖价", prompt)
        self.assertIn("支持limit_buy、limit_sell、take_profit、stop_loss、take_profit_stop_loss", prompt)
        self.assertIn("每户待成交最多2笔", prompt)
        self.assertIn("新旧单不得同价或重复占用现金、克重", prompt)
        self.assertIn("任一腿只卖同一份grams", prompt)
        self.assertIn("不用replace", prompt)
        self.assertIn("即时买卖不自动执行", prompt)
        self.assertIn("失效价和减仓克重明确时提前挂止损单", prompt)
        self.assertIn("换单用cancel引用确切order_key", prompt)
        self.assertIn("2026-11-27T23:59:59+08:00", prompt)
        self.assertNotIn("默认建议现价买入", prompt)

        analyst.settings = replace(analyst.settings, jd_desktop_auto_limit_orders=False)
        manual = analyst.analysis_system(context)
        self.assertIn("默认建议现价买入", manual)
        self.assertNotIn("2026-11-27T23:59:59+08:00", manual)
        saved_on = analyst.analysis_system({**context, '_desktop_auto_orders_enabled': True})
        self.assertIn('现价有优势给即时买入，浅回调更优给限价', saved_on)
        analyst.settings = replace(analyst.settings, jd_desktop_auto_limit_orders=True)
        saved_off = analyst.analysis_system({**context, '_desktop_auto_orders_enabled': False})
        self.assertIn('默认建议现价买入', saved_off)
        self.assertNotIn('2026-11-27T23:59:59+08:00', saved_off)

    def test_live_model_input_keeps_current_quotes_and_omits_legacy_market_series(self):
        old_market_series = ('jd_daily_samples', 'daily_trend_reference', 'daily_indicators', 'signals_tradingview')
        quote = {'buy_price_cny': 780, 'sell_price_cny': 779}
        source = {**dict.fromkeys(old_market_series, {'legacy': True}),
                  'live_readonly_accounts': {'accounts': {'zheshang': {'quote': quote, 'recent_bank_quotes': [780]}}},
                  'xauusd': 4100}
        model = without_live_horizon_anchors(source)
        self.assertTrue(set(old_market_series).isdisjoint(model))
        self.assertNotIn('recent_bank_quotes', model['live_readonly_accounts']['accounts']['zheshang'])
        self.assertEqual(model['live_readonly_accounts']['accounts']['zheshang']['quote'], quote)
        self.assertEqual(model['xauusd'], 4100)
        self.assertTrue(set(old_market_series).issubset(source))

    def test_research_selects_its_own_public_search_topics(self):
        a=AIAnalyst.__new__(AIAnalyst)
        a.settings=replace(self.settings,ai_max_searches=2)
        context={'live_readonly_accounts':{'accounts':{}}}
        info=a.analysis_system(context).split('# 信息输入')[1].split('# 交易策略')[0]
        self.assertIn('最多搜索 2 次',info)
        self.assertIn('联网搜索任何你想了解的公开信息，也可以核实或扩展输入中已有的事实',info)
        self.assertIn('搜索使用公开线索，本行交易报价、余额、持仓和挂单以有效账户输入为准',info)
        a.settings=replace(self.settings,ai_max_searches=0)
        offline=a.analysis_system(context)
        self.assertIn('禁止联网搜索',offline)
        self.assertNotIn('联网搜索任何你想了解的公开信息',offline)

    def test_execution_keys_subscriptions_and_routes_are_retired(self):
        self.assertFalse(enabled(self.settings));self.assertEqual(keys(self.settings),{})
        self.assertEqual(daily_keys(self.settings),());self.assertEqual(short_labels(self.settings),{})
        self.assertTrue(all(k=='jd:login' or k.split(':')[1]=='analysis' or ':live_' in k for k in topics_for_mode('live_only')))
        for page,view in (('compare','auto'),('strategies','simulation-list'),('strategies','simulation/codex:high_empty')):
            with self.assertRaises(ValueError):validate_page(page,view,self.settings)
        validate_page('strategies','live/zheshang/advice',self.settings)

    def test_last_trade_size_survives_waits_and_stays_model_scoped(self):
        f=fixtures.LiveProposalTests();f.setUp();self.addCleanup(f.tearDown)
        f.saved(f.value(action='buy',grams=2,price_condition='at_or_below',price_cny=850,suggested_orders=[]))
        trade=f.latest();self.assertEqual(trade['checks'],[])
        for _ in range(4):f.saved(f.value(action='wait',grams=None,price_condition='none',price_cny=None,suggested_orders=[]))
        before=f.s.conn.execute('SELECT COUNT(*) FROM jd_live_advice').fetchone()[0]
        prior=model_input(f.s.conn,fixtures.NOW)['accounts']['zheshang']['previous_advice']
        self.assertEqual(len(prior),1)
        baseline=prior[0]['last_trade_advice']
        self.assertEqual(baseline['id'],trade['id']);self.assertEqual(baseline['grams'],2)
        self.assertTrue(baseline['historical_only']);self.assertEqual(baseline['input_state']['total_grams'],f.data['total_grams'])
        self.assertIn('input_account_risk',baseline)
        self.assertEqual(f.s.conn.execute('SELECT COUNT(*) FROM jd_live_advice').fetchone()[0],before)
        set_enabled(f.s.conn,'codex',False);set_enabled(f.s.conn,'codex',True)
        self.assertEqual(model_input(f.s.conn,fixtures.NOW)['accounts']['zheshang']['previous_advice'],[])

    def test_old_simulation_records_are_hidden_without_deleting_history(self):
        from monitor.web import history_page
        f=fixtures.LiveProposalTests();f.setUp();self.addCleanup(f.tearDown)
        for key in ('autonomous:old','paper:old','acct:old','ai:codex:old'):
            f.s.conn.execute('INSERT INTO alerts(ts,key,title,body,delivered) VALUES(?,?,?,?,?)',
                (fixtures.NOW.isoformat(),key,'历史记录','历史内容',1))
        f.s.conn.commit();settings=replace(self.settings,db_path=Path(f.tmp.name)/'live.db')
        rows=history_page(settings,{'kind':['alerts']})['items']
        self.assertEqual([r['key'] for r in rows],['ai:codex:old'])
        for kind in ('fills','plans','cycles'):
            self.assertEqual(history_page(settings,{'kind':[kind]})['items'],[])
        self.assertEqual(f.s.conn.execute('SELECT COUNT(*) FROM alerts').fetchone()[0],4)

    def test_live_ticks_still_invalidate_inflight_advice_without_running_simulation(self):
        from unittest.mock import Mock,patch
        from monitor.price_guard import register,read
        import test_risk_accounts as risk
        import test_autonomous as old
        f=risk.RiskAccountTests();f.setUp();self.addCleanup(f.tearDown)
        m=f.m;m.settings=replace(f.settings,ai_trading_mode='live_only',ai_inflight_max_move_pct=.4)
        m.portfolios=None;m.accounts=None;m.short_books={};m.retired_short_books={};m.legacy_short=None
        for name in ('poll_jin10_if_due','refresh_macro_if_due','request_ai_after_data_release'):
            setattr(m,name,Mock())
        m.run_ai_if_due=Mock(return_value=[]);m.alerts.measure_move=Mock(return_value=None)
        m.market=Mock();m.market.snapshot.return_value=old.snapshot(1010)
        c=m.store.conn
        attempt=c.execute("INSERT INTO ai_runs(analyst,started_at,trigger,run_id,status) VALUES('codex',?,'test','test','running')",(f.snap['ts'].isoformat(),)).lastrowid
        register(c,'codex',attempt,{'snapshot_at':f.snap['ts'].isoformat(),'xauusd':4000,'jd_accumulation_quote':{'price':1000}},m.settings);c.commit()
        before=c.execute('SELECT COUNT(*) FROM ai_portfolio_fills').fetchone()[0]
        with patch('monitor.__main__.trading_session',return_value={'is_open':True}):m.tick()
        self.assertTrue(read(c,'ai_price_guard:codex').get('invalidated_at'))
        self.assertEqual(c.execute('SELECT COUNT(*) FROM ai_portfolio_fills').fetchone()[0],before)
