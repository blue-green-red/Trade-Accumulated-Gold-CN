"""Submission dedupe recovery uses temporary data and simulated confirmations only."""
import json
import unittest
from uuid import uuid4
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from monitor import jd_desktop as desktop
from monitor import jd_desktop_auto_orders as auto
from monitor import jd_desktop_submission as submission
from monitor import jd_execution_journal as journal
from monitor.jd_desktop_limit_buy import one_day_deadline
from monitor.jd_live_readonly import ensure_schema, set_enabled_banks
from monitor.store import Store

BANK = 'zheshang'
KINDS = ('limit_buy', 'limit_sell', 'take_profit', 'stop_loss', 'take_profit_stop_loss')


class SubmissionRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name)/'test.db')
        self.conn = self.store.conn
        self.addCleanup(self.conn.close)
        ensure_schema(self.conn)
        set_enabled_banks(self.conn, [BANK])
        self.now = datetime.now(timezone.utc)
        self.verified = self.now - timedelta(seconds=30)
        self.account = {'connected': True, 'pending_orders': {'status': 'fresh', 'complete': True, 'records': []},
                        'component_times': {'pending_orders': self.verified.isoformat()}}
        self.enterContext(patch('monitor.jd_live_readonly.accounts', side_effect=lambda *a, **k: [self.account]))

    def setup_claim(self, kind='take_profit_stop_loss'):
        self.plan = {'kind': kind, 'price': '816.00', 'grams': '100', 'deadline': one_day_deadline(self.now).isoformat()}
        if kind == 'take_profit_stop_loss':
            self.plan['loss_price'] = '795.09'
        self.claim = {'plan': self.plan, 'request_id': 'old-submission'}
        with self.conn:
            desktop.write_review(self.conn, self.claim, self.now-timedelta(seconds=100), desktop.limit_claim_key(BANK, self.plan))
        self.cancelled = {'order_key': 'old-order', 'kind': kind, 'price_cny': 816., 'grams': 100.,
                          'loss_price_cny': 795.09 if kind == 'take_profit_stop_loss' else None,
                          'expires_at': one_day_deadline(self.now).replace(second=0).isoformat()}
        self.mutation = {'id': 'cancel-old', 'action': 'cancel_limit_order', 'plan': self.cancelled,
                         'claimed_at': (self.now-timedelta(seconds=40)).isoformat(),
                         'verified_at': self.verified.isoformat(), 'verification_result': 'removed_from_waiting_list'}
        self.store.set_state(auto.MUTATION_PREFIX+BANK, self.mutation)
        self.raw = {'action': 'hold', 'suggested_orders': [{'kind': kind}], 'input_data_status':
                    {'orders': 'fresh', 'orders_complete': True, 'orders_at': self.verified.isoformat()}}
        return self.advice(self.raw, self.now-timedelta(seconds=10))

    def advice(self, raw, at):
        with self.conn:
            return self.conn.execute("INSERT INTO jd_live_advice(bank,analyst,view_id,created_at,snapshot_revision,advice_json) "
                                     "VALUES(?,'codex',?,?, 'r1',?) RETURNING id",
                                     (BANK, uuid4().hex, at.isoformat(), json.dumps(raw))).fetchone()[0]

    def blocked(self, advice):
        return desktop.limit_confirmed(self.conn, BANK, self.plan, advice_id=advice, now=self.now)

    def observed_submission(self, kind='take_profit_stop_loss', *, result='observed_in_waiting_list',
                            input_records=None, input_complete=True):
        old = self.setup_claim(kind)
        claimed = self.now - timedelta(minutes=40)
        verified = claimed + timedelta(seconds=30)
        observed = self.now - timedelta(minutes=4)
        self.claim['request_id'] = uuid4().hex
        if kind == 'limit_buy':
            self.plan['stop'] = 780.0  # Internal risk parameter is omitted from the journal.
        event = {'id': self.claim['request_id'], 'advice_id': old, 'action': 'execute_' + kind,
                 'plan': self.plan, 'claimed_at': claimed.isoformat(), 'verified_at': verified.isoformat(),
                 'verification_result': result}
        with self.conn:
            desktop.write_review(self.conn, self.claim, claimed, desktop.limit_claim_key(BANK, self.plan))
            journal.request_event(self.conn, event, verified.isoformat(), BANK, kind='verification')
            journal.append(self.conn, BANK, 'pending_snapshot',
                           {'complete': input_complete, 'records': input_records or [], 'at': observed.isoformat()},
                           observed.isoformat())
        self.store.set_state(auto.MUTATION_PREFIX + BANK, {'id': 'another-order'})
        self.account.update(source='desktop', component_times={'pending_orders': observed.isoformat()})
        self.raw['input_data_status']['orders_at'] = observed.isoformat()
        return self.advice(self.raw, self.now - timedelta(seconds=10))

    def automatic_blocked(self, advice):
        return desktop.limit_confirmed(self.conn, BANK, self.plan, advice_id=advice, now=self.now, automatic=True)

    def test_observed_order_missing_from_new_complete_input_allows_new_auto_decision(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                advice = self.observed_submission(kind)
                self.assertTrue(self.blocked(advice))  # Manual drafts have no live list comparison.
                with patch.object(auto, 'current_plan', return_value=self.plan), patch.object(auto, 'payment_pin', return_value=True):
                    candidate, status = auto.select_plan(self.conn, BANK, advice, self.raw, self.now)
                self.assertEqual(status, 'ready')
                self.assertEqual(candidate, ('execute_' + kind, 0, self.plan))
                self.assertTrue(self.automatic_blocked(advice - 1))

    def test_absent_or_ambiguous_evidence_cannot_release_original_claim(self):
        advice = self.observed_submission(result='absent_from_waiting_list')
        self.assertTrue(self.automatic_blocked(advice))
        advice = self.observed_submission(input_records=[self.cancelled])
        self.assertTrue(self.automatic_blocked(advice))
        with self.conn:
            self.conn.execute("DELETE FROM jd_execution_journal WHERE kind='pending_snapshot'")
        self.assertTrue(self.automatic_blocked(advice))
        advice = self.observed_submission(input_complete=False)
        self.assertTrue(self.automatic_blocked(advice))
        advice = self.observed_submission()
        self.assertTrue(self.automatic_blocked(advice))  # Conflicting snapshots at one timestamp.

    def test_reappeared_order_or_incomplete_current_records_still_block(self):
        advice = self.observed_submission()
        for update in ({'records': [self.cancelled]}, {'complete': False}, {'total_count': 1}, {'status': 'stale'}):
            with self.subTest(update=update), patch.dict(self.account['pending_orders'], update):
                self.assertTrue(self.automatic_blocked(advice))
        self.assertFalse(self.automatic_blocked(advice))
        self.account['component_times']['pending_orders'] = (self.now - timedelta(minutes=5)).isoformat()
        self.assertTrue(self.automatic_blocked(advice))

    def test_live_recheck_and_final_claim_for_observed_then_absent_order(self):
        advice = self.observed_submission()
        reader = Mock()
        module = 'monitor.jd_desktop_limit_buy'
        def confirm(reader, bank, plan, claim):
            claim()
            return {'order_submitted': True, 'returned_home': True}
        for reappeared in (True, False):
            request = {'id': uuid4().hex, 'bank': BANK, 'source': 'auto', 'action': 'execute_take_profit_stop_loss',
                       'status': 'queued', 'requested_at': self.now.isoformat(), 'advice_id': advice,
                       'order_index': 0, 'plan': self.plan}
            self.store.set_state('jd_desktop_review', request)
            reader.read_pending_orders.return_value = {'complete': True, 'total_count': int(reappeared),
                                                       'records': [self.cancelled] if reappeared else []}
            with (patch(module+'.current_plan', return_value=self.plan), patch(module+'.prepare') as prepare,
                  patch(module+'.confirm', side_effect=confirm) as submit, patch.object(auto, 'accounts', return_value=[self.account])):
                self.assertTrue(desktop.process_review(self.conn, reader, auto_limit_orders=True))
            self.assertEqual(prepare.call_count, int(not reappeared))
            self.assertEqual(submit.call_count, int(not reappeared))
            self.assertEqual(desktop.review_state(self.conn)['mutation_claimed'], not reappeared)
            self.assertEqual(self.automatic_blocked(advice), not reappeared)
        self.assertEqual(reader.read_pending_orders.call_count, 2)

    def test_all_five_types_allow_new_decision_after_matching_verified_cancellation(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                advice = self.setup_claim(kind)
                self.assertFalse(self.blocked(advice))
                with patch.object(auto, 'current_plan', return_value=self.plan), patch.object(auto, 'payment_pin', return_value=True):
                    candidate, state = auto.select_plan(self.conn, BANK, advice, self.raw, self.now)
                self.assertEqual(state, 'ready')
                self.assertEqual(candidate, ('execute_'+kind, 0, self.plan))
                row = self.conn.execute('SELECT value FROM state WHERE key=?', (desktop.limit_claim_key(BANK,self.plan),)).fetchone()
                self.assertEqual(json.loads(row[0]), self.claim)  # Original audit retained.

    def test_new_submission_is_blocked_again_even_with_the_old_cancel_proof(self):
        advice = self.setup_claim()
        with self.conn:
            submission.record_cancelled_submission(self.conn, BANK, self.mutation)
            desktop.write_review(self.conn, {'plan': self.plan, 'request_id': 'new-submission'}, self.now,
                                 desktop.limit_claim_key(BANK,self.plan))
        self.assertTrue(self.blocked(advice))
        self.assertTrue(desktop.limit_confirmed(self.conn, BANK, self.plan))

    def test_recorded_release_survives_an_unrelated_later_mutation(self):
        advice = self.setup_claim()
        auto.reconcile(self.store, BANK, self.now)  # Backfill already-verified legacy receipt.
        self.store.set_state(auto.MUTATION_PREFIX+BANK, {'id': 'other', 'action': 'execute_limit_buy'})
        self.assertFalse(self.blocked(advice))
        self.assertIsNotNone(self.store.get_state(desktop.limit_claim_key(BANK,self.plan)+':cancelled'))

    def test_unverified_wrong_or_older_cancel_cannot_release_a_submission(self):
        advice = self.setup_claim()
        baseline = deepcopy(self.mutation)
        changes = [{'verified_at': None}, {'verification_result': 'still_in_waiting_list'},
                   {'verification_result': 'absent_from_waiting_list'}, {'action': 'execute_limit_sell'},
                   {'claimed_at': (self.now-timedelta(seconds=101)).isoformat()},
                   {'verified_at': (self.now-timedelta(seconds=41)).isoformat()},
                   {'plan': {**self.cancelled, 'grams': 99}}, {'plan': {**self.cancelled, 'price_cny': 817}},
                   {'plan': {**self.cancelled, 'loss_price_cny': 795}},
                   {'plan': {**self.cancelled, 'kind': 'take_profit'}},
                   {'plan': {**self.cancelled, 'expires_at': (one_day_deadline(self.now)+timedelta(days=1)).isoformat()}}]
        for change in changes:
            with self.subTest(change=change):
                self.store.set_state(auto.MUTATION_PREFIX+BANK, {**baseline, **change})
                self.assertTrue(self.blocked(advice))

    def test_only_latest_analysis_based_on_post_cancel_complete_input_can_reuse_parameters(self):
        old = self.setup_claim()
        for changed in [{'orders': 'stale'}, {'orders_complete': False},
                        {'orders_at': (self.verified-timedelta(seconds=1)).isoformat()}]:
            raw = {**self.raw, 'input_data_status': {**self.raw['input_data_status'], **changed}}
            latest = self.advice(raw, self.now-timedelta(seconds=5))
            self.assertTrue(self.blocked(latest))
            self.assertTrue(self.blocked(old))
        latest = self.advice(self.raw, self.verified)
        self.assertTrue(self.blocked(latest))
        latest = self.advice(self.raw, self.now)
        self.assertFalse(self.blocked(latest))

    def test_live_snapshot_must_still_be_complete_fresh_and_without_matching_order(self):
        advice = self.setup_claim()
        baseline = deepcopy(self.account)
        changes = [{'connected': False}, {'pending_orders': {**baseline['pending_orders'], 'complete': False}},
                   {'pending_orders': {**baseline['pending_orders'], 'status': 'stale'}},
                   {'component_times': {'pending_orders': (self.verified-timedelta(seconds=1)).isoformat()}},
                   {'component_times': {'pending_orders': (self.now-timedelta(seconds=181)).isoformat()}},
                   {'pending_orders': {**baseline['pending_orders'], 'records': [{**self.cancelled, 'order_key': 'reappeared'}]}}]
        for change in changes:
            with self.subTest(change=change):
                self.account = {**baseline, **change}
                self.assertTrue(self.blocked(advice))

    def test_prepare_and_final_confirmation_share_recovery_then_reclaim_the_new_request(self):
        advice = self.setup_claim()
        module = 'monitor.jd_desktop_limit_buy'
        reader = Mock()
        with patch(module+'.current_plan', return_value=self.plan):
            draft = desktop.request_review(self.conn, BANK, 'prepare_take_profit_stop_loss', advice_id=advice, order_index=0)
        self.assertEqual(draft['plan'], self.plan)
        self.store.set_state('jd_desktop_review', {**draft, 'action': 'execute_take_profit_stop_loss', 'source': 'auto'})
        def confirmation(reader, bank, plan, claim):
            claim()
            return {'order_submitted': True, 'returned_home': True}
        with (patch(module+'.current_plan', return_value=self.plan), patch(module+'.prepare'),
              patch(module+'.confirm', side_effect=confirmation), patch.object(auto,'verify_waiting_list')):
            self.assertTrue(desktop.process_review(self.conn, reader, auto_limit_orders=True))
        self.assertTrue(desktop.review_state(self.conn)['mutation_claimed'])
        self.assertTrue(self.blocked(advice))
        reader.invoke.assert_not_called()

    def test_newly_reconciled_cancel_records_proof_without_removing_the_original_claim(self):
        advice = self.setup_claim()
        self.store.set_state(auto.MUTATION_PREFIX+BANK, {k:v for k,v in self.mutation.items() if k not in ('verified_at','verification_result')})
        with patch.object(auto, 'accounts', return_value=[self.account]):
            self.assertTrue(auto.reconcile(self.store, BANK, self.now))
        self.assertFalse(self.blocked(advice))
        proof = self.store.get_state(desktop.limit_claim_key(BANK,self.plan)+':cancelled')
        self.assertEqual(proof['request_id'], 'old-submission')
        self.assertEqual(proof['cancel_request_id'], 'cancel-old')


    def test_duplicate_is_rejected_before_opening_or_preparing_any_form(self):
        advice = self.setup_claim()
        self.store.set_state(auto.MUTATION_PREFIX+BANK, {})
        self.store.set_state('jd_desktop_review', {'id':'duplicate','bank':BANK,'source':'auto',
                            'action':'execute_take_profit_stop_loss','status':'queued',
                            'requested_at':self.now.isoformat(),'advice_id':advice,'order_index':0,'plan':self.plan})
        reader=Mock()
        with patch('monitor.jd_desktop_limit_buy.current_plan',return_value=self.plan), \
             patch('monitor.jd_desktop_limit_buy.prepare') as prepare, \
             patch('monitor.jd_desktop_limit_buy.confirm') as confirm, \
             patch.object(auto,'verify_waiting_list') as verify:
            self.assertTrue(desktop.process_review(self.conn,reader,auto_limit_orders=True))
        prepare.assert_not_called();confirm.assert_not_called();verify.assert_not_called()
        reader.landing_page.assert_not_called();reader.return_from_orders.assert_not_called()
        self.assertFalse(desktop.review_state(self.conn)['mutation_claimed'])


if __name__ == '__main__': unittest.main()
