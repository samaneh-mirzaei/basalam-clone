"""Bound signup and login work across the workers of one app.serve instance."""
from collections.abc import Callable
from functools import cached_property
from multiprocessing import get_context
from time import perf_counter
from typing import TypeVar

from anyio import CapacityLimiter, to_thread
from fastapi import Request

from app.core import timing
from app.core.config import settings
from app.core.errors import APIError

Result = TypeVar("Result")


class Argon2Queue:
    def __init__(self, workers: int, waiting: int, timeout: float):
        # Uvicorn uses spawn, including on POSIX. Only these two counters cross
        # processes. Passwords and hashes stay in the worker handling the request.
        ctx = get_context("spawn")
        self.capacity = workers + waiting
        self.admission = ctx.BoundedSemaphore(self.capacity)
        self.slots = ctx.BoundedSemaphore(workers)
        self.timeout = timeout

    @cached_property
    def threads(self) -> CapacityLimiter:
        # Construct this in each child, after spawn. Waiting for an OS semaphore
        # must not block the event loop or consume the default DB thread budget.
        return CapacityLimiter(self.capacity)

    async def run(self, function: Callable[..., Result], *args) -> Result:
        if not self.admission.acquire(False):
            raise busy()
        try:
            return await to_thread.run_sync(self._execute, perf_counter(), function, args, limiter=self.threads)
        finally:
            self.admission.release()

    def _execute(self, started: float, function: Callable[..., Result], args: tuple) -> Result:
        remaining = self.timeout - (perf_counter() - started)
        acquired = remaining > 0 and self.slots.acquire(timeout=remaining)
        try:
            if record := timing.current.get():
                record.add(argon2_queue_ms=(perf_counter() - started) * 1000)
            if not acquired or perf_counter() - started >= self.timeout:
                raise busy()
            return function(*args)
        finally:
            if acquired:
                self.slots.release()


def busy() -> APIError:
    return APIError(503, "AUTH_BUSY", "Password processing is busy. Retry shortly.", headers={"Retry-After": "1"})


def configured_queue() -> Argon2Queue:
    config = settings()
    return Argon2Queue(config.argon2_workers, config.argon2_queue_size, config.argon2_queue_timeout_seconds)


async def run_argon2(request: Request, function: Callable[..., Result], *args) -> Result:
    state = request.app.state
    if not hasattr(state, "argon2_queue"):
        # Single-worker launch, TestClient, or direct ASGI import.
        state.argon2_queue = configured_queue()
    return await state.argon2_queue.run(function, *args)
