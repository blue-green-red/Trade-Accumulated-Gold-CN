"""Post-submission navigation only: no resubmission or payment input in recovery."""
import unittest
from unittest.mock import Mock, patch

from monitor.jd_desktop_limit_buy import return_after_submission, confirm

MODULE = 'monitor.jd_desktop_limit_buy'


class TransientRead(Exception): pass


class SubmittedReturnTests(unittest.TestCase):
    def test_already_home_never_uses_stale_success_panel(self):
        reader = Mock()
        with patch(MODULE+'.invoker') as locate:
            self.assertTrue(return_after_submission(reader,'zheshang',object()))
        locate.assert_not_called()
        reader.invoke.assert_not_called()
        reader.return_from_orders.assert_not_called()

    def test_success_popup_without_done_button_uses_shared_full_stack_recovery(self):
        reader = Mock()
        home = [False]
        reader.landing_page.side_effect = lambda bank: None if home[0] else self.not_home()
        reader.return_from_orders.side_effect = lambda bank: home.__setitem__(0,True)
        with patch(MODULE+'.invoker',return_value=None):
            self.assertTrue(return_after_submission(reader,'zheshang',object()))
        reader.return_from_orders.assert_called_once_with('zheshang')
        reader.close_orders_panel.assert_not_called()
        reader.invoke.assert_not_called()

    @staticmethod
    def not_home(): raise ValueError('success overlay remains')

    def test_stale_success_control_does_not_skip_stack_recovery(self):
        reader = Mock()
        home = [False]
        reader.landing_page.side_effect = lambda bank: None if home[0] else self.not_home()
        reader.return_from_orders.side_effect = lambda bank: home.__setitem__(0,True)
        with patch(MODULE+'.invoker',side_effect=TransientRead()), patch('monitor.jd_desktop.UI_READ_ERRORS',(TransientRead,)):
            self.assertTrue(return_after_submission(reader,'zheshang',object()))
        reader.return_from_orders.assert_called_once_with('zheshang')
        reader.invoke.assert_not_called()

    def test_transient_return_error_retries_navigation_only(self):
        reader = Mock()
        home = [False]
        reader.landing_page.side_effect = lambda bank: None if home[0] else self.not_home()
        def recover(bank):
            if reader.return_from_orders.call_count == 1: raise TransientRead()
            home[0] = True
        reader.return_from_orders.side_effect = recover
        with (patch(MODULE+'.invoker',return_value=None), patch('monitor.jd_desktop.UI_READ_ERRORS',(TransientRead,)),
              patch('monitor.jd_desktop.time.sleep'), self.assertLogs('monitor.jd_desktop',level='WARNING')):
            self.assertTrue(return_after_submission(reader,'zheshang',object()))
        self.assertEqual(reader.return_from_orders.call_count,2)
        reader.invoke.assert_not_called()

    def test_unrecognized_popup_stops_and_never_reports_success(self):
        reader = Mock()
        reader.landing_page.side_effect = ValueError('not home')
        reader.return_from_orders.side_effect = ValueError('unknown popup')
        with (patch(MODULE+'.invoker',return_value=None),
              patch('monitor.jd_desktop.wait_for',side_effect=lambda read,ready,**kw: read()),
              self.assertLogs(MODULE,level='WARNING')):
            self.assertFalse(return_after_submission(reader,'zheshang',object()))
        reader.return_from_orders.assert_called_once()
        reader.invoke.assert_not_called()

    def test_all_order_types_keep_submission_receipt_and_report_navigation_failure(self):
        for kind in ('limit_buy','limit_sell','stop_loss','take_profit','take_profit_stop_loss'):
            with self.subTest(kind=kind):
                reader, claim = Mock(), Mock()
                submit, final = object(), object()
                with (patch(MODULE+'.verify_form'), patch(MODULE+'.retry_enabled',return_value=True),
                      patch(MODULE+'.appointment_button',return_value=submit), patch(MODULE+'.confirmation_button',return_value=final),
                      patch(MODULE+'.confirmation_outcome',return_value=('submitted',object())),
                      patch(MODULE+'.return_after_submission',return_value=False), patch(MODULE+'.enter_payment_pin') as pin):
                    result = confirm(reader,'zheshang',{'kind':kind},claim)
                self.assertTrue(result['order_submitted'])
                self.assertFalse(result['returned_home'])
                self.assertIn('提交成功',result['message'])
                self.assertIn('请勿重复提交',result['message'])
                self.assertEqual(reader.invoke.call_count,2)
                claim.assert_called_once()
                pin.assert_not_called()


if __name__ == '__main__': unittest.main()
