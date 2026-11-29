"""Validated, timestamped, single-process Locust launcher."""

import argparse
import os
import json
import importlib.metadata
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from load_tests.config import accounts, enabled, validate

PROFILES = {
    "baseline": (10, 1, "2m"),
    "normal": (50, 2, "5m"),
    "high": (100, 5, "5m"),
    "stress": (200, 10, "5m"),
    "spike": (200, 100, "150s"),
}
SCENARIOS = {
    "register": ["RegisterLoginVisitor"],
    "anonymous": ["AnonymousVisitor"],
    "registered": ["RegisteredVisitor"],
    "shopping": ["ShoppingVisitor"],
    "campaign": ["CampaignVisitor"],
    "mix": ["AnonymousVisitor", "RegisteredVisitor", "ShoppingVisitor", "CampaignVisitor"],
    "catalog": ["CatalogVisitor"],
    "products": ["ProductReader"],
    "product-detail": ["ProductDetailReader"],
    "categories": ["CategoryReader"],
    "shops": ["ShopReader"],
    "account": ["AccountReader"],
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="baseline")
    parser.add_argument("--scenario", choices=SCENARIOS, default="anonymous")
    parser.add_argument("--users", type=int)
    parser.add_argument("--spawn-rate", type=float)
    parser.add_argument("--run-time")
    parser.add_argument("--warm-up", default="0s")
    parser.add_argument("--host")
    parser.add_argument("--random-seed", type=int, default=42)
    args = parser.parse_args(argv)
    if args.scenario == "register" and not enabled("LOAD_TEST_DISPOSABLE_DB"):
        parser.error("Registration requires LOAD_TEST_DISPOSABLE_DB=yes")
    if args.host:
        os.environ["BASE_URL"] = args.host
    base_url = validate()
    users, spawn_rate, run_time = PROFILES[args.profile]
    users = args.users if args.users is not None else int(os.getenv("LOCUST_USERS", users))
    spawn_rate = args.spawn_rate if args.spawn_rate is not None else float(os.getenv("LOCUST_SPAWN_RATE", spawn_rate))
    run_time = args.run_time or os.getenv("LOCUST_RUN_TIME", run_time)
    if users < 1 or spawn_rate <= 0:
        parser.error("users and spawn rate must be positive")
    if args.scenario in {"registered", "shopping", "campaign", "account", "mix"} and not accounts():
        parser.error("Authenticated scenarios require TEST_USER_MOBILE/PASSWORD or LOAD_TEST_ACCOUNTS_FILE")
    if enabled("LOAD_TEST_ENABLE_CART_WRITES") and users > len(accounts()):
        parser.error("Write workloads require at least one unique dedicated account per virtual user")
    if enabled("LOAD_TEST_ENABLE_CHECKOUT") and ((users > 10 and not enabled("LOAD_TEST_UNCAPPED_CHECKOUT")) or args.scenario not in {"campaign", "mix"}):
        parser.error("Checkout requires campaign/mix and at most 10 users")
    if args.profile == "spike" and (args.run_time or os.getenv("LOCUST_RUN_TIME")):
        parser.error("Spike duration is fixed at 150 seconds; use another profile for custom run time")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    reports = Path(os.getenv("LOAD_TEST_REPORT_DIR", Path(__file__).parent / "reports"))
    reports.mkdir(parents=True, exist_ok=True)
    prefix = reports / f"{timestamp}_{args.profile}_{args.scenario}"
    metadata = dict(host=base_url, profile=args.profile, scenario=args.scenario, users=users,
                    spawn_rate=spawn_rate, duration=run_time, warm_up=args.warm_up,
                    random_seed=args.random_seed, locust_version=importlib.metadata.version("locust"))
    prefix.with_suffix(".json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    env = os.environ.copy()
    env["LOAD_TEST_RANDOM_SEED"] = str(args.random_seed)
    env.update({"LOAD_TEST_REPORT_PREFIX": str(prefix), "LOAD_TEST_PROFILE": args.profile, "LOCUST_USERS": str(users), "LOCUST_SPAWN_RATE": str(spawn_rate)})
    command = [sys.executable, "-m", "locust", "-f", str(Path(__file__).with_name("locustfile.py")), "--headless", "--host", base_url,
               "--csv", str(prefix), "--csv-full-history", "--html", str(prefix) + ".html", "--exit-code-on-error", "1"]
    if args.profile != "spike":
        command += ["--users", str(users), "--spawn-rate", str(spawn_rate), "--run-time", run_time]
    env["LOAD_TEST_SCENARIO"] = args.scenario
    command += SCENARIOS[args.scenario]
    print(f"Target: {base_url}; profile: {args.profile}; scenario: {args.scenario}; report prefix: {prefix}", flush=True)
    if args.warm_up != "0s":
        if args.profile == "spike" or enabled("LOAD_TEST_ENABLE_CART_WRITES") or args.scenario == "register":
            parser.error("Warm-up is supported for fixed-profile read scenarios")
        warm = command.copy()
        warm[warm.index("--run-time") + 1] = args.warm_up
        warm[warm.index("--csv") + 1] = str(prefix) + "_warmup"
        warm[warm.index("--html") + 1] = str(prefix) + "_warmup.html"
        result = subprocess.run(warm, env={**env, "LOAD_TEST_REPORT_PREFIX": str(prefix) + "_warmup"}, check=False)
        if result.returncode:
            return result.returncode
    return subprocess.run(command, env=env, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
