"""Automation controls use temporary databases and simulated workers, never live JD UI."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from monitor.config import Settings
from monitor import jd_desktop_control as control
from monitor import jd_desktop_auto_orders as auto
from monitor.jd_desktop import process_review, review_state
from monitor.jd_live_readonly import ensure_schema, set_enabled_banks
from monitor.store import Store
from monitor.web import Handler, ThreadingHTTPServer


class DesktopControlTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Store(Path(work.name)/'test.db')
        self.conn = self.store.conn
        self.addCleanup(self.conn.close)
        ensure_schema(self.conn)
        set_enabled_banks(self.conn, ['zheshang'])
        self.settings = replace(Settings(), db_path=Path(work.name)/'test.db',
                                ai_trading_mode='live_only', ai_analysts=('codex',), jd_live_source='desktop',
                                jd_desktop_auto_limit_orders=False)

    def test_saved_switch_overrides_startup_default_and_survives_reopen(self):
        self.assertFalse(control.initialize(self.store)['enabled'])
        enabled = control.set_enabled(self.conn, True)
        self.assertTrue(control.initialize(self.store, False)['enabled'])
        self.assertEqual(control.set_enabled(self.conn, True), enabled)
        disabled = control.set_enabled(self.conn, False)
        self.assertGreater(disabled['generation'], enabled['generation'])
        self.assertFalse(control.initialize(self.store, True)['enabled'])

    def test_invalid_switch_values_are_rejected(self):
        for value in (1, 0, 'true', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                control.set_enabled(self.conn, value)

    def test_disable_cancels_queued_auto_but_does_not_rewrite_an_inflight_or_manual_request(self):
        for source, status, expected in [('auto', 'queued', 'cancelled'), ('auto', 'opening', 'opening'),
                                          ('auto', 'confirmation_requested', 'confirmation_requested'),
                                          ('manual', 'queued', 'queued')]:
            with self.subTest(source=source, status=status):
                self.store.set_state('jd_desktop_review', {'id': 'request', 'source': source, 'status': status})
                control.set_enabled(self.conn, False)
                self.assertEqual(review_state(self.conn)['status'], expected)

    def test_off_on_cycle_invalidates_previously_queued_generation(self):
        old = control.set_enabled(self.conn, True)
        request = {'control_generation': old['generation']}
        self.assertTrue(control.request_current(self.conn, request))
        control.set_enabled(self.conn, False)
        control.set_enabled(self.conn, True)
        self.assertFalse(control.request_current(self.conn, request))
        self.assertFalse(control.request_current(self.conn, {}))

    def test_worker_changes_mode_without_replay_and_clears_prefill(self):
        self.store.set_state('jd_desktop_prefill', {'armed_at': 'old'})
        with patch.dict('os.environ', {'GOLD_JD_DESKTOP_AUTO_PREPARE': '1'}):
            automatic, prefill, _ = control.sync_execution(self.store, self.settings, None, None)
            self.assertIsNone(automatic)
            self.assertIsNotNone(prefill)
            old = control.set_enabled(self.conn, True)
            automatic, prefill, changed = control.sync_execution(self.store, self.settings, automatic, prefill)
            self.assertTrue(changed)
            self.assertIsNone(prefill)
            self.assertEqual(automatic['control_generation'], old['generation'])
            self.assertTrue(control.status(self.conn)['applied'])
            self.assertEqual(self.store.get_state('jd_desktop_prefill'), {})
            control.set_enabled(self.conn, False)
            control.set_enabled(self.conn, True)
            restarted, _, _ = control.sync_execution(self.store, self.settings, automatic, None)
            self.assertGreater(restarted['armed_at'], automatic['armed_at'])
            self.assertNotEqual(restarted['control_generation'], automatic['control_generation'])

    def test_disabled_worker_keeps_collecting_without_arming_orders(self):
        control.initialize(self.store, False)
        automatic, prefill, _ = control.sync_execution(self.store, self.settings, None, None)
        self.assertIsNone(automatic)
        self.assertEqual(control.status(self.conn)['worker_mode'], 'readonly')
        self.assertTrue(control.status(self.conn)['applied'])
        enabled = control.set_enabled(self.conn, True)
        self.assertFalse(control.status(self.conn)['applied'])
        not_eligible = replace(self.settings, ai_analysts=('none',))
        automatic, _, _ = control.sync_execution(self.store, not_eligible, None, None)
        self.assertIsNone(automatic)
        self.assertFalse(control.status(self.conn)['applied'])
        self.assertEqual(control.read(self.conn)['generation'], enabled['generation'])

    def test_stale_runtime_does_not_claim_the_setting_is_applied(self):
        control.initialize(self.store, False)
        self.store.set_state(control.RUNTIME_KEY, {'mode': 'readonly', 'generation': 0,
                             'at': (datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat()})
        self.assertFalse(control.status(self.conn)['worker_available'])
        self.assertFalse(control.status(self.conn)['applied'])

    def test_disabled_generation_never_opens_or_submits_a_queued_order(self):
        enabled = control.set_enabled(self.conn, True)
        control.set_enabled(self.conn, False)
        now = datetime.now(timezone.utc)
        request = {'id': 'old', 'bank': 'zheshang', 'source': 'auto', 'status': 'queued',
                   'action': 'execute_limit_buy', 'control_generation': enabled['generation'],
                   'requested_at': now.isoformat()}
        self.store.set_state('jd_desktop_review', request)
        reader = Mock()
        self.assertFalse(process_review(self.conn, reader, auto_limit_orders=True))
        self.assertEqual(review_state(self.conn)['status'], 'cancelled')
        self.assertEqual(reader.mock_calls, [])

    def test_disable_during_preparation_blocks_the_final_confirmation(self):
        enabled = control.set_enabled(self.conn, True)
        now = datetime.now(timezone.utc)
        plan = {'kind': 'limit_buy', 'price': '700.00', 'grams': '1', 'deadline': now.isoformat()}
        request = {'id': 'running', 'bank': 'zheshang', 'source': 'auto', 'status': 'queued',
                   'action': 'execute_limit_buy', 'advice_id': 1, 'order_index': 0, 'plan': plan,
                   'control_generation': enabled['generation'], 'requested_at': now.isoformat()}
        self.store.set_state('jd_desktop_review', request)
        submitted = []
        def confirmation(reader, bank, plan, claim):
            claim()
            submitted.append(plan)
        with (patch('monitor.jd_desktop_limit_buy.current_plan', return_value=plan),
              patch.object(auto, 'verify_waiting_list'),
              patch('monitor.jd_desktop_limit_buy.prepare', side_effect=lambda *a: control.set_enabled(self.conn, False)),
              patch('monitor.jd_desktop_limit_buy.confirm', side_effect=confirmation)):
            self.assertTrue(process_review(self.conn, Mock(), auto_limit_orders=True))
        self.assertEqual(submitted, [])
        self.assertFalse(review_state(self.conn)['mutation_claimed'])

    def test_disable_before_cancel_confirmation_blocks_the_cancel_claim(self):
        enabled = control.set_enabled(self.conn, True)
        now = datetime.now(timezone.utc)
        plan = {'order_key': 'original'}
        self.store.set_state('jd_desktop_review', {'id': 'cancel', 'bank': 'zheshang', 'source': 'auto',
                             'status': 'queued', 'action': 'cancel_limit_order', 'advice_id': 1,
                             'order_index': 0, 'plan': plan, 'control_generation': enabled['generation'],
                             'requested_at': now.isoformat()})
        confirmations = []
        def cancel(reader, bank, plan, claim):
            control.set_enabled(self.conn, False)
            claim()
            confirmations.append(plan)
        with (patch('monitor.jd_desktop_cancel.cancellation_plan', return_value=plan),
              patch('monitor.jd_desktop_cancel.cancel', side_effect=cancel),
              patch('monitor.jd_desktop_cancel.discard_cancellation_confirmation')):
            self.assertTrue(process_review(self.conn, Mock(), auto_limit_orders=True))
        self.assertEqual(confirmations, [])
        self.assertFalse(review_state(self.conn)['mutation_claimed'])

    def test_http_control_requires_same_origin_and_strict_boolean_without_touching_ui(self):
        settings = self.settings
        class Local(Handler):
            password = ''
            def _desktop_review_enabled(self): return True
            def log_message(self, *a): pass
        Local.settings = settings
        server = ThreadingHTTPServer(('127.0.0.1', 0), Local)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(value, extra=None):
                conn = http.client.HTTPConnection('127.0.0.1', server.server_port)
                headers = {'Content-Type': 'application/json', 'X-Gold-Control': '1',
                           'Origin': f'http://127.0.0.1:{server.server_port}', **(extra or {})}
                conn.request('POST', '/api/desktop-auto-orders', body=json.dumps(value), headers=headers)
                response = conn.getresponse();body=response.read();status=response.status;conn.close()
                return status, body
            self.assertEqual(post({'enabled': True}, {'Origin': 'https://other.invalid'})[0], 403)
            self.assertEqual(post({'enabled': True}, {'X-Gold-Control': '0'})[0], 403)
            for value in ({'enabled': 'true'}, {'enabled': 1}, {'enabled': True, 'bank': 'zheshang'}):
                self.assertEqual(post(value)[0], 400)
            with patch('monitor.jd_desktop.DesktopReader', side_effect=AssertionError('HTTP cannot operate JD')):
                code, body = post({'enabled': True})
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(body)['enabled'])
                self.assertFalse(json.loads(body)['applied'])
                self.assertEqual(post({'enabled': False})[0], 200)
        finally:
            server.shutdown();server.server_close();thread.join()
