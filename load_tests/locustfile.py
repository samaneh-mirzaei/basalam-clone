"""Locust entry point. Run through ``python -m load_tests.run`` for reports."""

import csv
import os
import random
from collections import Counter
from pathlib import Path

from locust import LoadTestShape, events
from requests.exceptions import Timeout as RequestTimeout

from load_tests.config import accounts, enabled, validate
from load_tests.scenarios.anonymous_user import AnonymousVisitor

validate()
random.seed(int(os.getenv("LOAD_TEST_RANDOM_SEED", "42")))
from load_tests.scenarios.reads import (CatalogVisitor, ProductReader, CategoryReader, ShopReader,
    ProductDetailReader, AccountReader, ProductVariantReader, ProductSearchReader,
    CategoryDetailReader, ShopDetailReader, OrderDetailReader, ConditionalCatalogReader)
from load_tests.scenarios.register import RegisterLoginVisitor
from load_tests.scenarios.authenticated_user import RegisteredVisitor, LoginVisitor
from load_tests.scenarios.shopping_user import ShoppingVisitor
from load_tests.scenarios.campaign_user import CampaignVisitor
from load_tests import outcomes

_statuses: Counter[tuple[str, str]] = Counter()
_cache_times: dict[tuple[str, str], Counter] = {}


def percentile(times, percent):
    target = (sum(times.values()) * percent + 99) // 100
    for ms, count in sorted(times.items()):
        target -= count
        if target <= 0:
            return ms
    return ""


def save_cache_stats(path):
    with path.with_name(path.name + "_cache.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["endpoint", "hits", "misses", "bypasses", "hit_rate_pct"] + [
            f"{status}_p{pct}_ms" for status in ("hit", "miss", "bypass") for pct in (50, 95, 99)
        ])
        for name in sorted({name for name, _ in _cache_times}):
            times = [_cache_times.get((name, status), Counter()) for status in ("HIT", "MISS", "BYPASS")]
            hits, misses, bypasses = (sum(values.values()) for values in times)
            rate = round(100 * hits / (hits + misses), 2) if hits + misses else ""
            writer.writerow([name, hits, misses, bypasses, rate] +
                            [percentile(values, pct) for values in times for pct in (50, 95, 99)])


@events.request.add_listener
def record_status(request_type, name, response_time, response_length, response=None, exception=None, **kwargs):
    if response is not None and response.status_code:
        code = str(response.status_code)
        if request_type == "GET" and response.status_code in (200, 304):
            status = getattr(response, "headers", {}).get("X-Catalog-Cache")
            if status not in ("HIT", "MISS"):
                status = "BYPASS"
            times = _cache_times.setdefault((name, status), Counter())
            times[round(response_time)] += 1
    elif isinstance(exception, (TimeoutError, RequestTimeout)):
        code = "timeout"
    else:
        code = "network_error"
    _statuses[(name, code)] += 1


@events.test_start.add_listener
def check_run(environment, **kwargs):
    _cache_times.clear()
    _statuses.clear()
    if (enabled("LOAD_TEST_ENABLE_CART_WRITES") or enabled("LOAD_TEST_ENABLE_CHECKOUT")) and type(environment.runner).__name__ in {"MasterRunner", "WorkerRunner"}:
        raise RuntimeError("Write workloads require a single Locust process to keep accounts exclusive and checkout capped.")


@events.test_stop.add_listener
def save_distributions(environment, **kwargs):
    prefix = os.getenv("LOAD_TEST_REPORT_PREFIX")
    if not prefix:
        return
    path = Path(prefix)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_cache_stats(path)
    required = []
    if enabled("LOAD_TEST_ENABLE_CART_WRITES"):
        required.append("cart-write")
    if enabled("LOAD_TEST_ENABLE_CHECKOUT"):
        required.append("checkout")
    if os.getenv("LOAD_TEST_SCENARIO") == "order-detail":
        required.append("order-detail")
    summary = outcomes.save(prefix, required)
    if summary["failed"] or summary["missing_required"]:
        environment.process_exit_code = 1

    with path.with_name(path.name + "_response_times.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["method", "endpoint", "response_time_ms_bucket", "count"])
        for (name, method), entry in sorted(environment.stats.entries.items()):
            for bucket, count in sorted(entry.response_times.items()):
                writer.writerow([method, name, bucket, count])
    with path.with_name(path.name + "_status_codes.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["endpoint", "http_status_or_error", "count"])
        for (name, code), count in sorted(_statuses.items()):
            writer.writerow([name, code, count])


if os.getenv("LOAD_TEST_PROFILE") == "spike":
    class CampaignSpike(LoadTestShape):
        """Warm up, step abruptly to peak, then recover."""

        def tick(self):
            elapsed = self.get_run_time()
            peak = int(os.getenv("LOCUST_USERS", "200"))
            spawn = float(os.getenv("LOCUST_SPAWN_RATE", "100"))
            if elapsed < 30:
                return min(10, peak), 1
            if elapsed < 120:
                return peak, spawn
            if elapsed < 150:
                return min(10, peak), spawn
            return None


@events.quitting.add_listener
def retain_journey_failure_status(environment, **kwargs):
    if any(n for (_, result, _), n in outcomes.COUNTS.items() if result == "failed"):
        environment.process_exit_code = 1
