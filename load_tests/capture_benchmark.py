"""Capture existing-app diagnostics from the project root using its Python environment."""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil
from sqlalchemy import text
from redis.exceptions import RedisError
from app.services.catalog_cache import catalog_cache
from app.data.session import engine
from load_tests.config import DISPOSABLE_DATABASES


def save(path, data):
    with path.open('x', encoding='utf-8') as output:
        json.dump(data, output, indent=2, default=str)


def wait_for_stop(stop_file, seconds):
    """Notice shutdown signals without waiting out the sampling interval."""
    deadline = time.monotonic() + seconds
    while True:
        if stop_file is not None and stop_file.exists():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.1, remaining))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['plans', 'monitor'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--database', choices=sorted(DISPOSABLE_DATABASES), default='basalam_loadtest')
    parser.add_argument('--seconds', type=int, default=600)
    parser.add_argument('--interval', type=float, default=2)
    parser.add_argument('--stop-file', type=Path, help='Stop gracefully when this file appears')
    args = parser.parse_args()
    if args.seconds <= 0 or args.interval <= 0:
        parser.error('seconds and interval must be positive')
    args.output.mkdir(parents=True, exist_ok=True)
    with engine().connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
        def rows(sql):
            return [dict(row) for row in conn.execute(text(sql)).mappings()]

        identity = rows("SELECT current_database() AS database, version(), current_setting('track_io_timing') AS track_io_timing")
        if identity[0]['database'] != args.database:
            raise RuntimeError(f'Expected the disposable database {args.database}')
        save(args.output / 'identity.json', identity)
        if args.mode == 'plans':
            queries = {
                'products': "SELECT p.* FROM products p JOIN shops s ON s.id=p.shop_id WHERE p.status='published' AND s.status='active' ORDER BY p.created_at DESC,p.id DESC LIMIT 21",
                'shops': "SELECT * FROM shops WHERE status='active' ORDER BY created_at DESC,id DESC LIMIT 21",
                'categories': "SELECT * FROM categories WHERE is_active IS TRUE ORDER BY id",
            }
            for name, query in queries.items():
                plan = conn.execute(text('EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON) ' + query)).scalar_one()
                save(args.output / (name + '-plan.json'), {'sql': query, 'plan': plan})
            print('Saved SELECT plans to', args.output)
            return

        cache = catalog_cache()

        def snapshot(suffix):
            if cache is not None:
                try:
                    info = cache.client.info()
                    metrics = {key: info.get(key) for key in (
                        "used_memory", "used_memory_peak", "maxmemory", "evicted_keys", "expired_keys",
                        "keyspace_hits", "keyspace_misses",
                    )}
                except RedisError:
                    metrics = {"available": False}
                save(args.output / ("redis-" + suffix + ".json"), metrics)
            save(args.output / ('database-' + suffix + '.json'), rows("SELECT * FROM pg_stat_database WHERE datname=current_database()"))
            save(args.output / ('io-' + suffix + '.json'), rows('SELECT * FROM pg_stat_io'))

        snapshot('before')
        processes = {}
        psutil.cpu_percent()
        deadline = time.monotonic() + args.seconds
        print('Capturing every', args.interval, 'seconds. Stop with Ctrl+C after Locust ends.', flush=True)
        try:
            with (args.output / 'samples.jsonl').open('x', encoding='utf-8') as output:
                while time.monotonic() < deadline and not (args.stop_file and args.stop_file.exists()):
                    started = time.monotonic()
                    activity = rows("""SELECT pid, application_name, state, wait_event_type, wait_event,
                        EXTRACT(EPOCH FROM clock_timestamp()-query_start) AS query_age_seconds,
                        pg_blocking_pids(pid) AS blocking_pids
                        FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()""")
                    samples = []
                    live = set()
                    for proc in psutil.process_iter(['pid', 'name', 'create_time']):
                        if not any(part in (proc.info['name'] or '').lower() for part in ('python', 'postgres')):
                            continue
                        key = (proc.pid, proc.info['create_time'])
                        live.add(key)
                        fresh = key not in processes
                        process = processes.setdefault(key, proc)
                        try:
                            cpu = process.cpu_percent()
                            samples.append(dict(pid=process.pid, name=process.name(), collector=process.pid==psutil.Process().pid,
                                                cpu_percent=None if fresh else cpu, rss_bytes=process.memory_info().rss,
                                                threads=process.num_threads()))
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            continue
                    processes = {key: value for key, value in processes.items() if key in live}
                    disks = {name: counter._asdict() for name, counter in psutil.disk_io_counters(perdisk=True).items()}
                    sample = dict(utc=datetime.now(timezone.utc).isoformat(), monotonic=time.monotonic(),
                                  system_cpu_percent=psutil.cpu_percent(), memory=psutil.virtual_memory()._asdict(),
                                  disks_cumulative=disks, processes=samples, database_activity=activity)
                    output.write(json.dumps(sample, default=str) + '\n')
                    output.flush()
                    if wait_for_stop(args.stop_file, min(max(0, deadline - time.monotonic()), max(0, args.interval - (time.monotonic() - started)))):
                        break
        except KeyboardInterrupt:
            pass
        finally:
            snapshot('after')
        print('Saved metrics to', args.output)


if __name__ == '__main__':
    main()
