"""Read-only execution presentation excludes payment credentials."""
import unittest
from dataclasses import replace
from tempfile import TemporaryDirectory
from pathlib import Path
from monitor.store import Store
from monitor.config import Settings
from monitor.mobile_data import desktop_execution
from monitor import jd_desktop_control as control


class ExecutionPresentationTests(unittest.TestCase):
    def test_shared_sanitized_status_does_not_arm_worker_or_change_requests(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'test.db')
            try:
                settings = replace(Settings(), jd_live_source='desktop')
                control.initialize(store, False)
                store.set_state('jd_desktop_auto_orders', {'banks': {'zheshang': {'status': 'queued', 'advice_id': 3}}})
                request = {'id': 'demo', 'bank': 'zheshang', 'advice_id': 3, 'order_index': 0, 'status': 'opening',
                           'plan': {'kind': 'limit_buy'}, 'payment_pin': 'must-not-leak', 'payment_pin_entered': True}
                store.set_state('jd_desktop_review', request)
                for bank in (None, 'zheshang'):
                    result = desktop_execution(store.conn, settings, bank)
                    self.assertFalse(result['desktop_auto_orders_control']['enabled'])
                    shown = result['desktop_execution']['zheshang']['request']
                    self.assertEqual(shown['id'], 'demo')
                    self.assertNotIn('payment_pin', shown)
                    self.assertNotIn('payment_pin_entered', shown)
                self.assertEqual(store.get_state('jd_desktop_review'), request)
                self.assertIsNone(store.get_state(control.RUNTIME_KEY))
                self.assertEqual(desktop_execution(store.conn, replace(settings, jd_live_source='web')), {})
            finally:
                store.conn.close()
