import os
import unittest
from io import BytesIO
from unittest.mock import patch
from monitor.config import Settings
from net_proxy import apply_proxy,model_environment,PROXY_KEYS


class DataRoutingTests(unittest.TestCase):
    def test_parent_direct_child_model_proxy_without_mutating_parent(self):
        inherited={k:'http://invalid:9999' for k in PROXY_KEYS}
        with patch.dict(os.environ,{**inherited,'NO_PROXY':'localhost'},clear=True):
            self.assertEqual(apply_proxy(),'http://127.0.0.1:7890')
            for key in PROXY_KEYS:self.assertNotIn(key,os.environ)
            env=model_environment()
            self.assertEqual(env['https_proxy'],'http://127.0.0.1:7890')
            self.assertEqual(env['NO_PROXY'],'localhost')
            for key in PROXY_KEYS:self.assertNotIn(key,os.environ)
            self.assertEqual(apply_proxy(),'http://127.0.0.1:7890')

    def test_explicit_empty_disables_model_proxy_as_well(self):
        with patch.dict(os.environ,{'GOLD_TRADING_HTTP_PROXY':'','HTTPS_PROXY':'http://invalid'},clear=True):
            apply_proxy();self.assertEqual(model_environment(),dict(os.environ))
            for key in PROXY_KEYS:self.assertNotIn(key,model_environment())

    def test_macro_proxy_uses_only_the_feed_opener(self):
        from macro_data import SCAN_URL, _get_json

        proxy = 'http://127.0.0.1:9987'
        with (patch.dict(os.environ, {'GOLD_MACRO_HTTP_PROXY': proxy}, clear=True),
              patch('macro_data.urllib.request.build_opener') as build,
              patch('macro_data.urllib.request.urlopen') as direct):
            build.return_value.open.return_value = BytesIO(b'{"data": []}')
            self.assertEqual(_get_json(SCAN_URL), {'data': []})
            self.assertEqual(build.call_args.args[0].proxies, {'http': proxy, 'https': proxy})
            direct.assert_not_called()
            self.assertTrue(all(key not in os.environ for key in PROXY_KEYS))
