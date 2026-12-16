"""Launch a marketplace simulation on a fresh PostgreSQL clone, never on the source."""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
from uuid import uuid4

import psutil
from redis import Redis
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password
from app.services.users.provision import provision_user_with_hash
from app.main import app
from load_tests.marketplace_report import summarize
from load_tests.prepare import prepare

ROOT = Path(__file__).resolve().parents[1]
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop(process):
    if process is None or process.poll() is not None:
        return
    root = psutil.Process(process.pid)
    children = root.children(recursive=True)
    root.terminate()
    for child in children:
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(children + [root], timeout=5)
    for child in alive:
        child.kill()
    process.wait(timeout=10)


def source_url():
    url = make_url(settings().database_url.get_secret_value())
    if url.host != "127.0.0.1" or url.database != "basalam_loadtest" or url.query:
        raise ValueError("Expected local basalam_loadtest without connection overrides")
    return url


def seed_accounts(engine, database, directory):
    password = secrets.token_urlsafe(24)
    digest = hash_password(password)
    records = [{"mobile": f"095{i:08d}", "password": password} for i in range(1200)]
    staff = {"mobile": "09400000000", "password": secrets.token_urlsafe(24)}
    with Session(engine) as session:
        if session.scalar(text("select current_database()")) != database:
            raise RuntimeError("Unexpected clone identity")
        count = session.scalar(text("select count(*) from products"))
        if not 1_000_000 <= count < 1_001_000:
            raise RuntimeError("Expected the 1M dataset")
        provision_user_with_hash(session, staff["mobile"], "Test staff", hash_password(staff["password"]), "admin")
        for record in records:
            provision_user_with_hash(session, record["mobile"], "Test shopper", digest, "customer")
        session.execute(text("""
            INSERT INTO user_addresses(user_id, recipient_name, recipient_phone, province, city, address_line, postal_code)
            SELECT id, 'Buyer', mobile, 'Tehran', 'Tehran', 'Test street', '0123456789'
            FROM users WHERE mobile BETWEEN '09500000000' AND '09500001199'
        """))
        session.commit()
    path = directory / "buyers.json"
    path.write_text(json.dumps(records))
    return count, path, staff


def run(args, directory, clone, database):
    count, buyers, staff = seed_accounts(clone, database, directory)
    prefix = "smoke" if args.smoke else "marketplace"
    folder = ROOT / "load_tests" / "reports" / time.strftime(prefix + "-1m-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    print("Reports", folder, flush=True)
    redis_port = port()
    secret = secrets.token_hex(24)
    redis_url = f"redis://:{secret}@127.0.0.1:{redis_port}/0"
    cache = Redis.from_url(redis_url, socket_timeout=1, socket_connect_timeout=1)
    redis = api = locust = None
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LOCUST_", "BASALAM_", "LOAD_TEST_", "MARKET_"))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        redis = subprocess.Popen([str(args.redis_server.resolve()), "--port", str(redis_port),
            "--bind", "127.0.0.1", "--save", "", "--appendonly", "no", "--requirepass", secret,
            "--maxmemory", "128mb", "--maxmemory-policy", "allkeys-lru"], cwd=directory,
            stdout=subprocess.DEVNULL, creationflags=FLAGS)
        time.sleep(1)
        if redis.poll() is not None or not cache.ping():
            raise RuntimeError("Private Redis failed to start")
        api_port = port()
        host = f"http://127.0.0.1:{api_port}"
        server = dict(env, BASALAM_DATABASE_URL=clone.url.render_as_string(hide_password=False),
                      BASALAM_JWT_SECRET=secrets.token_urlsafe(42), BASALAM_REDIS_URL=redis_url,
                      BASALAM_REDIS_CACHE_NAMESPACE=database, BASALAM_PRODUCT_PAGE_CACHE_TTL_SECONDS="10",
                      BASALAM_CATEGORY_CACHE_TTL_SECONDS="60", BASALAM_SHOP_CACHE_TTL_SECONDS="30",
                      BASALAM_SERVER_MAX_WORKERS="4", BASALAM_SERVER_DB_CONNECTION_BUDGET="60",
                      BASALAM_DATABASE_POOL_SIZE="15", BASALAM_DATABASE_MAX_OVERFLOW="0")
        log = folder / "api.log"
        with log.open("w") as out:
            api = subprocess.Popen([sys.executable, "-B", "-m", "app.serve", "--port", str(api_port)],
                                   env=server, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, creationflags=FLAGS)
        for _ in range(120):
            if api.poll() is not None:
                raise RuntimeError("Test API exited")
            if log.read_text(errors="replace").count("Application startup complete") >= 4:
                break
            time.sleep(.5)
        else:
            raise RuntimeError("Four API workers did not start")
        if json.load(urlopen(host + "/ready", timeout=5))["status"] != "ready":
            raise RuntimeError("Test API not ready")
        probes = [urlopen(host + "/api/v1/products", timeout=8).headers.get("X-Catalog-Cache") for _ in range(2)]
        if probes != ["MISS", "HIT"]:
            raise RuntimeError(f"Redis preflight failed: {probes}")
        data = prepare(host, "mix", pages=5)
        # Keep the limited-stock demo products out of the three checkout hot spots.
        data["products"].sort(key=lambda row: -row["stock_quantity"])
        fixtures = folder / "fixtures.json"
        fixtures.write_text(json.dumps(data))
        info = dict(products=count, smoke=args.smoke, stages=[32] if args.smoke else [150, 400, 800, 1000, 1200, 150],
                    seconds_per_stage=50 if args.smoke else 300, spawn_rate=8 if args.smoke else 10,
                    redis=cache.info()["redis_version"], probes=probes, workers=4, pool=[15, 0],
                    operations=[method.upper()+" "+route for route, methods in app.openapi()["paths"].items()
                                for method in methods])
        (folder / "settings.json").write_text(json.dumps(info, indent=2))
        prefix = str(folder / "locust")
        client = dict(env, BASE_URL=host, MARKET_ORIGIN=host, MARKET_DB=database, MARKET_STAFF=json.dumps(staff),
                      LOAD_TEST_REPORT_PREFIX=prefix, LOAD_TEST_SCENARIO="marketplace",
                      LOAD_TEST_ACCOUNTS_FILE=str(buyers), LOAD_TEST_FIXTURES_FILE=str(fixtures),
                      LOAD_TEST_DISPOSABLE_DB="yes", LOAD_TEST_ENABLE_CART_WRITES="yes",
                      LOAD_TEST_ENABLE_CHECKOUT="yes", LOAD_TEST_UNCAPPED_CHECKOUT="yes")
        with (folder / "locust.log").open("w") as out:
            locust = subprocess.Popen([sys.executable, "-B", "-m", "locust", "-f", "load_tests/marketplace_locust.py",
                                       "--headless", "--host", host, "--csv", prefix, "--csv-full-history",
                                       "--html", prefix+".html", "--only-summary"], cwd=ROOT, env=client,
                                      stdout=out, stderr=subprocess.STDOUT, creationflags=FLAGS)
        started = time.monotonic()
        last = -1
        with (folder / "resources.csv").open("w", encoding="utf-8") as samples:
            print("seconds,cpu_percent,memory_percent,redis_bytes,evictions,db_connections", file=samples)
            while locust.poll() is None:
                elapsed = int(time.monotonic()-started)
                if elapsed > (110 if args.smoke else 1890) or api.poll() is not None or redis.poll() is not None:
                    raise RuntimeError("Run timeout or local service unavailable")
                metrics = cache.info()
                with clone.connect() as conn:
                    connections = conn.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()"))
                print(elapsed, psutil.cpu_percent(), psutil.virtual_memory().percent, metrics["used_memory"],
                      metrics["evicted_keys"], connections, sep=",", file=samples, flush=True)
                if elapsed // 300 != last:
                    last = elapsed // 300
                    print("Elapsed seconds", elapsed, flush=True)
                time.sleep(3)
        print("Locust exit", locust.returncode, flush=True)
        if not (folder / "phase-events.csv").exists() or not (folder / "locust.html").exists():
            raise RuntimeError("Incomplete report. Inspect locust.log")
        with clone.connect() as conn:
            paid = conn.scalar(text("""SELECT count(*) FROM orders o JOIN users u ON u.id=o.customer_id
                                       WHERE u.mobile BETWEEN '09500000000' AND '09500001199' AND o.status='paid'"""))
        (folder / "orders.json").write_text(json.dumps({"paid":paid}))
        print("Confirmed paid orders", paid, flush=True)
        missing = summarize(folder)
        if missing:
            print("Operations without a successful response", missing, flush=True)
        return locust.returncode or int(bool(missing))
    finally:
        for process in (locust, api, redis):
            try:
                stop(process)
            except psutil.NoSuchProcess:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-server", type=Path, required=True)
    parser.add_argument("--confirm-disposable-clone", action="store_true", required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if not args.redis_server.is_file():
        parser.error("Provide the path to a local Redis server executable")
    url = source_url()
    database = "basalam_market_" + uuid4().hex[:12]
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    clone = create_engine(url.set(database=database))
    created = False
    try:
        with admin.connect() as conn:
            if conn.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname='basalam_loadtest'")):
                raise RuntimeError("Source database must be idle. No sessions were terminated.")
            conn.exec_driver_sql(f"CREATE DATABASE {database} TEMPLATE basalam_loadtest")
            created = True
        print("Created isolated clone", database, flush=True)
        with tempfile.TemporaryDirectory(prefix="basalam-market-") as tmp:
            return run(args, Path(tmp), clone, database)
    finally:
        clone.dispose()
        if created:
            with admin.connect() as conn:
                conn.exec_driver_sql(f"DROP DATABASE {database}")
            print("Removed isolated clone", database, flush=True)
        admin.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
