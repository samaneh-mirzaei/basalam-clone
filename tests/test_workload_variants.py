import json
from datetime import datetime

import pytest

from load_tests import prepare, outcomes
from load_tests.workloads import VARIANTS, case_params, product_page_valid, validate_products


def product(identifier, price=1, stock=2):
    return dict(id=str(identifier), title="Bulk fixture product " + str(identifier), price=price,
                stock_quantity=stock, created_at="2026-01-01T00:00:00Z", shop_id="1")


def fixture():
    return dict(version=2, products=[product(1), product(2)], category_ids=[1], shop_ids=[1],
                price_min=1, price_max=4, search_terms={"common": "Bulk", "selective": "product 2", "no-match": "zz_missing"}, warnings=[])


@pytest.mark.parametrize("case", VARIANTS)
def test_every_variant_has_bounded_known_query_fields(case):
    params = case_params(case, fixture())
    assert set(params) <= {"sort", "direction", "in_stock", "min_price", "max_price", "q", "category_id", "shop_id"}
    if "price-asc" in case:
        assert params["sort"] == "price" and params["direction"] == "asc"
    if "price-desc" in case:
        assert params["sort"] == "price" and params["direction"] == "desc"


def test_validator_detects_order_ties_filters_and_cursor_overlap():
    rows = [product(1), product(2)]
    params = dict(sort="price", direction="asc", limit=20)
    assert validate_products(rows, params)
    assert not validate_products(rows[::-1], params)
    assert not validate_products(rows, params, seen={1})
    assert not validate_products(rows, params, previous=(1, 1))
    assert not validate_products(rows, {**params, "min_price": 2})
    assert not validate_products(rows, {**params, "max_price": 0})
    assert not validate_products(rows, {**params, "in_stock": False})
    assert not validate_products(rows, {**params, "shop_id": 2})
    assert validate_products(rows[::-1], {"limit": 20}, previous=(datetime.fromisoformat("2026-01-02T00:00:00+00:00"), 9))


def test_page_requires_consistent_cursor_metadata():
    payload = dict(data=[product(1)], page=dict(limit=20, has_more=False, next_cursor=None))
    assert product_page_valid(payload, {})
    payload["page"].update(has_more=True, next_cursor="")
    assert not product_page_valid(payload, {})
    payload["page"]["next_cursor"] = "opaque"
    assert product_page_valid(payload, {})


def test_fixture_reuse_is_bom_tolerant_and_does_not_discover(monkeypatch, tmp_path):
    path = tmp_path / "fixtures.json"
    path.write_text(json.dumps(fixture()), encoding="utf-8-sig")
    monkeypatch.setattr(prepare, "get", lambda *a, **k: pytest.fail("reused fixtures must not rediscover"))
    assert prepare.prepare("http://localhost", "anonymous", path) == fixture()


def test_discovery_is_bounded_and_samples_both_catalog_ends(monkeypatch):
    calls = []
    def get(base, path, **params):
        calls.append((path, params))
        if path.endswith("categories"):
            return {"data": []}
        if path.endswith("shops"):
            return {"data": [{"id": "1"}]}
        rows = [product(1), product(2)] if params.get("direction") == "asc" else [product(99), product(98)]
        return dict(data=rows, page=dict(next_cursor=None, has_more=False))
    monkeypatch.setattr(prepare, "get", get)
    data = prepare.prepare("http://localhost", "catalog", pages=3)
    assert {r["id"] for r in data["products"]} == {"1", "2", "98", "99"}
    assert len(calls) == 4
    assert any("No categories" in warning for warning in data["warnings"])
    assert any("one price" in warning for warning in data["warnings"])


def test_invalid_fixture_rejected():
    data = fixture()
    data["products"][0]["price"] = -1
    with pytest.raises(ValueError):
        prepare.validate(data)


def test_journey_export_never_inflates_http_statistics(tmp_path):
    outcomes.COUNTS.clear()
    outcomes.record("checkout", "attempted")
    outcomes.record("checkout", "skipped", "missing-address")
    summary = outcomes.save(tmp_path / "run", ["checkout"])
    assert summary["missing_required"] == ["checkout"]
    assert summary["failed"] == 0
    assert (tmp_path / "run_journeys.csv").exists()
    outcomes.COUNTS.clear()


def test_invalid_timestamp_or_page_shape_is_a_validation_failure():
    row = product(1)
    row["created_at"] = 42
    assert not validate_products([row], {})
    assert not product_page_valid({"data": [], "page": []}, {})



def test_fixture_search_terms_match_api_minimum(monkeypatch):
    def get(base, path, **params):
        if "q" in params:
            assert prepare.SEARCH_TOKEN.search(params["q"])
            return {"data": [], "page": {"has_more": False}}
        if path.endswith(("shops", "categories")):
            return {"data": []}
        return {"data": [{**product(1), "title": "a_% zz"}], "page": {"next_cursor": None}}

    monkeypatch.setattr(prepare, "get", get)
    data = prepare.prepare("http://localhost", "anonymous")
    data["search_terms"]["selective"] = "ab"
    with pytest.raises(ValueError, match="three consecutive"):
        prepare.validate(data)
