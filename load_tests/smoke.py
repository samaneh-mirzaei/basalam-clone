"""No-traffic smoke checks, run in a child process to isolate gevent patching."""

import os
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace

from load_tests.common import ApiUser
from load_tests.locustfile import record_status, save_distributions
from load_tests import outcomes


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self.body = body
        self.error = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def json(self):
        return self.body

    def failure(self, error):
        self.error = error


class Dummy:
    def __init__(self, response):
        self.client = SimpleNamespace(request=lambda *args, **kwargs: response)


def main() -> None:
    bad_status = Response(401, {"error": {}})
    assert ApiUser.api(Dummy(bad_status), "GET", "/api/v1/users/me", "GET /users/me") is None
    assert "401" in bad_status.error
    bad_json = Response(200, {"unexpected": 1})
    assert ApiUser.api(Dummy(bad_json), "GET", "/api/v1/products", "GET /products") is None
    assert "envelope" in bad_json.error
    good = Response(200, {"data": [{"id": "1"}]})
    assert ApiUser.api(Dummy(good), "GET", "/api/v1/products", "GET /products") == [{"id": "1"}]
    with TemporaryDirectory() as directory:
        prefix = Path(directory) / "run"
        os.environ["LOAD_TEST_REPORT_PREFIX"] = str(prefix)
        stats = SimpleNamespace(entries={("GET /products", "GET"): SimpleNamespace(response_times={10: 2, 20: 1})})
        record_status("GET", "GET /products", 10, 12, response=SimpleNamespace(status_code=200))
        for state, ms in [("MISS", 19), ("HIT", 2), ("HIT", 3)]:
            record_status("GET", "GET /products", ms, 12, response=SimpleNamespace(
                status_code=304, headers={"X-Catalog-Cache": state}))
        save_distributions(SimpleNamespace(stats=stats))
        assert "GET /products,2,1,1,66.67,2,3,3,19,19,19,10,10,10" in (
            Path(directory) / "run_cache.csv").read_text(encoding="utf-8")
        assert "GET,GET /products,10,2" in (Path(directory) / "run_response_times.csv").read_text(encoding="utf-8")
        assert "GET /products,200,1" in (Path(directory) / "run_status_codes.csv").read_text(encoding="utf-8")
        # Successful HTTP alone cannot claim a required checkout was tested.
        os.environ["LOAD_TEST_ENABLE_CART_WRITES"] = "yes"
        os.environ["LOAD_TEST_ENABLE_CHECKOUT"] = "yes"
        outcomes.COUNTS.clear()
        outcomes.record("checkout", "skipped", "missing-address")
        environment = SimpleNamespace(stats=stats, process_exit_code=None)
        save_distributions(environment)
        assert environment.process_exit_code == 1
        import json
        summary = json.loads((Path(directory) / "run_journeys.json").read_text())
        assert summary["missing_required"] == ["cart-write", "checkout"]


if __name__ == "__main__":
    main()
