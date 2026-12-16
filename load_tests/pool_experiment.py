"""Read-only local pool experiment. Run with the application's Python."""
import argparse
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

import psutil
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from load_tests.config import DISPOSABLE_DATABASES

ROOT = Path(__file__).resolve().parents[1]
PROFILES = [(15,0),(15,15),(30,0),(30,15)]


def stop_tree(process):
    try:
        children=psutil.Process(process.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        children=[]
    for child in reversed(children):
        try:child.terminate()
        except psutil.NoSuchProcess:pass
    if process.poll() is None:process.terminate()
    _,alive=psutil.wait_procs(children,timeout=10)
    for child in alive:
        try:child.kill()
        except psutil.NoSuchProcess:pass
    try:process.wait(timeout=10)
    except subprocess.TimeoutExpired:process.kill();process.wait()


def cpu_tree(pid, cache):
    total=0.;rss=0;fresh=0;members=[]
    try:members=[psutil.Process(pid),*psutil.Process(pid).children(recursive=True)]
    except psutil.NoSuchProcess:pass
    for process in members:
        try:
            key=(process.pid,process.create_time())
            previous=cache.setdefault(key,process)
            if key not in cache.get('primed',set()):
                previous.cpu_percent();cache.setdefault('primed',set()).add(key);fresh+=1
            else:total+=previous.cpu_percent()
            rss+=previous.memory_info().rss
        except (psutil.NoSuchProcess,psutil.AccessDenied):pass
    return total,rss,fresh


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True,choices=sorted(DISPOSABLE_DATABASES))
    parser.add_argument('--confirm-disposable',required=True)
    parser.add_argument('--fixtures',type=Path,required=True)
    parser.add_argument('--pool',nargs=2,type=int,action='append',metavar=('SIZE','OVERFLOW'))
    parser.add_argument('--users',type=int,default=1000)
    parser.add_argument('--spawn-rate',type=float,default=20)
    parser.add_argument('--run-time',default='180s')
    parser.add_argument('--warm-up',default='60s')
    parser.add_argument('--locust-python',default=str(ROOT/'load_tests/.venv/Scripts/python.exe'))
    args=parser.parse_args()
    url=make_url(os.environ['BASALAM_DATABASE_URL'])
    if args.confirm_disposable!=args.database or url.database!=args.database or url.host not in {'localhost','127.0.0.1'} or url.drivername!='postgresql+psycopg':
        parser.error('Explicit local disposable database and matching URL required')
    if args.users<1 or args.spawn_rate<=0:parser.error('Positive users/spawn rate required')
    profiles=args.pool or PROFILES
    if any(size<1 or overflow<0 for size,overflow in profiles):parser.error('Pool size must be positive and overflow nonnegative')
    fixtures=json.loads(args.fixtures.read_text(encoding='utf-8-sig'))
    db=create_engine(url,hide_parameters=True)
    with db.connect() as c:
        assert c.scalar(text('select current_database()'))==args.database
        identity=dict(database=args.database,products=c.scalar(text('select count(*) from products')),revision=c.scalar(text('select version_num from alembic_version')))
        maximum=int(c.scalar(text('show max_connections')));reserved=int(c.scalar(text('show superuser_reserved_connections')))
        occupied=c.scalar(text('select count(*) from pg_stat_activity'))
    db.dispose()
    if maximum-reserved-occupied<max(size+overflow for size,overflow in profiles)+5:parser.error('Insufficient PostgreSQL headroom for 45 test connections plus monitoring; no limits were changed')
    out=ROOT/'load_tests/reports'/datetime.now(timezone.utc).strftime('pool-experiment-%Y%m%dT%H%M%SZ');out.mkdir()
    (out/'identity.json').write_text(json.dumps(dict(**identity,max_connections=maximum,reserved=reserved,preflight_sessions=occupied),indent=2))
    print('REPORT_ROOT',out,flush=True)
    env={k:v for k,v in os.environ.items() if not k.startswith(('LOAD_TEST_','LOCUST_','TEST_USER_')) and k!='BASALAM_TIMING_FILE'}
    env['PYTHONDONTWRITEBYTECODE']='1'
    results=[]
    jobs=[(s,o,'product-variants','search-selective') for s,o in profiles]+[(s,o,'anonymous',None) for s,o in reversed(profiles)]
    for size,overflow,scenario,variant in jobs:
        name=f'pool-{size}-overflow-{overflow}-{scenario}'
        folder=out/name;folder.mkdir();api=monitor=client=None
        logs=[]
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        base=f'http://127.0.0.1:{port}';runenv={**env,'BASE_URL':base}
        apienv={**runenv,'BASALAM_DATABASE_POOL_SIZE':str(size),'BASALAM_DATABASE_MAX_OVERFLOW':str(overflow),'BASALAM_TIMING_FILE':str(folder/'request-timings.jsonl')}
        print('START',name,flush=True)
        try:
            log=(folder/'api.log').open('w',encoding='utf-8');logs.append(log)
            api=subprocess.Popen([sys.executable,'-B','-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(port),'--workers','1'],cwd=ROOT,env=apienv,stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(150):
                try:
                    with urllib.request.urlopen(base+'/ready',timeout=1) as response:assert response.status==200
                    break
                except Exception:
                    if api.poll() is not None:raise RuntimeError('API failed: '+str(folder/'api.log'))
                    time.sleep(.1)
            else:raise RuntimeError('API readiness timed out')
            # Validate real HTTP -> worker -> SQL/pool attribution before load.
            with urllib.request.urlopen(base+'/api/v1/products?q=Bulk%20fixture%20product%2074',timeout=15) as response:assert response.status==200
            time.sleep(.3)
            probe=[json.loads(line) for line in (folder/'request-timings.jsonl').read_text().splitlines()]
            assert any(row['route'].endswith('/products') and row['query_kind']=='search' and row['sql_count'] and row['sql_execute_ms']>0 and row['request_id'] for row in probe)
            stop=folder/'monitor.stop'
            log=(folder/'monitor.log').open('w',encoding='utf-8');logs.append(log)
            monitor=subprocess.Popen([sys.executable,'-B','-m','load_tests.capture_benchmark','monitor','--database',args.database,'--seconds','3600','--interval','2','--stop-file',str(stop),'--output',str(folder/'metrics')],cwd=ROOT,env=runenv,stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(150):
                if (folder/'metrics/io-before.json').exists():break
                if monitor.poll() is not None:raise RuntimeError('Monitor failed')
                time.sleep(.1)
            else:raise RuntimeError('Monitor startup timed out')
            command=[args.locust_python,'-B','-m','load_tests.run','--scenario',scenario,'--users',str(args.users),'--spawn-rate',str(args.spawn_rate),'--run-time',args.run_time,'--warm-up',args.warm_up,'--fixtures',str(args.fixtures.resolve()),'--random-seed','42']
            if variant:command+=['--variant',variant]
            log=(folder/'launcher.log').open('w',encoding='utf-8');logs.append(log)
            client=subprocess.Popen(command,cwd=ROOT,env={**runenv,'LOAD_TEST_REPORT_DIR':str(folder/'locust')},stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
            cache={};started=time.monotonic();last=started
            with (folder/'process-cpu.jsonl').open('w',encoding='utf-8',buffering=1) as samples:
                while client.poll() is None:
                    api_cpu,api_rss,api_new=cpu_tree(api.pid,cache)
                    locust_cpu,locust_rss,locust_new=cpu_tree(client.pid,cache)
                    samples.write(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(),api_cpu_core_percent=api_cpu,locust_cpu_core_percent=locust_cpu,api_rss=api_rss,locust_rss=locust_rss,new_processes=api_new+locust_new,logical_cpus=psutil.cpu_count()))+'\n')
                    time.sleep(.5)
                    if time.monotonic()-last>=30:
                        print('RUNNING',name,round(time.monotonic()-started),'seconds',flush=True);last=time.monotonic()
            code=client.returncode
            stop.write_text('stop')
            monitor.wait(timeout=20)
            time.sleep(2)
            with urllib.request.urlopen(base+'/health',timeout=5) as response:assert response.status==200
            time.sleep(.5)
            entry=dict(folder=name,pool_size=size,max_overflow=overflow,scenario=scenario,variant=variant,exit_code=code,monitor_exit=monitor.returncode)
            results.append(entry);(out/'runs.json').write_text(json.dumps(results,indent=2))
            print('FINISHED',name,'exit',code,flush=True)
            if code not in (0,1) or monitor.returncode:raise RuntimeError('Benchmark infrastructure failure')
        finally:
            if client is not None and client.poll() is None:stop_tree(client)
            if monitor is not None and monitor.poll() is None:
                (folder/'monitor.stop').write_text('stop')
                try:monitor.wait(timeout=20)
                except subprocess.TimeoutExpired:stop_tree(monitor)
            if api is not None:stop_tree(api)
            for log in logs:log.close()
        time.sleep(5)
    db=create_engine(url,hide_parameters=True)
    with db.connect() as c:
        after=dict(database=c.scalar(text('select current_database()')),products=c.scalar(text('select count(*) from products')),revision=c.scalar(text('select version_num from alembic_version')))
    db.dispose();assert after==identity
    (out/'verified.json').write_text(json.dumps(dict(database_after=after,runs=len(results),defaults_unchanged=True),indent=2))
    print('COMPLETE',out,flush=True)


if __name__=='__main__':main()
