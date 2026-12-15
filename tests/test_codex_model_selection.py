"""Model changes are persistent preferences, tested without live CLI or JD actions."""
import base64
from dataclasses import replace
from datetime import datetime,timezone
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch,Mock
from monitor import codex_model_selection as models
from monitor.config import Settings
from monitor.store import Store
from monitor.controls import control,set_enabled
from monitor.web import Handler,ThreadingHTTPServer

CHOICES=[{'id':'gpt-6.2-sol','name':'GPT-6.2-Sol'},{'id':'gpt-6.2-astra','name':'GPT-6.2-Astra'}]

class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        work=TemporaryDirectory();self.addCleanup(work.cleanup)
        self.store=Store(Path(work.name)/'test.db');self.addCleanup(self.store.conn.close)
        self.conn=self.store.conn
        self.settings=replace(Settings(),db_path=Path(work.name)/'test.db',codex_model='gpt-6.2-sol',ai_analysts=('codex',))
        self.enterContext(patch.object(models,'catalog',return_value=(CHOICES,'2026-12-04')))

    def test_persistence_idempotence_and_no_implicit_analysis_or_switch_changes(self):
        self.assertEqual(models.read(self.conn,self.settings)['source'],'configuration')
        before=control(self.conn,'codex')
        a=models.set_model(self.conn,self.settings,'gpt-6.2-astra')
        b=models.set_model(self.conn,self.settings,'gpt-6.2-astra')
        self.assertEqual(a['revision'],b['revision'])
        self.assertEqual(models.read(self.conn,replace(self.settings,codex_model='other'))['model'],'gpt-6.2-astra')
        self.assertEqual(control(self.conn,'codex'),before)
        for key in ['ai_manual:codex','ai_events:codex','jd_desktop_review','jd_desktop_auto_orders']:
            self.assertIsNone(self.store.get_state(key))
        self.assertEqual(models.set_model(self.conn,self.settings,'')['model'],'')

    def test_invalid_or_unlisted_models_are_rejected_without_replacing_preference(self):
        for value in [None,True,1,{},'--model=x','x; echo y','gpt-unknown','a'*101,'gpt-6.2-sol\n']:
            with self.subTest(value=value),self.assertRaises(ValueError):models.set_model(self.conn,self.settings,value)
        self.assertEqual(models.read(self.conn,self.settings)['model'],'gpt-6.2-sol')

    def test_current_config_and_default_remain_available_without_catalog(self):
        with patch.object(models,'catalog',return_value=([],None)):
            self.assertEqual(models.status(self.conn,self.settings)['choices'][0]['id'],'gpt-6.2-sol')
            models.set_model(self.conn,self.settings,'gpt-6.2-sol')
            with self.assertRaises(ValueError):models.set_model(self.conn,self.settings,'gpt-6.2-astra')
            self.assertEqual(models.set_model(self.conn,self.settings,'')['model'],'')

    def test_selection_is_frozen_for_the_running_analysis(self):
        self.conn.execute('CREATE TABLE ai_runs(id INTEGER PRIMARY KEY,analyst TEXT,status TEXT)')
        self.conn.execute('CREATE TABLE ai_views(model TEXT,ts TEXT,analyst TEXT,error TEXT)')
        self.conn.execute("INSERT INTO ai_runs VALUES(1,'codex','running')");self.conn.commit()
        a=SimpleNamespace(settings=self.settings)
        selected=models.bind_analysis(a,self.conn)
        with self.conn:models.record_inflight(self.conn,selected,1,'2026-12-04')
        models.set_model(self.conn,self.settings,'gpt-6.2-astra')
        self.assertEqual(a.model,'gpt-6.2-sol')
        state=models.status(self.conn,self.settings)
        self.assertEqual(state['model'],'gpt-6.2-astra');self.assertEqual(state['running']['model'],'gpt-6.2-sol')
        self.conn.execute("UPDATE ai_runs SET status='completed'");self.conn.commit()
        self.assertIsNone(models.status(self.conn,self.settings)['running'])
        models.bind_analysis(a,self.conn);self.assertEqual(a.model_label,'codex:gpt-6.2-astra')

    def test_control_page_allows_preselecting_while_model_paused(self):
        from monitor.page_data import _controls
        from monitor.model_visibility import dashboard_visible
        set_enabled(self.conn,'codex',False)
        data={'trading_mode':'live_only','model_controls':_controls(self.conn,self.settings,include_models=True)}
        # Settings remain visible independently of hidden research/history.
        result=dashboard_visible(self.conn,data)['model_controls'][0]
        self.assertFalse(result['enabled']);self.assertEqual(result['model_selection']['model'],'gpt-6.2-sol')
        self.assertIsNone(result['model_selection']['last_completed'])

    def test_http_route_auth_origin_strict_payload_and_no_analysis_side_effects(self):
        class Local(Handler):
            password='test-only'
            def log_message(self,*args):pass
        Local.settings=self.settings
        server=ThreadingHTTPServer(('127.0.0.1',0),Local);worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        auth='Basic '+base64.b64encode(b'user:test-only').decode()
        def post(body,extra=None,authenticated=True):
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port)
            headers={'Content-Type':'application/json','X-Gold-Control':'1',**({'Authorization':auth} if authenticated else {}),**(extra or {})}
            conn.request('POST','/api/models/codex/model',json.dumps(body),headers);r=conn.getresponse();data=r.read();conn.close();return r.status,data
        try:
            self.assertEqual(post({'model':'gpt-6.2-astra'},authenticated=False)[0],401)
            self.assertEqual(post({'model':'gpt-6.2-astra'},{'Origin':'https://other.test'})[0],403)
            for body in ({'model':True},{'model':'--bad'},{'model':'gpt-unknown'},{'model':'gpt-6.2-sol','enabled':True}):self.assertEqual(post(body)[0],400)
            self.assertEqual(post({'model':'gpt-6.2-astra'})[0],200)
            self.assertEqual(models.read(self.conn,self.settings)['model'],'gpt-6.2-astra')
            self.assertIsNone(self.store.get_state('ai_manual:codex'))
        finally:server.shutdown();server.server_close();worker.join()

class ModelCatalogTests(unittest.TestCase):
    def write_catalog(self,root,version,models_list,identity='test-account'):
        (Path(root)/'models_cache.json').write_text(json.dumps({'fetched_at':'2026-12-15',
            'client_version':version,'identity':identity,'models':[
                {'slug':model,'display_name':model,'visibility':'list'} for model in models_list]}),encoding='utf-8')

    def test_older_desktop_overwrite_does_not_remove_new_cli_models(self):
        with TemporaryDirectory() as tmp,patch.dict('os.environ',{'CODEX_HOME':tmp}):
            self.write_catalog(tmp,'0.177.4',['gpt-6.3-astra','gpt-6.2-sol'])
            expected=models.catalog()
            self.write_catalog(tmp,'0.174.0',['gpt-6.2-sol'])
            self.assertEqual(models.catalog(),expected)

    def test_same_version_refresh_can_remove_models_instead_of_unioning_forever(self):
        with TemporaryDirectory() as tmp,patch.dict('os.environ',{'CODEX_HOME':tmp}):
            self.write_catalog(tmp,'0.177.4',['gpt-6.3-astra','gpt-6.2-sol']);models.catalog()
            self.write_catalog(tmp,'0.177.4',['gpt-6.2-sol'])
            self.assertEqual([m['id'] for m in models.catalog()[0]],['gpt-6.2-sol'])
            self.write_catalog(tmp,'0.174.0',['gpt-6.2-sol'])
            self.assertEqual([m['id'] for m in models.catalog()[0]],['gpt-6.2-sol'])

    def test_account_change_cannot_reuse_another_accounts_newer_catalog(self):
        with TemporaryDirectory() as tmp,patch.dict('os.environ',{'CODEX_HOME':tmp}):
            self.write_catalog(tmp,'0.177.4',['gpt-6.3-astra']);models.catalog()
            self.write_catalog(tmp,'0.174.0',['gpt-6.2-sol'],identity='different-test-account')
            self.assertEqual([m['id'] for m in models.catalog()[0]],['gpt-6.2-sol'])

    def test_client_identity_changes_but_login_account_scope_is_preserved(self):
        with TemporaryDirectory() as tmp,patch.dict('os.environ',{'CODEX_HOME':tmp}):
            auth=Path(tmp)/'auth.json'
            auth.write_text(json.dumps({'auth_mode':'chatgpt','tokens':{
                'account_id':'test-a','access_token':'synthetic-token-must-not-be-copied'}}))
            self.write_catalog(tmp,'0.177.4',['gpt-6.3-astra'],identity='new-cli-identity');models.catalog()
            saved=(Path(tmp)/'gold-monitor-models-cache.json').read_text()
            self.assertNotIn('synthetic-token',saved);self.assertNotIn('test-a',saved)
            self.write_catalog(tmp,'0.174.0',['gpt-6.2-sol'],identity='old-desktop-identity')
            self.assertEqual(models.catalog()[0][0]['id'],'gpt-6.3-astra')
            auth.write_text(json.dumps({'auth_mode':'chatgpt','tokens':{'account_id':'test-b'}}))
            self.assertEqual(models.catalog()[0][0]['id'],'gpt-6.2-sol')

    def test_damaged_owned_cache_and_unwritable_home_do_not_break_the_picker(self):
        with TemporaryDirectory() as tmp,patch.dict('os.environ',{'CODEX_HOME':tmp}):
            self.write_catalog(tmp,'0.177.4',['gpt-6.3-astra'])
            (Path(tmp)/'gold-monitor-models-cache.json').write_text('broken')
            with patch.object(models.os,'replace',side_effect=PermissionError):
                self.assertEqual(models.catalog()[0][0]['id'],'gpt-6.3-astra')
            self.assertFalse(list(Path(tmp).glob('.gold-models-*.tmp')))

    def test_cli_home_cache_is_sanitized_and_missing_or_bad_cache_is_harmless(self):
        with TemporaryDirectory() as tmp,patch.dict('os.environ',{'CODEX_HOME':tmp}):
            self.assertEqual(models.catalog(),([],None))
            p=Path(tmp)/'models_cache.json'
            p.write_text(json.dumps({'fetched_at':'today','models':[{'slug':'gpt-6.2-sol','display_name':'Sol','visibility':'list','secret':'hidden'}, {'slug':'gpt-hidden','visibility':'hide'}, {'slug':'--bad','visibility':'list'}]}))
            choices,at=models.catalog();self.assertEqual(choices,[{'id':'gpt-6.2-sol','name':'Sol'}]);self.assertEqual(at,'today')
            p.write_text('broken');self.assertEqual(models.catalog(),([],None))

class ModelRuntimeTests(unittest.TestCase):
    def test_actual_cli_arguments_change_next_round_and_session_is_not_resumed_under_new_model(self):
        import test_ai_speed as fixtures
        f=fixtures.SpeedTests();f.setUp();self.addCleanup(f.tearDown)
        with patch.object(models,'catalog',return_value=(CHOICES,'today')):
            models.set_model(f.store.conn,f.settings,'gpt-6.2-astra')
            original=f.a._run_process
            def process(cmd,**kwargs):
                self.assertEqual(cmd[cmd.index('-m')+1],'gpt-6.2-astra')
                models.set_model(f.store.conn,f.settings,'gpt-6.2-sol')
                return original(cmd,**kwargs)
            f.a._run_process=process
            self.assertIsNotNone(f.a.analyze(f.ctx,'first',run_id='model-first'))
            self.assertEqual(f.a.model,'gpt-6.2-astra')
            f.a._run_process=original
            self.assertIsNotNone(f.a.analyze(f.ctx,'second',run_id='model-second'))
            self.assertEqual(f.calls[-1][0][f.calls[-1][0].index('-m')+1],'gpt-6.2-sol')
            self.assertNotIn('resume',f.calls[-1][0])
            labels=[r[0] for r in f.store.conn.execute('SELECT model FROM ai_views WHERE error IS NULL ORDER BY rowid')]
            self.assertEqual(labels,['codex:gpt-6.2-astra','codex:gpt-6.2-sol'])

if __name__=='__main__':unittest.main()
