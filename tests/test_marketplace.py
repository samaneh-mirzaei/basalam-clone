"""Offline checks for the marketplace launcher and completed-run report."""
from collections import Counter
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from load_tests.marketplace_report import aggregate, metrics, percentile


def test_operation_coverage_keeps_methods_and_untested_routes_separate():
    get = "GET /api/v1/products/{product_id}"
    patch = "PATCH /api/v1/products/{product_id}"

    def event(method, status, cache, count, failed=0):
        return dict(stage="1", method=method, label=f"{method} /products/:id [seller]",
                    status=str(status), cache=cache, count=str(count), failed=str(failed))

    routes, stages, failures = aggregate([
        event("GET", 200, "HIT", 6),
        event("GET", 304, "MISS", 2),
        event("GET", 200, "BYPASS", 4),
        event("GET", 0, "BYPASS", 1, 1),
        event("PATCH", 412, "BYPASS", 1, 1),
    ], [get, patch, "GET /ready"])
    assert metrics(routes[get])["hit_pct"] == 75
    assert routes[get]["bypass"] == 4
    assert routes[patch]["failures"] == 1
    assert not routes["GET /ready"]
    assert stages[1]["requests"] == 14
    assert stages[1]["failures"] == 2
    assert failures["GET /products/:id [seller]", "0"] == 1
    assert metrics(routes[patch])["hit_pct"] is None


def test_latency_uses_weighted_nearest_rank():
    times = Counter({1000: 1, 5: 95, 10: 4})
    assert [percentile(times, p) for p in (50, 95, 99, 100)] == [5, 5, 10, 1000]
    assert percentile({}, 95) is None


@pytest.mark.parametrize("target", [
    "127.0.0.1/basalam",
    "example.org/basalam_loadtest",
    "127.0.0.1/basalam_loadtest?host=example.org",
])
def test_clone_source_rejects_other_databases_and_overrides(monkeypatch, target):
    pytest.importorskip("psutil")
    from load_tests import marketplace

    config = SimpleNamespace(database_url=SecretStr("postgresql+psycopg://" + target))
    monkeypatch.setattr(marketplace, "settings", lambda: config)
    with pytest.raises(ValueError, match="basalam_loadtest"):
        marketplace.source_url()


def test_clone_confirmation_is_required_before_any_connection(monkeypatch):
    pytest.importorskip("psutil")
    from load_tests import marketplace

    monkeypatch.setattr("sys.argv", ["marketplace", "--redis-server", "redis-server"])
    monkeypatch.setattr(marketplace, "source_url", lambda: pytest.fail("Missing confirmation"))
    with pytest.raises(SystemExit) as exc:
        marketplace.main()
    assert exc.value.code == 2
