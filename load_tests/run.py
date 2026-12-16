"""Validated, timestamped, single-process Locust launcher."""

import argparse
import os
import json
import hashlib
import importlib.metadata
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from load_tests.config import accounts, enabled, validate
from load_tests.prepare import prepare
from load_tests.workloads import VARIANTS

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
    "login": ["LoginVisitor"],
    "product-variants": ["ProductVariantReader"],
    "product-search": ["ProductSearchReader"],
    "category-detail": ["CategoryDetailReader"],
    "shop-detail": ["ShopDetailReader"],
    "order-detail": ["OrderDetailReader"],
    "catalog-cache": ["ConditionalCatalogReader"],
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="baseline")
    parser.add_argument("--scenario", choices=SCENARIOS, default="anonymous")
    parser.add_argument("--users", type=int)
    parser.add_argument("--spawn-rate", type=float)
    parser.add_argument("--run-time")
    parser.add_argument("--warm-up", default="0s")
    parser.add_argument("--continue-on-warmup-failure", action="store_true", default=True, help="Compatibility flag: warm-up request failures are non-blocking by default; both phase statuses are recorded")
    parser.add_argument("--variant", choices=("all", *VARIANTS), default="all")
    parser.add_argument("--fixtures", help="Reuse a saved version 2 public fixture manifest")
    parser.add_argument("--discovery-pages", type=int, default=3)
    parser.add_argument("--deep-pages", type=int, default=5)
    parser.add_argument("--host")
    parser.add_argument("--random-seed", type=int, default=42)
    args = parser.parse_args(argv)
    if not 1 <= args.discovery_pages <= 10 or not 2 <= args.deep_pages <= 10:
        parser.error("discovery-pages must be 1..10 and deep-pages 2..10")
    if args.variant != "all" and args.scenario != "product-variants":
        parser.error("--variant requires --scenario product-variants")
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
    if args.scenario in {"registered", "shopping", "campaign", "account", "mix", "login", "order-detail"} and not accounts():
        parser.error("Authenticated scenarios require TEST_USER_MOBILE/PASSWORD or LOAD_TEST_ACCOUNTS_FILE")
    if enabled("LOAD_TEST_ENABLE_CART_WRITES") and args.scenario not in {"shopping", "campaign", "mix"}:
        parser.error("Cart writes require shopping, campaign or mix")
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
    try:
        fixture_data = prepare(base_url, args.scenario, args.fixtures or os.getenv("LOAD_TEST_FIXTURES_FILE"), args.discovery_pages)
    except (ValueError, OSError, KeyError) as exc:
        parser.error(f"Fixture preflight failed: {exc}")
    if args.scenario in {"product-detail", "product-search", "product-variants"} and not fixture_data["products"]:
        parser.error("This scenario requires a populated product fixture")
    if args.scenario == "category-detail" and not fixture_data["category_ids"]:
        parser.error("Category-detail requires active categories; the bulk seeder leaves categories empty")
    if args.scenario == "shop-detail" and not fixture_data["shop_ids"]:
        parser.error("Shop-detail requires active shops")
    if args.scenario == "product-variants" and args.variant in {"category", "shop"} and not fixture_data[args.variant + "_ids"]:
        parser.error(f"Variant {args.variant} requires matching fixtures")
    fixture_path = Path(str(prefix) + "_fixtures.json")
    fixture_path.write_text(json.dumps(fixture_data, indent=2), encoding="utf-8")
    for warning in fixture_data.get("warnings", []):
        print("Fixture warning:", warning, flush=True)
    code_files = sorted(Path(__file__).parent.glob("*.py")) + sorted(Path(__file__).parent.joinpath("scenarios").glob("*.py"))
    workload_hash = hashlib.sha256(b"".join(p.name.encode() + p.read_bytes() for p in code_files)).hexdigest()
    metadata = dict(workload_version=2, workload_sha256=workload_hash, variant=args.variant,
                    deep_pages=args.deep_pages, fixtures=str(fixture_path),
                    fixture_sha256=hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
                    host=base_url, profile=args.profile, scenario=args.scenario, users=users,
                    spawn_rate=spawn_rate, duration=run_time, warm_up=args.warm_up,
                    random_seed=args.random_seed, locust_version=importlib.metadata.version("locust"),
                    continue_on_warmup_failure=args.continue_on_warmup_failure, warmup_exit_code=None, measured_exit_code=None)
    prefix.with_suffix(".json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    env = os.environ.copy()
    env["LOAD_TEST_FIXTURES_FILE"] = str(fixture_path)
    env["LOAD_TEST_VARIANT"] = args.variant
    env["LOAD_TEST_DEEP_PAGES"] = str(args.deep_pages)
    env["LOAD_TEST_RANDOM_SEED"] = str(args.random_seed)
    env.update({"LOAD_TEST_REPORT_PREFIX": str(prefix), "LOAD_TEST_PROFILE": args.profile, "LOCUST_USERS": str(users), "LOCUST_SPAWN_RATE": str(spawn_rate)})
    command = [sys.executable, "-m", "locust", "-f", str(Path(__file__).with_name("locustfile.py")), "--headless", "--host", base_url,
               "--csv", str(prefix), "--csv-full-history", "--html", str(prefix) + ".html", "--exit-code-on-error", "1"]
    if args.profile != "spike":
        command += ["--users", str(users), "--spawn-rate", str(spawn_rate), "--run-time", run_time]
    env["LOAD_TEST_SCENARIO"] = args.scenario
    command += SCENARIOS[args.scenario]
    print(f"Target: {base_url}; profile: {args.profile}; scenario: {args.scenario}; report prefix: {prefix}", flush=True)
    warmup_exit = 0
    if args.warm_up != "0s":
        if args.profile == "spike" or enabled("LOAD_TEST_ENABLE_CART_WRITES") or args.scenario == "register":
            parser.error("Warm-up is supported for fixed-profile read scenarios")
        warm = command.copy()
        warm[warm.index("--run-time") + 1] = args.warm_up
        warm[warm.index("--csv") + 1] = str(prefix) + "_warmup"
        warm[warm.index("--html") + 1] = str(prefix) + "_warmup.html"
        metadata["warmup_started_utc"] = datetime.now(timezone.utc).isoformat()
        prefix.with_suffix(".json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        result = subprocess.run(warm, env={**env, "LOAD_TEST_REPORT_PREFIX": str(prefix) + "_warmup"}, check=False)
        metadata["warmup_completed_utc"] = datetime.now(timezone.utc).isoformat()
        warmup_exit = result.returncode
        metadata["warmup_exit_code"] = warmup_exit
        prefix.with_suffix(".json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        if warmup_exit:
            if not args.continue_on_warmup_failure or warmup_exit != 1:
                return warmup_exit
            print("Warm-up exited with failures; continuing the measured phase. Failures remain recorded.", flush=True)
    metadata["measured_started_utc"] = datetime.now(timezone.utc).isoformat()
    prefix.with_suffix(".json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    measured_exit = subprocess.run(command, env=env, check=False).returncode
    metadata["measured_completed_utc"] = datetime.now(timezone.utc).isoformat()
    metadata["measured_exit_code"] = measured_exit
    prefix.with_suffix(".json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print(f"Phase exit codes: warm-up={metadata['warmup_exit_code']}, measured={measured_exit}", flush=True)
    return measured_exit


if __name__ == "__main__":
    raise SystemExit(main())
