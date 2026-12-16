"""Start Basalam with a CPU-aware, capped Uvicorn worker count."""

import argparse
from functools import partial
import os

import uvicorn
from pydantic import ValidationError

from app.core.argon2_queue import Argon2Queue, configured_queue
from app.core.config import Settings, settings
from app.core.timing import enabled as timing_enabled

APP = "app.main:app"


def available_cpus() -> int:
    process_count = getattr(os, "process_cpu_count", None)
    if process_count is not None:
        count = process_count()
        if count:
            return count
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        try:
            return len(affinity(0)) or 1
        except OSError:
            pass
    return os.cpu_count() or 1


def select_workers(config: Settings, cpus: int, *, single_worker: bool = False) -> int:
    connections_per_worker = config.database_pool_size + config.database_max_overflow
    db_limit = config.server_db_connection_budget // connections_per_worker
    if db_limit < 1:
        raise ValueError(
            "BASALAM_SERVER_DB_CONNECTION_BUDGET must cover one worker's database pool and overflow."
        )
    if single_worker:
        return 1
    return min(max(1, cpus - 1), config.server_max_workers, db_limit)


def worker_app(app_path: str, queue: Argon2Queue):
    """Import the ASGI app in the child process, sharing only the launcher's limits."""
    from uvicorn.importer import import_from_string

    app = import_from_string(app_path)
    app.state.argon2_queue = queue
    return app


def run_server(host: str, port: int, workers: int, reload: bool) -> None:
    if workers > 1:
        from uvicorn.supervisors import Multiprocess

        factory = partial(worker_app, APP, configured_queue())
        config = uvicorn.Config(factory, factory=True, host=host, port=port, workers=workers)
        with config.bind_socket() as listener:
            # Prepare the shared listener before Windows duplicates it into children.
            listener.listen(config.backlog)
            Multiprocess(config, sockets=[listener]).run()
        return
    uvicorn.run(APP, host=host, port=port, workers=workers, reload=reload)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="Use one worker and reload on source changes.")
    parser.add_argument("--dry-run", action="store_true", help="Print worker selection without starting the API.")
    args = parser.parse_args(argv)
    try:
        config = settings()
        cpus = available_cpus()
        timing = timing_enabled()
        workers = select_workers(config, cpus, single_worker=args.reload or timing)
    except ValidationError as error:
        details = "; ".join(
            f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}" for issue in error.errors(include_input=False)
        )
        parser.error(details)
    except ValueError as error:
        parser.error(str(error))

    capacity = workers * (config.database_pool_size + config.database_max_overflow)
    mode = "reload" if args.reload else "request timing" if timing else "auto"
    print(
        f"Basalam startup: mode={mode}, workers={workers}, logical CPUs={cpus}, "
        f"worker cap={config.server_max_workers}, PostgreSQL capacity={capacity}/"
        f"{config.server_db_connection_budget}, shared login/signup slots={config.argon2_workers}, "
        f"waiting={config.argon2_queue_size}",
        flush=True,
    )
    if not args.dry_run:
        run_server(args.host, args.port, workers, args.reload)


if __name__ == "__main__":
    main()
