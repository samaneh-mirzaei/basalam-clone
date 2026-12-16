import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from load_tests import run


@pytest.mark.parametrize("continuing,codes,expected", [
    (False, [1, 0], 0),
    (False, [1, 1], 1),
    (False, [2], 2),
    (True, [1, 0], 0),
    (True, [1, 2], 2),
    (True, [0, 0], 0),
    (True, [2], 2),
])
def test_warmup_policy_preserves_phase_status(monkeypatch, tmp_path, continuing, codes, expected):
    monkeypatch.setenv("LOAD_TEST_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(run, "validate", lambda: "http://127.0.0.1:8001")
    monkeypatch.setattr(run, "enabled", lambda name: False)
    monkeypatch.setattr(run, "prepare", lambda *args: {"products": [], "category_ids": [], "shop_ids": [], "warnings": []})
    monkeypatch.setattr(run.importlib.metadata, "version", lambda name: "test")
    for name in ("LOCUST_USERS", "LOCUST_SPAWN_RATE", "LOCUST_RUN_TIME"):
        monkeypatch.delenv(name, raising=False)
    calls = []
    pending = iter(codes)

    def launch(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=next(pending))

    monkeypatch.setattr(run.subprocess, "run", launch)
    args = ["--scenario", "anonymous", "--warm-up", "2s", "--run-time", "8s"]
    if continuing:
        args.append("--continue-on-warmup-failure")
    assert run.main(args) == expected
    assert len(calls) == len(codes)
    data = json.loads(next(p for p in tmp_path.glob("*.json") if not p.name.endswith("_fixtures.json")).read_text())
    assert data["warmup_exit_code"] == codes[0]
    assert data["measured_exit_code"] == (codes[1] if len(codes) == 2 else None)
    assert data["continue_on_warmup_failure"] is True
    assert calls[0][calls[0].index("--csv") + 1].endswith("_warmup")
    if len(calls) == 2:
        assert not calls[1][calls[1].index("--csv") + 1].endswith("_warmup")


@pytest.mark.parametrize("scenario", ["product-detail", "product-search", "product-variants", "category-detail", "shop-detail"])
def test_missing_required_fixtures_stop_before_locust(monkeypatch, tmp_path, scenario):
    monkeypatch.setenv("LOAD_TEST_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(run, "validate", lambda: "http://127.0.0.1:8001")
    monkeypatch.setattr(run, "enabled", lambda name: False)
    monkeypatch.setattr(run, "prepare", lambda *a: dict(products=[], category_ids=[], shop_ids=[]))
    monkeypatch.setattr(run.subprocess, "run", lambda *a, **k: pytest.fail("must not start an untestable scenario"))
    with pytest.raises(SystemExit) as failure:
        run.main(["--scenario", scenario])
    assert failure.value.code == 2


def test_fixture_and_query_case_are_identical_across_warmup_and_measurement(monkeypatch, tmp_path):
    fixture = dict(version=2, products=[dict(id="1", title="Fixture", price=1, stock_quantity=1)],
                   category_ids=[], shop_ids=[1], price_min=1, price_max=1,
                   search_terms={"common": "Fixture", "selective": "Fixture", "no-match": "zz_missing"}, warnings=[])
    source = tmp_path / "public.json"
    source.write_text(json.dumps(fixture), encoding="utf-8-sig")
    monkeypatch.setenv("LOAD_TEST_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(run, "validate", lambda: "http://127.0.0.1:8001")
    monkeypatch.setattr(run, "enabled", lambda name: False)
    monkeypatch.setattr(run.importlib.metadata, "version", lambda name: "test")
    calls = []
    def launch(command, **kwargs):
        calls.append(kwargs["env"])
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(run.subprocess, "run", launch)
    assert run.main(["--scenario", "product-variants", "--variant", "cursor-price-asc", "--fixtures", str(source), "--warm-up", "2s", "--run-time", "8s"]) == 0
    assert len(calls) == 2
    assert calls[0]["LOAD_TEST_FIXTURES_FILE"] == calls[1]["LOAD_TEST_FIXTURES_FILE"]
    assert calls[0]["LOAD_TEST_VARIANT"] == calls[1]["LOAD_TEST_VARIANT"] == "cursor-price-asc"
    assert json.loads(Path(calls[0]["LOAD_TEST_FIXTURES_FILE"]).read_text()) == fixture
