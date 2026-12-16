"""Opt-in request/DB timing for local benchmarks; no SQL or credentials recorded."""
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
from queue import Queue, Full
from threading import Lock, Thread
from time import perf_counter
from urllib.parse import parse_qs

from sqlalchemy import event
from sqlalchemy.pool import QueuePool
from sqlalchemy.util.queue import Queue as PoolQueue

current = ContextVar("request_timing", default=None)


def enabled():
    return bool(os.getenv("BASALAM_TIMING_FILE"))


class Measurement:
    def __init__(self):
        self.lock = Lock()
        self.values = dict(pool_wait_ms=0.0, db_connect_ms=0.0, sql_execute_ms=0.0,
                           sql_count=0, sql_errors=0, connections_created=0, pool_blocking_gets=0, argon2_queue_ms=0.0, db_hold_ms=0.0)

    def add(self, **values):
        with self.lock:
            for key, value in values.items():
                self.values[key] += value

    def snapshot(self):
        with self.lock:
            return self.values.copy()


class TimingQueue(PoolQueue):
    def get(self, block=True, timeout=None):
        record = current.get()
        started = perf_counter()
        try:
            return super().get(block, timeout)
        finally:
            if record is not None and block:
                record.add(pool_wait_ms=(perf_counter()-started)*1000, pool_blocking_gets=1)


class TimingPool(QueuePool):
    # SQLAlchemy 2.x internal extension point; regression-tested and opt-in only.
    _queue_class = TimingQueue

    def _create_connection(self):
        record = current.get()
        started = perf_counter()
        try:
            connection = super()._create_connection()
            if record is not None:
                record.add(connections_created=1)
            return connection
        finally:
            if record is not None:
                record.add(db_connect_ms=(perf_counter()-started)*1000)


def instrument(engine):
    @event.listens_for(engine, "checkout")
    def checkout(connection, entry, proxy):
        if record := current.get():
            entry.record_info["request_checkout"] = (record, perf_counter())

    @event.listens_for(engine, "checkin")
    def checkin(connection, entry):
        if checkout_timing := entry.record_info.pop("request_checkout", None):
            record, started = checkout_timing
            record.add(db_hold_ms=(perf_counter()-started)*1000)

    @event.listens_for(engine, "before_cursor_execute")
    def before(conn, cursor, statement, parameters, context, executemany):
        context._request_timing = (current.get(), perf_counter())

    def finish(context, failed=False):
        timing = getattr(context, "_request_timing", None)
        if timing is not None:
            context._request_timing = None
            record, started = timing
            if record is not None:
                record.add(sql_execute_ms=(perf_counter()-started)*1000, sql_count=1, sql_errors=int(failed))

    @event.listens_for(engine, "after_cursor_execute")
    def after(conn, cursor, statement, parameters, context, executemany):
        finish(context)

    @event.listens_for(engine, "handle_error")
    def error(context):
        finish(context.execution_context, failed=True)


class Writer:
    def __init__(self, path):
        self.queue = Queue(maxsize=10000)
        self.dropped = 0
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.output = path.open("x", encoding="utf-8", buffering=1)
        Thread(target=self.write, daemon=True, name="request-timing-writer").start()

    def write(self):
        while True:
            row = self.queue.get()
            try:
                self.output.write(json.dumps(row, separators=(",", ":")) + "\n")
            finally:
                self.queue.task_done()

    def emit(self, row):
        row["timing_dropped_before"] = self.dropped
        try:
            self.queue.put_nowait(row)
        except Full:
            self.dropped += 1


@lru_cache
def writer(path):
    return Writer(path)


class RequestTimingMiddleware:
    def __init__(self, app):
        self.app = app
        self.writer = writer(os.environ["BASALAM_TIMING_FILE"])

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        record = Measurement()
        token = current.set(record)
        start = perf_counter()
        entered = datetime.now(timezone.utc).isoformat()
        status, complete = 500, False
        cache = "BYPASS"
        async def measured_send(message):
            nonlocal status, complete, cache
            if message["type"] == "http.response.start":
                status = message["status"]
                for key, value in message.get("headers", ()):
                    if key.lower() == b"x-catalog-cache" and value in (b"HIT", b"MISS"):
                        cache = value.decode("ascii")
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                complete = True
        try:
            await self.app(scope, receive, measured_send)
        finally:
            row = record.snapshot()
            row.update(catalog_cache=cache, started_utc=entered, completed_utc=datetime.now(timezone.utc).isoformat(),
                       server_ms=(perf_counter()-start)*1000, method=scope["method"],
                       route=getattr(scope.get("route"), "path", "unmatched"), status=status,
                       query_kind="search" if parse_qs(scope.get("query_string", b"").decode("latin-1")).get("q", [""])[0] else "default",
                       response_complete=complete, request_id=scope.get("state", {}).get("request_id"),
                       pid=os.getpid())
            self.writer.emit(row)
            current.reset(token)
