"""Focused tests for fee-consistent entry and exit comparisons."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from monitor.jd_live_buy_audit import entry_window_comparison
from monitor.jd_live_exit_comparison import exit_comparison
from monitor.jd_live_readonly import ensure_schema, record_success
from monitor.jd_live_tranches import current_tranches
from monitor.store import Store


START = datetime(2026, 11, 24, 6, tzinfo=timezone.utc)


def account(grams, cost, quote, at):
    return {'bank': 'zheshang', 'product_sku': 'test-bank', 'source': 'desktop', 'status': 'fresh',
            'total_grams': grams, 'sellable_grams': grams, 'average_cost_cny': cost, 'sell_fee_rate': .004,
            'quote': {'status': 'fresh', 'buy_price_cny': quote, 'sell_price_cny': quote, 'quoted_at': at.isoformat()}}


class TradeOptimizationTests(TestCase):
    def test_entry_comparison_uses_same_exit_and_distinguishes_loss_from_no_entry(self):
        value = {'action': 'buy', 'grams': 3, 'trade_horizon': '1d', 'input_quote_status': 'fresh',
                 'input_data_status': {'account': 'fresh'}, 'input_buy_quote_cny': 800,
                 'input_participation_cash_cny': 4000, 'input_sell_fee_rate': .004,
                 'entry_band': {'lower_buy_cny': 798, 'upper_buy_cny': 802, 'min_net_cny_per_gram': 2},
                 'immediate_buy_case': {'weak_target_cny': 810, 'risk_exit_cny': 790}}
        marks = [(minutes, price) for minutes, price in ((1, 801), (120, 802), (240, 807), (1440, 809))]
        quotes = [(START + timedelta(minutes=m), START + timedelta(minutes=m), v, v) for m, v in marks]
        result = entry_window_comparison(value, START, START + timedelta(hours=2), quotes, START + timedelta(days=1, minutes=4))
        self.assertIsNotNone(result['entries']['authorized_band'])
        self.assertIsNone(result['entries']['input_price_cap'])
        two_hour = result['outcomes']['2h']['net_cny_per_gram']
        self.assertLess(two_hour['authorized_band'], 0)
        self.assertEqual(two_hour['input_price_cap'], 0)
        self.assertGreater(result['outcomes']['1d']['net_cny_per_gram']['authorized_band'], 0)

    def test_net_holdings_increase_tracks_new_batch_and_partial_exit_uncertainty(self):
        with TemporaryDirectory() as folder, closing(Store(Path(folder)/'live.db').conn) as conn:
            ensure_schema(conn)
            observations = ((1, 800, 800), (11, 810, 811), (11, 810, 820), (7, 810, 815))
            for i, (grams, cost, quote) in enumerate(observations):
                at = START + timedelta(minutes=i)
                source = account(grams, cost, quote, at)
                record_success(conn, 'zheshang', source, at.isoformat())
                if i == 0:
                    with conn:
                        conn.execute("INSERT INTO jd_live_advice(bank,analyst,view_id,created_at,expires_at,"
                                     "snapshot_revision,advice_json) VALUES ('zheshang','codex',1,?,?,?,?)",
                                     (at.isoformat(), (at + timedelta(hours=2)).isoformat(), 'fixture',
                                      json.dumps({'action': 'buy', 'grams': 10, 'validation_version': 1,
                                                  'entry_band': {'lower_buy_cny': 809, 'upper_buy_cny': 812},
                                                  'immediate_buy_case': {'risk_exit_cny': 808}})))
            tranche, = current_tranches(conn, source)
            self.assertEqual(tranche['added_grams'], 10)
            self.assertEqual((tranche['remaining_min_grams'], tranche['remaining_max_grams']), (6, 7))
            self.assertEqual(tranche['estimated_cost_cny'], 811)
            self.assertEqual(tranche['peak_sell_cny'], 820)
            self.assertEqual(tranche['net_drawdown_cny_per_gram'], 4.98)
            self.assertEqual(tranche['linked_advice_id'], 1)
            at += timedelta(minutes=1)
            below = account(7, 810, 807, at)
            record_success(conn, 'zheshang', below, at.isoformat())
            self.assertTrue(current_tranches(conn, below)[0]['exit_boundary_reached'])
            at += timedelta(minutes=1)
            empty = account(0, None, 815, at)
            record_success(conn, 'zheshang', empty, at.isoformat())
            self.assertEqual(current_tranches(conn, empty), [])

    def test_exit_choices_use_one_fee_and_do_not_assume_frozen_grams_sellable(self):
        source = account(10, 790, 800, START)
        cases = {'partial_sell_grams': 4, 'continuation_sell_cny': 810, 'giveback_sell_cny': 790}
        result = exit_comparison(source, cases)['alternatives']
        self.assertEqual(result['hold']['continuation_net_change_cny'], 99.60)
        self.assertEqual(result['partial_sale']['giveback_net_change_cny'], -59.76)
        self.assertEqual(result['partial_sale']['net_proceeds_cny'], 3187.20)
        self.assertEqual(result['full_exit']['continuation_net_change_cny'], 0)
        source['sellable_grams'] = 3
        limited = exit_comparison(source, cases)
        self.assertEqual(limited['status'], 'limited_by_sellable_grams')
        self.assertEqual(list(limited['alternatives']), ['hold'])
