"""User-run Windows restart and one-shot analysis; --plan is strictly read-only."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MODULES = ('monitor', 'monitor.web', 'monitor.jd_live_sync')
CONTROL = 'jd_desktop_auto_orders_control'


def read_state(db):
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as conn:
        rows = {r[0]:{'value':json.loads(r[1]),'at':r[2]} for r in conn.execute(
            'SELECT key,value,updated_at FROM state WHERE key IN (?,?,?,?,?)',
            (CONTROL,'ai_status:codex','model_control:codex','jd_desktop_execution_runtime','jd_desktop_lifecycle'))}
    if CONTROL not in rows:
        raise ValueError('没有已保存的自动挂撤设置；请先用 start_desktop.ps1 初始化，不猜测默认值。')
    return rows


def powershell(code, payload=None):
    result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new();$ErrorActionPreference='Stop';"+code],
        input=json.dumps(payload) if payload is not None else None,capture_output=True,text=True,
        encoding='utf-8',timeout=20,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    return json.loads(result.stdout) if result.stdout.strip() else None


def inventory(port):
    return powershell("$p=@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | ForEach-Object {"
        "@{pid=$_.ProcessId;parent=$_.ParentProcessId;command=$_.CommandLine;birth=$_.CreationDate.ToUniversalTime().Ticks.ToString()}});"
        f"$l=@(Get-NetTCPConnection -State Listen -LocalPort {int(port)} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess);"
        '@{processes=$p;listeners=$l}|ConvertTo-Json -Depth 5 -Compress')


def owned_processes(items, python):
    # Only this checkout's interpreter and exact daemon commands qualify.
    command = re.compile(r'^"?'+re.escape(str(python))+r'"?\s+-m\s+(monitor(?:\.web|\.jd_live_sync)?)(\s+--dry-run)?\s*$',re.I)
    owned = []
    for item in items:
        match = command.fullmatch(item.get('command') or '')
        if match:
            module = match[1].lower()
            if match[2] and module != 'monitor': continue
            owned.append({**item,'module':module,'dry_run':bool(match[2])})
    for module in MODULES:
        group = [p for p in owned if p['module']==module]
        identities = {p['pid'] for p in group}
        roots = [p for p in group if p['parent'] not in identities]
        if len(roots) != 1:
            raise ValueError(f'{module} 未找到唯一根进程；请人工核对，不会按进程名批量结束。')
    return owned


def build_plan(db, python, processes, listeners, *, analyze=True):
    state = read_state(db)
    owned = owned_processes(processes,python)
    web_pids = {p['pid'] for p in owned if p['module']=='monitor.web'}
    if not listeners or set(listeners)-web_pids:
        raise ValueError('网页端口未对应本仓库唯一网页服务，停止前先核对端口归属。')
    lifecycle = state.get('jd_desktop_lifecycle',{}).get('value',{})
    collector_pids = {p['pid'] for p in owned if p['module']=='monitor.jd_live_sync'}
    if lifecycle.get('version') != 1 or lifecycle.get('pid') not in collector_pids:
        raise ValueError('当前连接层尚未加载安全重启握手；首次升级请先在空闲时手动重启一次，之后可使用此脚本。')
    available = state.get('ai_status:codex',{}).get('value',{}).get('available',False)
    enabled = state.get('model_control:codex',{}).get('value',{}).get('enabled',True)
    if analyze and (not available or not enabled):
        raise ValueError('Codex 后端或模型开关未开启；本脚本不会替用户开启，请先在前端核对。')
    monitor = next(p for p in owned if p['module']=='monitor')
    mode = state.get('jd_desktop_execution_runtime',{}).get('value',{}).get('mode')
    return {'processes':owned,'control':state[CONTROL]['value'],'enable_ai':bool(available),
            'prefill':mode=='prefill','notifications':not monitor['dry_run'],'analyze':analyze}


def environment(db, plan, port):
    env = dict(os.environ)
    env.update(GOLD_MONITOR_DB=str(db),GOLD_JD_LIVE_SOURCE='desktop',GOLD_AI_TRADING_MODE='live_only',
               GOLD_AI_ANALYSTS='codex' if plan['enable_ai'] else 'none',
               GOLD_JD_DESKTOP_AUTO_PREPARE='1' if plan['prefill'] else '0',
               GOLD_WEB_HOST='127.0.0.1',GOLD_WEB_PORT=str(port),PYTHONUTF8='1',PYTHONUNBUFFERED='1')
    # The database alone owns the saved switch. Never write or restore a fallback.
    env.pop('GOLD_JD_DESKTOP_AUTO_LIMIT_ORDERS',None)
    return env


def stop_owned(processes):
    # Validate every identity before stopping any process; PID reuse must abort.
    # Input is JSON data on stdin, never interpolated command lines.
    ordered = sorted(processes,key=lambda p:p['parent'] in {x['pid'] for x in processes},reverse=True)
    powershell("$expected=@([Console]::In.ReadToEnd()|ConvertFrom-Json);"
        "foreach($e in $expected){$p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$e.pid);"
        "if(!$p -or $p.CreationDate.ToUniversalTime().Ticks.ToString() -ne $e.birth -or $p.CommandLine -cne $e.command){throw 'Process identity changed; no processes stopped.'}};"
        "foreach($e in $expected){$p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$e.pid);"
        "if($p){if($p.CreationDate.ToUniversalTime().Ticks.ToString() -ne $e.birth){throw 'PID reused.'};Stop-Process -Id $e.pid -Force}}",ordered)


def listening(port):
    try:
        with socket.create_connection(('127.0.0.1',port),timeout=.3): return True
    except OSError: return False


def launch(python, db, plan, port):
    env = environment(db,plan,port)
    tag = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
    workers = []
    for module in ('monitor.web','monitor.jd_live_sync','monitor'):
        args = [str(python),'-m',module]
        if module=='monitor' and not plan['notifications']: args.append('--dry-run')
        prefix = db.parent/f'restart-{tag}-{module.replace(".","-")}'
        with prefix.with_suffix('.log').open('xb') as out, prefix.with_suffix('.err.log').open('xb') as err:
            process = subprocess.Popen(args,cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=out,stderr=err,
                creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP)
        workers.append(process)
        print(f'{module}: PID {process.pid}, logs {prefix.name}.*',flush=True)
    return workers


def ready(db, plan, port, started):
    state = read_state(db)
    if state[CONTROL]['value'] != plan['control']:
        raise ValueError('用户在重启期间更改了自动挂撤设置；保留新值，不覆盖，也不追加手动分析。')
    def fresh(key):
        row = state.get(key,{})
        at = row.get('value',{}).get('at') or row.get('at')
        # Store.updated_at has second precision; runtime value.at retains microseconds.
        return bool(at and datetime.fromisoformat(at)>=started.replace(microsecond=0))
    return (listening(port) and fresh('jd_desktop_execution_runtime') and
            (not plan['enable_ai'] or fresh('ai_status:codex') and
             state['ai_status:codex']['value'].get('available') is True))


def queue_analysis(db):
    # Same validation, quota and idempotency as the frontend's Analyze button.
    from dataclasses import replace
    from .config import Settings
    from .manual_ai import request
    with closing(sqlite3.connect(db,timeout=10)) as conn:
        return request(conn,replace(Settings(),db_path=db,ai_trading_mode='live_only',ai_analysts=('codex',)),'codex')


def quiesce(db, plan, wait_seconds):
    from .desktop_lifecycle import REQUEST
    from .store import Store
    request_id = uuid4().hex
    store = Store(db)
    try:
        store.set_state(REQUEST,{'id':request_id,'expires_at':(datetime.now(timezone.utc)+timedelta(seconds=wait_seconds+120)).isoformat()})
    finally: store.conn.close()
    try:
        until = time.monotonic()+wait_seconds
        last_report = time.monotonic()
        pids = {p['pid'] for p in plan['processes'] if p['module']=='monitor.jd_live_sync'}
        while time.monotonic()<until:
            state = read_state(db)
            capability = state.get('jd_desktop_lifecycle',{}).get('value',{})
            if state[CONTROL]['value'] != plan['control']:
                raise ValueError('等待连接层暂停时开关已变化；保留新值，本次停止。')
            if capability.get('pid') in pids and capability.get('acknowledged_request')==request_id:
                return request_id
            if time.monotonic()-last_report>=15:
                print('连接层尚未到达空闲边界，继续等待；未停止服务。',flush=True)
                last_report = time.monotonic()
            time.sleep(.5)
        raise TimeoutError('连接层尚未确认空闲；没有停止服务，也没有改动自动挂撤开关。')
    except BaseException:
        release_pause(db,request_id)
        raise


def release_pause(db, request_id):
    from .desktop_lifecycle import REQUEST
    with closing(sqlite3.connect(db,timeout=5)) as conn, conn:
        conn.execute("DELETE FROM state WHERE key=? AND json_extract(value,'$.id')=?",(REQUEST,request_id))


def restart(db, python, port, analyze, wait_seconds):
    from .runtime_resources import slot
    first = inventory(port)
    initial = build_plan(db,python,first['processes'],first['listeners'],analyze=analyze)
    with slot(db.with_name(db.name+'.restart')) as exclusive:
        if not exclusive: raise ValueError('另一项重启正在进行。')
        deadline = time.monotonic()+wait_seconds
        print('等待当前分析／桌面操作释放运行锁；不会中断交易或改开关。',flush=True)
        while True:
            with slot(db,model=True) as idle:
                if idle:
                    current = inventory(port)
                    plan = build_plan(db,python,current['processes'],current['listeners'],analyze=analyze)
                    if plan['control'] != initial['control']:
                        raise ValueError('重启等待期间设置已变化，保留新值；本次停止。')
                    request_id = quiesce(db,plan,wait_seconds)
                    try:
                        stop_owned(plan['processes'])
                        until = time.monotonic()+10
                        while listening(port) and time.monotonic()<until: time.sleep(.2)
                        if listening(port): raise ValueError('网页端口未释放，未启动重复服务。')
                        started = datetime.now(timezone.utc)
                        workers = launch(python,db,plan,port)
                    finally: release_pause(db,request_id)
                    break
            if time.monotonic()>=deadline: raise TimeoutError('仍有分析／桌面操作或交互浏览器占用；未停止任何服务。')
            time.sleep(1)
        until = time.monotonic()+wait_seconds
        last_report = time.monotonic()
        while not ready(db,plan,port,started):
            if any(p.poll() is not None for p in workers): raise RuntimeError('有服务提前退出，请查看打印的日志；未追加手动分析。')
            if time.monotonic()>=until: raise TimeoutError('服务尚未全部就绪，请查看日志；未追加手动分析。')
            if time.monotonic()-last_report>=15:
                print('等待新网页、连接层及分析后端就绪；尚未追加手动分析。',flush=True)
                last_report = time.monotonic()
            time.sleep(1)
        print(f"服务已就绪，自动挂撤保持 {'开启' if plan['control']['enabled'] else '关闭'}。",flush=True)
        if analyze:
            item = queue_analysis(db)
            print(f"手动分析 {item['id']}：{item['status']}。排队不代表分析或挂单已完成，请在前端查看结果。",flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',action='store_true',help='Only inspect processes and saved settings; no writes, restart or analysis')
    parser.add_argument('--skip-analysis',action='store_true')
    parser.add_argument('--wait-seconds',type=int,default=180)
    parser.add_argument('--port',type=int,default=18080)
    args = parser.parse_args()
    if os.name!='nt': parser.error('仅支持 Windows 桌面模式')
    if not 1<=args.port<=65535 or not 1<=args.wait_seconds<=900: parser.error('端口或等待时长无效')
    db = ROOT/'monitor/data/desktop/monitor.db'
    python = ROOT/'.venv/Scripts/python.exe'
    if args.plan:
        current = inventory(args.port)
        plan = build_plan(db,python,current['processes'],current['listeners'],analyze=not args.skip_analysis)
        print(json.dumps({'processes':[{'pid':p['pid'],'module':p['module']} for p in plan['processes']],
            'saved_auto_orders':plan['control']['enabled'],'notifications':plan['notifications'],
            'will_analyze':plan['analyze'],'changes_applied':False},ensure_ascii=False,indent=2))
    else:
        restart(db,python,args.port,not args.skip_analysis,args.wait_seconds)
    return 0


if __name__=='__main__':
    try: sys.exit(main())
    except (ValueError,TimeoutError,RuntimeError,OSError,subprocess.SubprocessError) as exc:
        print(f'重启未全部完成：{exc}',file=sys.stderr)
        sys.exit(1)
