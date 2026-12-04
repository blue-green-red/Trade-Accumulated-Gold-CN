"""Recover recognized sell panels without treating draft input as available holdings."""
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from monitor.jd_desktop import DesktopReader, ORDERS_PATH, sellable_panel_grams


class DesktopRecoveryTests(unittest.TestCase):
    def test_sellable_quantity_uses_the_explicit_maximum_not_draft_digits(self):
        for label, expected in [('最多卖出360.0014克', Decimal('360.0014')),
                                ('最多可卖出 1,234.5678 克', Decimal('1234.5678')),
                                ('最多卖出0克', Decimal(0))]:
            with self.subTest(label=label):
                self.assertEqual(sellable_panel_grams(['卖出克重(克)', '1', label, '立即卖出']), expected)

    def test_unknown_invalid_or_ambiguous_maximum_is_not_a_known_quantity(self):
        for labels in (['1'], ['最多卖出--克'], ['最多卖出NaN克'], ['最多卖出-1克'],
                       ['最多卖出1,,000克'], ['最多卖出2克', '最多卖出3克']):
            with self.subTest(labels=labels):
                self.assertIsNone(sellable_panel_grams(labels))

    def test_read_available_reuses_and_closes_a_recognized_existing_sell_panel(self):
        reader = Mock()
        reader.market_panel_visible.return_value = True
        dialog = object()
        reader.market_dialog.return_value = dialog
        reader.labels.return_value = ['卖出克重(克)', '最多卖出360.0014克', '立即卖出']
        self.assertEqual(DesktopReader.read_sellable_grams(reader, 'zheshang'), Decimal('360.0014'))
        reader.open_market_panel.assert_not_called()
        reader.gram_input_labels.assert_not_called()
        reader.close_market_panel.assert_called_once_with('zheshang', 'market_sell')
        reader.invoke.assert_not_called()

    def test_available_read_failure_still_closes_the_panel(self):
        reader = Mock()
        reader.market_panel_visible.return_value = False
        reader.labels.side_effect = ValueError('rerendered')
        with self.assertRaises(ValueError):
            DesktopReader.read_sellable_grams(reader, 'zheshang')
        reader.open_market_panel.assert_called_once_with('zheshang', 'market_sell')
        reader.close_market_panel.assert_called_once_with('zheshang', 'market_sell')

    def test_recovery_leaves_unrecognized_or_other_bank_panels_alone(self):
        reader = Mock()
        reader.market_panel_visible.return_value = False
        DesktopReader.return_from_sell_panel(reader, 'zheshang')
        reader.market_panel_visible.assert_called_once_with('zheshang', 'market_sell')
        reader.close_market_panel.assert_not_called()

    def test_close_requires_observing_panel_disappearance_on_both_sides(self):
        for action in ('market_buy', 'market_sell'):
            with self.subTest(action=action):
                reader = Mock()
                close = SimpleNamespace(CurrentIsEnabled=True, CurrentIsOffscreen=False)
                reader.elements.return_value = [close]
                for visible in (False, True):
                    reader.market_panel_visible.return_value = visible
                    reader.invoke.reset_mock()
                    with patch('monitor.jd_desktop.wait_for', side_effect=lambda read, ready: read()):
                        if visible:
                            with self.assertRaisesRegex(ValueError, 'verify the market panel'):
                                DesktopReader.close_market_panel(reader, 'zheshang', action)
                        else:
                            DesktopReader.close_market_panel(reader, 'zheshang', action)
                    reader.invoke.assert_called_once_with(close)

    def test_ambiguous_close_control_does_not_click(self):
        reader = Mock()
        close = SimpleNamespace(CurrentIsEnabled=True, CurrentIsOffscreen=False)
        reader.elements.return_value = [close, close]
        with self.assertRaises(ValueError):
            DesktopReader.close_market_panel(reader, 'zheshang', 'market_sell')
        reader.invoke.assert_not_called()

    def test_refresh_recovers_stale_sell_form_then_reads_cash_and_pending_orders(self):
        reader = object.__new__(DesktopReader)
        panel = {'kind': 'market_sell'}
        steps = []

        def close_market(bank, action):
            self.assertEqual(panel['kind'], action)
            steps.append('close_' + action)
            panel['kind'] = None

        def open_panel(kind):
            self.assertIsNone(panel['kind'])
            steps.append('open_' + kind)
            panel['kind'] = kind

        def return_orders(bank):
            if panel['kind'] == 'orders':
                steps.append('close_orders')
                panel['kind'] = None

        reader.market_panel_visible = lambda bank, action: panel['kind'] == action
        reader.close_market_panel = Mock(side_effect=close_market)
        reader.close_buy_panel = lambda bank: close_market(bank, 'market_buy')
        reader.return_from_orders = Mock(side_effect=return_orders)
        reader.open_buy_panel = Mock(side_effect=lambda bank: open_panel('market_buy'))
        reader.read = Mock(return_value={'zheshang': {'cash_cny': 20000,
                                                     'component_times': {'cash_balance': 'cash_at'}}})
        reader.select_buy_weight = Mock()
        reader.gram_input_labels = Mock(return_value=['1克起购，0.0001克递增'])
        reader.products = lambda banks, path=(): [('zheshang', object())] if path == ORDERS_PATH and panel['kind'] == 'orders' else []
        reader.open_orders_panel = Mock(side_effect=lambda bank: open_panel('orders'))
        reader.open_waiting_orders = Mock()
        pending = {'records': [], 'total_count': 0, 'complete': True}
        reader.read_pending_orders = Mock(return_value=pending)

        result = reader.refresh_panels('zheshang')

        self.assertEqual(result['cash'], (20000, 'cash_at'))
        self.assertEqual(result['pending_orders'], pending)
        self.assertIn('buy_gram_rule', result)
        self.assertIsNone(panel['kind'])
        self.assertEqual(steps, ['close_market_sell', 'open_market_buy', 'close_market_buy',
                                 'open_orders', 'close_orders'])

    def test_failed_sell_recovery_does_not_open_another_form_or_claim_fresh_inputs(self):
        reader = Mock()
        reader.return_from_sell_panel.side_effect = ValueError('close not verified')
        reader.products.return_value = []
        with patch('monitor.jd_desktop.time.sleep'), self.assertLogs('monitor.jd_desktop', level='WARNING'):
            self.assertEqual(DesktopReader.refresh_panels(reader, 'zheshang'), {})
        reader.open_buy_panel.assert_not_called()
        reader.open_orders_panel.assert_not_called()


class OrderPopupRecoveryTests(unittest.TestCase):
    def reader(self, title='止盈止损确认', *, invokable=False):
        from monitor.jd_desktop import ORDER_TABS
        reader = Mock()
        page = object()
        rectangle = lambda l,t,r,b: SimpleNamespace(left=l,top=t,right=r,bottom=b)
        dialog = SimpleNamespace(CurrentClassName='jdtm-popup', CurrentBoundingRectangle=rectangle(10,10,490,450))
        close = SimpleNamespace(CurrentIsOffscreen=False, CurrentIsEnabled=True,
                                CurrentBoundingRectangle=rectangle(450,20,470,40))
        state = {'popup': True}
        reader.products.return_value = [('zheshang',page)]
        reader.labels.side_effect = lambda scope: list(ORDER_TABS.values()) if scope is page else [title,'确认下单']
        reader.dialogs.side_effect = lambda _: [dialog] if state['popup'] else []
        reader.visible_controls.return_value = [close] if invokable else []
        reader.elements.return_value = [close]
        reader.windows.return_value = [object()]
        return reader,page,dialog,close,state

    def test_non_invokable_close_image_recovers_all_five_order_confirmations(self):
        from monitor.jd_desktop_limit_buy import discard_confirmation
        for kind,title in [('limit_buy','限价买入确认'),('limit_sell','限价卖出确认'),
                           ('take_profit','止盈止损确认'),('stop_loss','止盈止损确认'),
                           ('take_profit_stop_loss','止盈止损确认')]:
            with self.subTest(kind=kind):
                reader,page,dialog,close,state = self.reader(title)
                def clicked(*args): state['popup']=False;return True
                with patch('monitor.jd_desktop_input.click_element',side_effect=clicked) as click:
                    self.assertTrue(discard_confirmation(reader,'zheshang',{'kind':kind}))
                self.assertIs(click.call_args.args[2],close)
                reader.invoke.assert_not_called()

    def test_invokable_close_remains_scoped_to_the_verified_popup(self):
        from monitor.jd_desktop_recovery import dismiss_order_popup
        reader,page,dialog,close,state = self.reader(invokable=True)
        reader.invoke.side_effect = lambda _: state.update(popup=False)
        with patch('monitor.jd_desktop_input.click_element') as click:
            self.assertTrue(dismiss_order_popup(reader,'zheshang'))
        reader.invoke.assert_called_once_with(close)
        click.assert_not_called()

    def test_unknown_payment_and_other_kind_popups_never_click(self):
        from monitor.jd_desktop_recovery import dismiss_order_popup
        from monitor.jd_desktop_limit_buy import discard_confirmation
        for title in ('请输入支付密码','未知确认','确认撤单'):
            reader,*_ = self.reader(title)
            with patch('monitor.jd_desktop_input.click_element') as click:
                self.assertFalse(dismiss_order_popup(reader,'zheshang'))
            reader.invoke.assert_not_called();click.assert_not_called()
        reader,*_ = self.reader('限价卖出确认')
        with patch('monitor.jd_desktop_input.click_element') as click:
            self.assertFalse(discard_confirmation(reader,'zheshang',{'kind':'limit_buy'}))
        click.assert_not_called()

    def test_ambiguous_or_non_corner_images_do_not_fall_back_to_submission(self):
        from monitor.jd_desktop_recovery import dismiss_order_popup
        for images in ('duplicate','outside'):
            reader,page,dialog,close,state = self.reader()
            if images == 'duplicate': reader.elements.return_value = [close,close]
            else: close.CurrentBoundingRectangle = SimpleNamespace(left=100,top=200,right=120,bottom=220)
            with patch('monitor.jd_desktop_input.click_element') as click:
                self.assertFalse(dismiss_order_popup(reader,'zheshang'))
            click.assert_not_called();reader.invoke.assert_not_called()

    def test_close_is_not_success_until_popup_disappears(self):
        from monitor.jd_desktop_recovery import dismiss_order_popup
        reader,*_ = self.reader()
        with patch('monitor.jd_desktop_input.click_element',return_value=True), \
             patch('monitor.jd_desktop.wait_for',side_effect=lambda read,ready:read()):
            self.assertFalse(dismiss_order_popup(reader,'zheshang'))

    def test_return_reacquires_page_after_popup_closes_then_verifies_home(self):
        reader = Mock()
        state={'orders':True,'dialog':True}
        page=object()
        from monitor.jd_desktop import ORDER_TABS,PRODUCT_PATH
        reader.products.side_effect = lambda banks,path=PRODUCT_PATH: [('zheshang',page)] if path==PRODUCT_PATH or state['orders'] else []
        reader.labels.return_value = list(ORDER_TABS.values())
        reader.dialogs.side_effect = lambda _: [object()] if state['dialog'] else []
        reader.close_orders_panel.side_effect = lambda _:state.update(orders=False)
        def dismissed(*args):state['dialog']=False;return True
        with patch('monitor.jd_desktop_recovery.dismiss_order_popup',side_effect=dismissed):
            DesktopReader.return_from_orders(reader,'zheshang')
        self.assertFalse(state['orders'])
        reader.close_orders_panel.assert_called_once_with('zheshang')

    def test_core_collection_cannot_report_success_behind_an_unclosed_popup(self):
        from monitor.jd_desktop import sync_desktop
        reader,store=Mock(),Mock()
        reader.return_from_orders.side_effect=ValueError('unknown popup')
        reader.read.return_value={'zheshang':{'source':'desktop'}}
        with patch('monitor.jd_desktop.enabled_banks',return_value=['zheshang']), \
             patch('monitor.jd_desktop.record_failure') as failure, \
             patch('monitor.jd_desktop.record_success') as success, \
             self.assertLogs('monitor.jd_desktop',level='WARNING'):
            self.assertEqual(sync_desktop(store,reader),'unavailable')
        failure.assert_called_once();success.assert_not_called()

    def test_rejected_confirmation_closes_only_the_popup_and_never_submits(self):
        from monitor.jd_desktop_limit_buy import confirm,LimitBuyError
        reader=Mock();draft,final=object(),object()
        module='monitor.jd_desktop_limit_buy'
        with patch(module+'.verify_form'),patch(module+'.appointment_button',return_value=draft), \
             patch(module+'.confirmation_button',return_value=final), \
             patch(module+'.discard_confirmation',return_value=True) as cleanup:
            with self.assertRaisesRegex(LimitBuyError,'duplicate'):
                confirm(reader,'zheshang',{'kind':'take_profit_stop_loss'},Mock(side_effect=LimitBuyError('duplicate')))
        reader.invoke.assert_called_once_with(draft)
        cleanup.assert_called_once()


if __name__ == '__main__':
    unittest.main()
