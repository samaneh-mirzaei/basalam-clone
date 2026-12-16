"""Compare one workload across increasing bulk fixture sizes."""
import argparse
import csv
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from load_tests.config import enabled, validate
from load_tests.run import PROFILES, SCENARIOS
from load_tests.workloads import VARIANTS

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("shops", "products", "users", "orders")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--stage", nargs=4, type=int, action="append", metavar=tuple(f.upper() for f in FIELDS))
    parser.add_argument("--profile", choices=PROFILES, default="baseline")
    parser.add_argument("--scenario", choices=SCENARIOS, default="anonymous")
    parser.add_argument("--app-python", default=str(ROOT / ".venv/Scripts/python.exe"))
    parser.add_argument("--preset", nargs="+", choices=["empty", "100k", "1m", "10m"])
    parser.add_argument("--allow-large", action="store_true")
    parser.add_argument("--users", type=int, default=10)
    parser.add_argument("--spawn-rate", type=float, default=1)
    parser.add_argument("--run-time", default="2m")
    parser.add_argument("--warm-up", default="30s")
    parser.add_argument("--variant", choices=("all", *VARIANTS), default="all")
    parser.add_argument("--fixtures", help="Reuse public fixtures; IDs must exist at every stage")
    args = parser.parse_args()
    if args.variant != "all" and args.scenario != "product-variants":
        parser.error("--variant requires --scenario product-variants")
    from load_tests.presets import STAGES
    if bool(args.stage) == bool(args.preset):
        parser.error("Select either --stage or --preset")
    if args.preset:
        args.stage = [STAGES[name] for name in args.preset]
    if any(max(stage) >= 100_000 for stage in args.stage) and not args.allow_large:
        parser.error("Review resource estimates and supply --allow-large for large stages")
    if args.scenario not in {"anonymous", "catalog", "products", "product-detail", "categories", "shops", "product-variants", "product-search", "category-detail", "shop-detail", "catalog-cache"}:
        parser.error("Stage comparisons require a public read scenario to preserve exact table counts")
    if args.profile == "spike":
        parser.error("Use a fixed concurrency profile for database-size comparisons")
    validate()
    if not enabled("LOAD_TEST_DISPOSABLE_DB"):
        parser.error("Set LOAD_TEST_DISPOSABLE_DB=yes")
    if any(enabled(flag) for flag in ("LOAD_TEST_ENABLE_CART_WRITES", "LOAD_TEST_ENABLE_CHECKOUT")):
        parser.error("Disable write flags for a database-size comparison")
    previous = [0] * 4
    for stage in args.stage:
        if any(new < old for new, old in zip(stage, previous)):
            parser.error("Stage sizes must be nonnegative and nondecreasing")
        previous = stage

    directory = ROOT / "load_tests/reports" / datetime.now(timezone.utc).strftime("stages-%Y%m%dT%H%M%S%fZ")
    directory.mkdir(parents=True)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True)
    settings = dict(variant=args.variant, fixtures=args.fixtures, source_has_uncommitted_changes=bool(dirty.stdout.strip()), git_revision=revision.stdout.strip(), profile=args.profile, scenario=args.scenario, users=args.users,
                    spawn_rate=args.spawn_rate, run_time=args.run_time, warm_up=args.warm_up,
                    host=os.getenv("BASE_URL", "http://127.0.0.1:8000"), stages=args.stage)
    (directory / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    with (directory / "summary.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["stage", *FIELDS, "requests", "failures", "rps", "p50_ms", "p95_ms", "p99_ms", "failure_rate", "exit_code"])
        for number, stage in enumerate(args.stage, 1):
            folder = directory / f"stage-{number:02}"
            folder.mkdir()
            seed = [args.app_python, "scripts/seed_bulk.py", "--database", args.database]
            for field, size in zip(FIELDS, stage):
                seed.extend(["--" + field, str(size)])
            seeded = subprocess.run(seed, cwd=ROOT, check=True, capture_output=True, text=True)
            (folder / "counts.json").write_text(seeded.stdout, encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "load_tests.run", "--profile", args.profile,
                                     "--scenario", args.scenario, "--users", str(args.users),
                                     "--spawn-rate", str(args.spawn_rate), "--run-time", args.run_time,
                                     "--warm-up", args.warm_up, "--variant", args.variant,
                                     *(["--fixtures", args.fixtures] if args.fixtures else [])], cwd=ROOT,
                                    env={**os.environ, "LOAD_TEST_REPORT_DIR": str(folder)})
            verified = subprocess.run([args.app_python, "-m", "load_tests.database", "counts",
                                       "--database", args.database], cwd=ROOT, check=True,
                                      capture_output=True, text=True)
            (folder / "counts-after.json").write_text(verified.stdout, encoding="utf-8")
            if json.loads(verified.stdout) != json.loads(seeded.stdout):
                raise RuntimeError("Database counts changed during the read benchmark")
            stats = {}
            for path in folder.glob("*_stats.csv"):
                if "_warmup_" in path.name:
                    continue
                with path.open(encoding="utf-8-sig", newline="") as source:
                    stats = next((r for r in csv.DictReader(source) if r["Name"] == "Aggregated"), {})
            metrics = [stats.get(key, "") for key in ("Request Count", "Failure Count", "Requests/s", "50%", "95%", "99%")]
            failure_rate = int(stats["Failure Count"]) / max(1, int(stats["Request Count"])) if stats else ""
            writer.writerow([number, *stage, *metrics, failure_rate, result.returncode])
            stream.flush()
            print(f"Stage {number}: {metrics[0]} requests, {metrics[1]} failures, p95 {metrics[4]} ms")
            if result.returncode or not stats:
                return result.returncode or 1
    print(directory / "summary.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
