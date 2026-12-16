"""Check measured-window attribution and CPU units on deterministic report fixtures."""
import csv
import json
from pathlib import Path

import pytest
from load_tests.pool_summary import summarize


def fixture(root, dropped=0):
    (root/'verified.json').write_text('{}')
    run=dict(folder='case',pool_size=15,max_overflow=0,scenario='anonymous',variant=None,exit_code=0,monitor_exit=0)
    (root/'runs.json').write_text(json.dumps([run]))
    folder=root/'case';(folder/'locust').mkdir(parents=True)
    meta=dict(measured_started_utc='2026-01-01T00:00:02+00:00',measured_completed_utc='2026-01-01T00:00:05+00:00',users=1,spawn_rate=1,duration='3s',warm_up='1s')
    (folder/'locust/run.json').write_text(json.dumps(meta))
    fields=['Name','Request Count','Failure Count','Requests/s','Average Response Time','50%','95%','99%']
    with (folder/'locust/run_stats.csv').open('w',newline='') as f:
        w=csv.writer(f);w.writerow(fields);w.writerow(['Aggregated',1,0,1,25,25,25,25])
    def row(second,pool,sql,server,route='/products'):
        return dict(started_utc=f'2026-01-01T00:00:0{second}+00:00',completed_utc=f'2026-01-01T00:00:0{second}+00:00',route=route,query_kind='default',pool_wait_ms=pool,sql_execute_ms=sql,server_ms=server,db_connect_ms=0,sql_count=1,sql_errors=0,connections_created=0,response_complete=True,timing_dropped_before=dropped)
    # Warm-up must not pollute measured attribution; health proves final flush.
    rows=[row(1,1000,2000,4000),row(3,5,10,25),row(6,0,0,1,'/health')]
    (folder/'request-timings.jsonl').write_text('\n'.join(map(json.dumps,rows)))
    samples=[dict(utc='2026-01-01T00:00:03+00:00',new_processes=0,api_cpu_core_percent=100,locust_cpu_core_percent=20,api_rss=1000,locust_rss=2000,logical_cpus=20)]
    (folder/'process-cpu.jsonl').write_text('\n'.join(map(json.dumps,samples)))


def test_summary_uses_measured_window_and_normalizes_cpu(tmp_path):
    fixture(tmp_path)
    result=summarize(tmp_path)[0]
    assert result['server_records']==1
    assert result['pool_wait_ms_mean']==5 and result['sql_execute_ms_mean']==10
    assert result['unattributed_ms_mean']==10
    assert result['api_cpu_core_percent']==100 and result['api_cpu_host_percent']==5
    assert result['locust_cpu_host_percent']==1


def test_dropped_telemetry_invalidates_attribution(tmp_path):
    fixture(tmp_path,dropped=1)
    with pytest.raises(ValueError,match='dropped'):summarize(tmp_path)
