import unittest
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from monitor.jd_live_buy_audit import selected_horizon_outcome
from monitor.jd_live_buy_watch import record, utc_text
from monitor.jd_live_market_evidence import aligned_windows
from monitor.jd_live_readonly import ensure_schema
from monitor.store import Store

NOW = datetime(2026, 11, 24, 6, tzinfo=timezone.utc)


class LiveHorizonEvidenceTests(unittest.TestCase):
    def test_aligned_public_and_bank_prices_exclude_late_observations(self):
        two_hours = NOW - timedelta(hours=2)
        with ExitStack() as stack:
            tmp = stack.enter_context(TemporaryDirectory())
            store = Store(Path(tmp) / 'evidence.db')
            conn = stack.enter_context(closing(store.conn))
            ensure_schema(conn)
            record(conn, 'zheshang', (two_hours - timedelta(seconds=10), two_hours, 795, 795))
            record(conn, 'zheshang', (two_hours, two_hours + timedelta(seconds=1), 999, 999))
            for at, gold, cnh, age in ((two_hours, 4000, 7.1, 2), (NOW, 4020, 7.12, 2),
                                       (NOW + timedelta(seconds=1), 9999, 8, 1)):
                store.set_state('web_macro', {'quotes_fetched_at': utc_text(at - timedelta(minutes=age)),
                                              'quotes': {'离岸人民币 USD/CNH': {'value': cnh}}})
                with patch('monitor.store.utc_now', return_value=at):
                    store.add_tick({'ts': at, 'xauusd': gold, 'price_source': 'cnbc',
                                    'market_open': True, 'international_market_open': True})
            account = {'connected': True, 'bank': 'zheshang',
                       'quote': {'status': 'fresh', 'quoted_at': utc_text(NOW),
                                 'buy_price_cny': 800, 'sell_price_cny': 800}}
            data = aligned_windows(conn, account, NOW + timedelta(seconds=2))
            self.assertEqual(data['current']['xauusd'], 4020)
            self.assertEqual(data['windows']['2h']['start']['buy_price_cny'], 795)
            self.assertEqual(data['windows']['2h']['change_pct'], {
                'bank_buy_pct': round((800 / 795 - 1) * 100, 4), 'xauusd_pct': .5,
                'usdcnh_pct': round((7.12 / 7.1 - 1) * 100, 4)})
            self.assertEqual(data['windows']['4h']['change_pct'], {})
            self.assertEqual(data['windows']['1d']['reference_at'], utc_text(NOW - timedelta(days=1)))

    def test_selected_day_buy_values_day_exit_even_with_two_hour_review(self):
        points = [(NOW, NOW, 800, 800),
                  (NOW + timedelta(hours=2), NOW + timedelta(hours=2), 802, 802),
                  (NOW + timedelta(days=1), NOW + timedelta(days=1), 809, 809)]
        value = {'trade_horizon': '1d', 'action': 'buy', 'grams': 3, 'valid_for_minutes': 120,
                 'input_quote_status': 'fresh', 'input_data_status': {'account': 'fresh'},
                 'input_participation_cash_cny': 4000, 'input_sell_fee_rate': .004,
                 'immediate_buy_case': {'weak_target_cny': 809, 'risk_exit_cny': 790}}
        arguments = (NOW, NOW + timedelta(hours=2), points, NOW + timedelta(days=1, minutes=4))
        day = selected_horizon_outcome(value, *arguments)
        self.assertEqual(day['status'], 'valued')
        self.assertAlmostEqual(day['net_cny_per_gram'], 5.764)
        self.assertLess(selected_horizon_outcome({**value, 'trade_horizon': '2h'}, *arguments)['net_cny'], 0)

    def test_selected_horizon_replays_minutes_hours_and_multiple_trading_days(self):
        value = {'action': 'buy', 'grams': 3, 'valid_for_minutes': 120,
                 'input_quote_status': 'fresh', 'input_data_status': {'account': 'fresh'},
                 'input_participation_cash_cny': 4000, 'input_sell_fee_rate': .004,
                 'immediate_buy_case': {'weak_target_cny': 809, 'risk_exit_cny': 790}}
        outcomes = (
            ('45m', NOW + timedelta(minutes=45), 805),
            ('6h', NOW + timedelta(hours=6), 815),
            ('5d', NOW + timedelta(days=7), 830),
        )
        points = [(NOW, NOW, 800, 800), *((at, at, price, price) for _, at, price in outcomes)]
        expiry = NOW + timedelta(hours=2)
        for horizon, at, price in outcomes:
            with self.subTest(horizon=horizon):
                advice = {**value, 'trade_horizon': horizon}
                pending = selected_horizon_outcome(advice, NOW, expiry, points[:1], at - timedelta(seconds=1))
                self.assertEqual(pending['status'], 'pending')
                marked = selected_horizon_outcome(advice, NOW, expiry, points, at + timedelta(minutes=4))
                self.assertEqual(marked['status'], 'valued')
                self.assertAlmostEqual(marked['net_cny_per_gram'], price * .996 - 800)
