"""Telemetry tests use a fake DBAPI connection, never SQLite or a real DB."""
import asyncio
import contextvars
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import sleep

import pytest
from sqlalchemy.exc import TimeoutError

from app.core import timing


class Connection:
    def rollback(self): pass
    def close(self): pass


def test_pool_wait_excludes_creation_and_records_saturation():
    pool = timing.TimingPool(lambda: Connection(), pool_size=1, max_overflow=0, timeout=.5)
    held = pool.connect()
    record = timing.Measurement()
    token = timing.current.set(record)
    started = Event()
    def acquire():
        started.set()
        connection = pool.connect()
        connection.close()
    context = contextvars.copy_context()
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future=executor.submit(context.run,acquire)
            assert started.wait(1)
            sleep(.06)
            held.close()
            future.result(timeout=2)
        assert record.snapshot()["pool_wait_ms"] >= 40
        assert record.snapshot()["connections_created"] == 0
    finally:
        timing.current.reset(token);pool.dispose()


def test_pool_connection_creation_is_separate_from_wait():
    def connect():
        sleep(.05)
        return Connection()
    record = timing.Measurement();token=timing.current.set(record)
    pool = timing.TimingPool(connect,pool_size=1,max_overflow=0)
    try:
        connection=pool.connect();connection.close()
        row=record.snapshot()
        assert row["db_connect_ms"]>=40
        assert row["pool_wait_ms"]<10
        assert row["connections_created"]==1
    finally:
        timing.current.reset(token);pool.dispose()


def test_timed_pool_retains_overflow_and_timeout_contract():
    pool=timing.TimingPool(Connection,pool_size=1,max_overflow=1,timeout=.02)
    a,b=pool.connect(),pool.connect()
    try:
        with pytest.raises(TimeoutError):pool.connect()
    finally:a.close();b.close();pool.dispose()


def test_asgi_record_includes_worker_context_and_full_send(tmp_path,monkeypatch):
    path=tmp_path/'timing.jsonl';monkeypatch.setenv('BASALAM_TIMING_FILE',str(path))
    async def app(scope,receive,send):
        await asyncio.to_thread(lambda:timing.current.get().add(sql_execute_ms=3,sql_count=1))
        scope['state']={'request_id':'req_test'}
        await send({'type':'http.response.start','status':200,'headers':[(b'x-catalog-cache', b'MISS')]})
        await send({'type':'http.response.body','body':b'ok'})
    async def send(message):await asyncio.sleep(.01)
    middleware=timing.RequestTimingMiddleware(app)
    async def run():
        await middleware({'type':'http','method':'GET','query_string':b'q=private-term'},None,send)
        assert timing.current.get() is None
    asyncio.run(run());middleware.writer.queue.join()
    row=json.loads(path.read_text())
    assert row['server_ms']>=20 and row['sql_count']==1 and row['sql_execute_ms']==3
    assert row['response_complete'] and row['request_id']=='req_test'
    assert row['catalog_cache']=='MISS'
    assert row['query_kind']=='search' and 'private-term' not in path.read_text()
@pytest.mark.skipif(not __import__('os').getenv('BASALAM_DATABASE_URL'), reason='requires disposable PostgreSQL')
def test_real_postgres_execute_and_error_spans():
    import os
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError
    db=create_engine(os.environ['BASALAM_DATABASE_URL'],poolclass=timing.TimingPool)
    timing.instrument(db)
    with db.connect() as conn:conn.execute(text('SELECT 1'))
    record=timing.Measurement();token=timing.current.set(record)
    try:
        with db.connect() as conn:
            conn.execute(text('SELECT pg_sleep(0.02)'))
            with pytest.raises(DBAPIError):conn.execute(text('SELECT 1/0'))
        row=record.snapshot()
        assert row['sql_count']==2 and row['sql_errors']==1
        assert row['sql_execute_ms']>=15
        assert row['pool_wait_ms']<10
    finally:
        timing.current.reset(token);db.dispose()
