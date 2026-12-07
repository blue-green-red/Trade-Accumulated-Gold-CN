"""Restart planning and handshake tests; never stop, start, or trade in a real process."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from monitor import desktop_restart as restart, desktop_lifecycle as lifecycle
from monitor.store import Store

PYTHON = Path('C:/gold/.venv/Scripts/python.exe')


def processes():
    rows = []
    for index,module in enumerate(restart.MODULES):
        parent = 10+index*2
        for pid,owner in ((parent,1),(parent+1,parent)):
            rows.append({'pid':pid,'parent':owner,'birth':'1234','command':f'"{PYTHON}" -m {module}'})
    return rows


def state(enabled=True):
    return {restart.CONTROL:{'value':{'enabled':enabled,'generation':8,'changed_at':'saved'},'at':'old'},
            'ai_status:codex':{'value':{'available':True},'at':'old'},
            'model_control:codex':{'value':{'enabled':True},'at':'old'},
            'jd_desktop_lifecycle':{'value':{'version':1,'pid':15},'at':'old'},
            'jd_desktop_execution_runtime':{'value':{'mode':'auto_orders' if enabled else 'readonly'},'at':'old'}}


class DesktopRestartTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name)/'live.db'

    def plan(self,enabled=True):
        with patch.object(restart,'read_state',return_value=state(enabled)):
            return restart.build_plan(self.db,PYTHON,processes(),[13])

    def test_exact_interpreter_modules_and_unique_roots_only(self):
        unrelated = [{'pid':99,'parent':1,'command':'"C:/another/python.exe" -m monitor'}]
        self.assertEqual(len(restart.owned_processes(processes()+unrelated,PYTHON)),6)
        with self.assertRaisesRegex(ValueError,'唯一根进程'):
            restart.owned_processes(processes()+[{**processes()[0],'pid':77}],PYTHON)
        with self.assertRaises(ValueError): restart.owned_processes(processes()[:-2],PYTHON)

    @unittest.skipUnless(os.name=='nt','Windows PowerShell interoperability')
    def test_powershell_decodes_multiple_identities_before_stopping_children(self):
        # Stub OS operations inside PowerShell; exercise real stdin/ConvertFrom-Json,
        # identity comparisons and ordering without stopping any Windows process.
        native = restart.powershell
        results = []
        prefix = "$script:stopped=@();function Get-CimInstance {param($ClassName,$Filter)" \
            "$wanted=[int]($Filter -replace 'ProcessId=','');foreach($row in $expected){if($row.pid -eq $wanted){" \
            "return [pscustomobject]@{CreationDate=[datetime]::new([long]$row.birth,[DateTimeKind]::Utc);CommandLine=$row.command}}}};" \
            "function Stop-Process {param($Id,[switch]$Force)$script:stopped+=([int]$Id)};"
        def fake_operations(code,payload):
            results.append(native(prefix+code+';ConvertTo-Json -InputObject @($script:stopped) -Compress',payload))
        with patch.object(restart,'powershell',side_effect=fake_operations):
            restart.stop_owned(processes())
        self.assertEqual(results[0][:3],[11,13,15])
        self.assertEqual(set(results[0]),{10,11,12,13,14,15})

    def test_plan_preserves_both_switch_states_and_notification_mode(self):
        for enabled in (True,False):
            plan = self.plan(enabled)
            self.assertEqual(plan['control'],state(enabled)[restart.CONTROL]['value'])
            with patch.dict('os.environ',{'GOLD_JD_DESKTOP_AUTO_LIMIT_ORDERS':'1'}):
                env = restart.environment(self.db,plan,18080)
            self.assertNotIn('GOLD_JD_DESKTOP_AUTO_LIMIT_ORDERS',env)
            self.assertTrue(plan['notifications'])
        rows = processes()
        for row in rows[:2]: row['command'] += ' --dry-run'
        with patch.object(restart,'read_state',return_value=state()):
            self.assertFalse(restart.build_plan(self.db,PYTHON,rows,[13])['notifications'])

    def test_unknown_port_disabled_model_or_legacy_collector_fails_before_mutation(self):
        for values,listeners in ((state(),[999]),(state(),[])):
            with patch.object(restart,'read_state',return_value=values), self.assertRaises(ValueError):
                restart.build_plan(self.db,PYTHON,processes(),listeners)
        for key,field,value in (('model_control:codex','enabled',False),('ai_status:codex','available',False),
                                ('jd_desktop_lifecycle','pid',999),('jd_desktop_lifecycle','version',0)):
            values = state()
            values[key]['value'][field] = value
            with patch.object(restart,'read_state',return_value=values), self.assertRaises(ValueError):
                restart.build_plan(self.db,PYTHON,processes(),[13])

    def test_pauses_only_at_ack_boundary_and_expires_without_changing_switch(self):
        store = Store(self.db)
        self.addCleanup(store.conn.close)
        store.set_state(restart.CONTROL,{'enabled':True,'generation':8})
        lifecycle.register(store)
        now = datetime.now(timezone.utc)
        store.set_state(lifecycle.REQUEST,{'id':'request1','expires_at':(now+timedelta(seconds=20)).isoformat()})
        self.assertTrue(lifecycle.paused(store,now))
        self.assertEqual(store.get_state(lifecycle.CAPABILITY)['acknowledged_request'],'request1')
        self.assertFalse(lifecycle.paused(store,now+timedelta(seconds=21)))
        self.assertEqual(store.get_state(restart.CONTROL),{'enabled':True,'generation':8})

    def test_request_cleanup_only_removes_its_own_pause(self):
        store = Store(self.db)
        self.addCleanup(store.conn.close)
        store.set_state(lifecycle.REQUEST,{'id':'newer','expires_at':'2099-01-01T00:00:00+00:00'})
        restart.release_pause(self.db,'older')
        self.assertEqual(store.get_state(lifecycle.REQUEST)['id'],'newer')
        restart.release_pause(self.db,'newer')
        self.assertIsNone(store.get_state(lifecycle.REQUEST))

    def test_changed_switch_aborts_without_restoring_old_value(self):
        plan = self.plan()
        with patch.object(restart,'read_state',return_value=state(False)), self.assertRaisesRegex(ValueError,'保留新值'):
            restart.ready(self.db,plan,18080,datetime.now(timezone.utc))

    def test_stop_is_impossible_before_collector_ack(self):
        current = {'processes':processes(),'listeners':[13]}
        with (patch.object(restart,'inventory',return_value=current), patch.object(restart,'build_plan',return_value=self.plan()),
              patch('monitor.runtime_resources.slot',return_value=nullcontext(True)),
              patch.object(restart,'quiesce',side_effect=TimeoutError('still busy')),
              patch.object(restart,'stop_owned') as stop, patch.object(restart,'launch') as launch,
              patch.object(restart,'queue_analysis') as analyze):
            with self.assertRaises(TimeoutError): restart.restart(self.db,PYTHON,18080,True,1)
        stop.assert_not_called()
        launch.assert_not_called()
        analyze.assert_not_called()

    def test_analysis_request_reuses_frontend_validator(self):
        store = Store(self.db)
        store.conn.close()
        with patch('monitor.manual_ai.request',return_value={'id':'once','status':'queued'}) as request:
            result = restart.queue_analysis(self.db)
        self.assertEqual(result['id'],'once')
        self.assertEqual(request.call_count,1)
        self.assertEqual(request.call_args.args[-1],'codex')

    def test_ack_stop_launch_ready_then_queue_once(self):
        steps = []
        current = {'processes':processes(),'listeners':[13]}
        plan = self.plan()
        with (patch.object(restart,'inventory',return_value=current), patch.object(restart,'build_plan',return_value=plan),
              patch('monitor.runtime_resources.slot',side_effect=lambda *a,**k:nullcontext(True)),
              patch.object(restart,'quiesce',side_effect=lambda *a:steps.append('ack') or 'pause'),
              patch.object(restart,'stop_owned',side_effect=lambda *a:steps.append('stop')),
              patch.object(restart,'listening',return_value=False),
              patch.object(restart,'launch',side_effect=lambda *a:steps.append('launch') or []),
              patch.object(restart,'release_pause',side_effect=lambda *a:steps.append('release')),
              patch.object(restart,'ready',side_effect=lambda *a:steps.append('ready') or True),
              patch.object(restart,'queue_analysis',side_effect=lambda *a:steps.append('analyze') or {'id':'one','status':'queued'})):
            restart.restart(self.db,PYTHON,18080,True,1)
        self.assertEqual(steps,['ack','stop','launch','release','ready','analyze'])

    def test_failed_launch_releases_pause_and_never_queues_analysis(self):
        current = {'processes':processes(),'listeners':[13]}
        with (patch.object(restart,'inventory',return_value=current), patch.object(restart,'build_plan',return_value=self.plan()),
              patch('monitor.runtime_resources.slot',side_effect=lambda *a,**k:nullcontext(True)),
              patch.object(restart,'quiesce',return_value='pause'), patch.object(restart,'stop_owned'),
              patch.object(restart,'listening',return_value=False), patch.object(restart,'launch',side_effect=OSError('startup failed')),
              patch.object(restart,'release_pause') as release, patch.object(restart,'queue_analysis') as analyze):
            with self.assertRaises(OSError): restart.restart(self.db,PYTHON,18080,True,1)
        release.assert_called_once_with(self.db,'pause')
        analyze.assert_not_called()


if __name__ == '__main__': unittest.main()
