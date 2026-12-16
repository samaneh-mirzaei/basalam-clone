"""Summarize a completed pool experiment without reading or changing the database."""
import argparse
import csv
import json
from math import ceil
from pathlib import Path
from statistics import mean


def percentile(values, fraction):
    ordered=sorted(values)
    return ordered[max(0,ceil(len(ordered)*fraction)-1)] if ordered else None


def summarize(root):
    root=Path(root)
    if not (root/'verified.json').exists():raise ValueError('Experiment is incomplete; verified.json is missing')
    runs=json.loads((root/'runs.json').read_text())
    summaries=[];routes=[]
    for run in runs:
        folder=root/run['folder']
        stats_paths=[p for p in (folder/'locust').glob('*_stats.csv') if '_warmup_' not in p.name]
        if len(stats_paths)!=1:raise ValueError('Expected exactly one measured stats file')
        path=stats_paths[0];metadata=json.loads(path.with_name(path.name[:-len('_stats.csv')]+'.json').read_text())
        lo,hi=metadata['measured_started_utc'],metadata['measured_completed_utc']
        with path.open(encoding='utf-8-sig',newline='') as f:stats=next(row for row in csv.DictReader(f) if row['Name']=='Aggregated')
        all_rows=[json.loads(line) for line in (folder/'request-timings.jsonl').read_text().splitlines()]
        if not any(row['route'].endswith('/health') and row['completed_utc']>hi for row in all_rows):raise ValueError('Missing post-run telemetry flush sentinel')
        if max(row['timing_dropped_before'] for row in all_rows):raise ValueError('Timing records were dropped; do not treat attribution as complete')
        rows=[row for row in all_rows if row['started_utc']>=lo and row['completed_utc']<=hi]
        if not rows:raise ValueError('No measured request timing records')
        for row in rows:
            row['unattributed_ms']=row['server_ms']-row['pool_wait_ms']-row['db_connect_ms']-row['sql_execute_ms']
        samples=[json.loads(line) for line in (folder/'process-cpu.jsonl').read_text().splitlines()]
        samples=[row for row in samples if lo<=row['utc']<=hi and not row['new_processes']]
        if not samples:raise ValueError('No primed CPU samples in measured interval')
        result=dict(**run,users=metadata['users'],spawn_rate=metadata['spawn_rate'],run_time=metadata['duration'],warm_up=metadata['warm_up'],
                    requests=int(stats['Request Count']),failures=int(stats['Failure Count']),failure_percent=100*int(stats['Failure Count'])/max(1,int(stats['Request Count'])),
                    rps=float(stats['Requests/s']),http_mean_ms=float(stats['Average Response Time']),http_p50_ms=float(stats['50%']),http_p95_ms=float(stats['95%']),http_p99_ms=float(stats['99%']),
                    server_records=len(rows),boundary_or_nonmeasurement_records=len(all_rows)-len(rows),incomplete_server_records=sum(not row['response_complete'] for row in rows),
                    sql_statements=sum(row['sql_count'] for row in rows),sql_errors=sum(row['sql_errors'] for row in rows),
                    connections_created=sum(row['connections_created'] for row in rows),wait_over_1ms_percent=100*sum(row['pool_wait_ms']>1 for row in rows)/len(rows),
                    api_cpu_core_percent=mean(row['api_cpu_core_percent'] for row in samples),locust_cpu_core_percent=mean(row['locust_cpu_core_percent'] for row in samples),
                    api_rss_max_bytes=max(row['api_rss'] for row in samples),locust_rss_max_bytes=max(row['locust_rss'] for row in samples),logical_cpus=samples[0]['logical_cpus'],
                    timing_drops=0,negative_residual_records=sum(row['unattributed_ms']<-.01 for row in rows))
        result['api_cpu_host_percent']=result['api_cpu_core_percent']/result['logical_cpus']
        result['locust_cpu_host_percent']=result['locust_cpu_core_percent']/result['logical_cpus']
        for key in ['pool_wait_ms','db_connect_ms','sql_execute_ms','server_ms','unattributed_ms']:
            values=[row[key] for row in rows]
            for label,value in [('mean',mean(values)),('p50',percentile(values,.5)),('p95',percentile(values,.95)),('p99',percentile(values,.99)),('max',max(values))]:result[key+'_'+label]=value
        summaries.append(result)
        for route,kind in sorted({(row['route'],row['query_kind']) for row in rows}):
            selected=[row for row in rows if row['route']==route and row['query_kind']==kind]
            item=dict(folder=run['folder'],route=route,query_kind=kind,records=len(selected))
            for key in ['pool_wait_ms','sql_execute_ms','server_ms','unattributed_ms']:
                item[key+'_mean']=mean(row[key] for row in selected)
                item[key+'_p95']=percentile([row[key] for row in selected],.95)
            routes.append(item)
    for name,items in [('pool-summary.csv',summaries),('route-timing-summary.csv',routes)]:
        with (root/name).open('x',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(items[0]));writer.writeheader();writer.writerows(items)
    (root/'pool-summary.json').write_text(json.dumps(summaries,indent=2),encoding='utf-8')
    for row in summaries:
        print(row['folder'],'RPS',round(row['rps'],2),'HTTP p95',row['http_p95_ms'],'pool wait mean/p95',round(row['pool_wait_ms_mean'],2),round(row['pool_wait_ms_p95'],2),'SQL mean',round(row['sql_execute_ms_mean'],2),'server mean',round(row['server_ms_mean'],2),'API/Locust CPU',round(row['api_cpu_core_percent'],1),round(row['locust_cpu_core_percent'],1),'new connections',row['connections_created'])
    return summaries


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('report',type=Path);args=parser.parse_args();summarize(args.report)
