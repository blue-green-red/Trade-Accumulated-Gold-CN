"""Read-only execution presentation excludes payment credentials."""
import unittest
import json
from dataclasses import replace
from tempfile import TemporaryDirectory
from pathlib import Path
from monitor.store import Store
from monitor.config import Settings
from monitor.mobile_data import desktop_execution
from monitor import jd_desktop_control as control


class ExecutionPresentationTests(unittest.TestCase):
    def test_latest_round_is_independent_of_old_requests_and_worker_restarts(self):
        from monitor.jd_live_readonly import ensure_schema, set_enabled_banks
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / 'test.db')
            try:
                ensure_schema(store.conn)
                set_enabled_banks(store.conn, ['zheshang'])
                control.initialize(store, False)
                at = '2026-12-04T03:03:42+00:00'
                def publish(value):
                    with store.conn:
                        view = store.conn.execute('SELECT COALESCE(MAX(view_id),0)+1 FROM jd_live_advice').fetchone()[0]
                        return store.conn.execute('INSERT INTO jd_live_advice(bank,analyst,view_id,created_at,snapshot_revision,advice_json) VALUES(?,?,?,?,?,?)',
                            ('zheshang','codex',view,at,'fixture',json.dumps(value))).lastrowid
                old = publish({'suggested_orders':[{'kind':'stop_loss'}]})
                current = publish({'suggested_orders':[], 'order_management':[{'action':'keep','order_key':'old'}]})
                store.set_state('jd_desktop_review', {'bank':'zheshang','advice_id':old,'status':'unverified','message':'old failure'})
                store.set_state('jd_desktop_auto_orders', {'banks':{}})
                latest = desktop_execution(store.conn, replace(Settings(),jd_live_source='desktop'))['desktop_execution']['zheshang']['latest']
                self.assertEqual(latest['advice_id'],current)
                self.assertEqual(latest['created_at'],at)
                self.assertEqual((latest['order_count'],latest['cancel_count'],latest['replace_count']),(0,0,0))
                self.assertNotIn('message',latest)
                current = publish({'suggested_orders':[{'kind':'stop_loss'},{'kind':'limit_buy'}],
                                   'order_management':[{'action':'keep'},{'action':'cancel'}]})
                store.set_state('jd_desktop_order_batch:zheshang', {'advice_id':old,'completed':[{'index':0,'verified_at':at}]})
                def latest_round():
                    return desktop_execution(store.conn, replace(Settings(),jd_live_source='desktop'),'zheshang')['desktop_execution']['zheshang']['latest']
                self.assertEqual(latest_round()['completed_order_indices'],[])
                store.set_state('jd_desktop_order_batch:zheshang', {'advice_id':current,'completed':[
                    {'index':0,'verified_at':at},{'index':0,'verified_at':at},{'index':1}, {'index':99,'verified_at':at}]})
                value = latest_round()
                self.assertEqual(value['completed_order_indices'],[0])
                self.assertEqual(value['cancel_indices'],[1])
                self.assertEqual(value['order_count'],2)
                self.assertEqual(store.get_state('jd_desktop_review')['message'],'old failure')
            finally:
                store.conn.close()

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
