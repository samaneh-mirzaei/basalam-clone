"""Exercise the HTTP cache and its invalidation with Redis-compatible Lua execution."""

import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fakeredis import FakeRedis, FakeServer
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.data.session import engine, get_session
from app.main import app
from app.schemas.users.models import User
from app.services import catalog_cache as caching


@pytest.fixture
def redis_cache(monkeypatch):
    namespace = "pytest-" + uuid4().hex
    test_url = os.getenv("BASALAM_TEST_REDIS_URL")
    if test_url:
        client = Redis.from_url(test_url, socket_connect_timeout=1, socket_timeout=1)
        client.ping()
        server = None
    else:
        server = FakeServer()
        client = FakeRedis(server=server)

    config = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://localhost/unused",
        redis_url=test_url or "redis://localhost:6379/0",
        redis_cache_namespace=namespace,
        category_cache_ttl_seconds=60,
        product_page_cache_ttl_seconds=10,
    )
    monkeypatch.setattr(caching, "settings", lambda: config)
    monkeypatch.setattr(caching.Redis, "from_url", lambda *args, **kwargs: client)
    caching.catalog_cache.cache_clear()
    try:
        yield caching.catalog_cache(), server
    finally:
        caching.catalog_cache.cache_clear()
        if server is None:
            keys = list(client.scan_iter(match=f"{namespace}:catalog:v2:*"))
            if keys:
                client.delete(*keys)
        client.close()


def test_stale_fill_cannot_overwrite_new_generation_and_entries_expire(redis_cache):
    cache, _ = redis_cache
    old = cache.lookup("categories", "flat")
    cache.invalidate("categories")
    fresh = cache.lookup("categories", "flat")
    tag = '"' + "a" * 64 + '"'
    fresh.store(tag, b'{"data":["new"]}')
    old.store(tag, b'{"data":["old"]}')

    hit = cache.lookup("categories", "flat").hit
    assert hit.body == b'{"data":["new"]}'
    assert 0 < cache.client.ttl(fresh.value_key) <= 60
    assert cache.lookup("categories", "tree").hit is None


def test_category_hit_skips_sql_and_preserves_etag(redis_cache, monkeypatch):
    calls = []

    def scalars(statement):
        calls.append(statement)
        return SimpleNamespace(all=lambda: [
            SimpleNamespace(id=1, parent_id=None, name="Ceramics", slug="ceramics", is_active=True)
        ])

    def session():
        yield SimpleNamespace(scalars=scalars)

    monkeypatch.setitem(app.dependency_overrides, get_session, session)
    with TestClient(app) as client:
        first = client.get("/api/v1/categories?format=flat")
        assert first.headers["x-catalog-cache"] == "MISS"
        repeat = client.get("/api/v1/categories?format=flat")
        assert repeat.headers["x-catalog-cache"] == "HIT"
        assert repeat.content == first.content
        assert repeat.headers["etag"] == first.headers["etag"]
        assert repeat.headers["x-request-id"] != first.headers["x-request-id"]
        assert repeat.headers["cache-control"] == first.headers["cache-control"]
        conditional = client.get(
            "/api/v1/categories?format=flat", headers={"If-None-Match": first.headers["etag"]},
        )
        assert conditional.status_code == 304 and conditional.content == b""
        assert conditional.headers["x-catalog-cache"] == "HIT"
        tree = client.get("/api/v1/categories")
        assert tree.headers["x-catalog-cache"] == "MISS"
        assert tree.json()["data"][0]["children"] == []
        private = client.get("/api/v1/categories?format=flat", headers={"Authorization": "Bearer example"})
        assert private.headers["x-catalog-cache"] == "HIT"
        assert private.content == first.content
        assert private.headers["cache-control"] == "private, no-store"
    assert len(calls) == 2


def test_redis_failure_uses_normal_database_read(redis_cache, monkeypatch):
    _, server = redis_cache
    if server is None:
        pytest.skip("Disconnect simulation uses the Redis emulator")

    def session():
        yield SimpleNamespace(scalars=lambda statement: SimpleNamespace(all=lambda: []))

    monkeypatch.setitem(app.dependency_overrides, get_session, session)
    server.connected = False
    with TestClient(app) as client:
        result = client.get("/api/v1/products")
    assert result.status_code == 200
    assert result.json() == {"data": [], "page": {"limit": 20, "next_cursor": None, "has_more": False}}
    assert result.headers["cache-control"] == "public, no-cache"
    assert "x-catalog-cache" not in result.headers
    # Failed invalidation must not turn a committed write into an HTTP failure.
    caching.invalidate_catalog_cache("products")


def _account(client, name):
    mobile = "09" + str(uuid4().int % 10**9).zfill(9)
    credentials = {"mobile": mobile, "password": "cache integration password"}
    response = client.post("/api/v1/users", json={**credentials, "full_name": name})
    assert response.status_code == 201, response.text
    user_id = int(response.json()["data"]["user"]["id"])
    token = client.post("/api/v1/auth/tokens", json=credentials)
    assert token.status_code == 200, token.text
    return user_id, {"Authorization": "Bearer " + token.json()["data"]["access_token"]}


def test_committed_catalog_writes_invalidate_the_public_http_cache(redis_cache):
    database_url = os.getenv("BASALAM_DATABASE_URL")
    if not database_url or not os.getenv("BASALAM_JWT_SECRET"):
        pytest.skip("Requires a migrated disposable PostgreSQL database and test JWT secret")
    if not (make_url(database_url).database or "").startswith("basalam_scenario_smoke_"):
        pytest.skip("Requires a dedicated basalam_scenario_smoke_ test database")
    cache, _ = redis_cache
    patch_type = {"Content-Type": "application/merge-patch+json"}
    slug = "cache-" + uuid4().hex
    products = "/api/v1/products"
    categories = ["/api/v1/categories?format=flat", "/api/v1/categories?format=tree"]

    with TestClient(app) as client:
        admin_id, admin = _account(client, "Cache admin")
        _, seller = _account(client, "Cache seller")
        _, buyer = _account(client, "Cache buyer")
        with Session(engine()) as session:
            session.get(User, admin_id).role = "admin"
            session.commit()

        for path in categories:
            assert client.get(path).headers["x-catalog-cache"] == "MISS"
            assert client.get(path).headers["x-catalog-cache"] == "HIT"
        created = client.post("/api/v1/categories", headers=admin, json={"slug": slug, "name": "Before"})
        assert created.status_code == 201, created.text
        category_id = created.json()["data"]["id"]
        for path in categories:
            refreshed = client.get(path)
            assert refreshed.headers["x-catalog-cache"] == "MISS"
            assert any(row["id"] == category_id for row in refreshed.json()["data"])

        category = f"/api/v1/categories/{category_id}"
        assert client.get(category).headers["x-catalog-cache"] == "MISS"
        assert client.get(category, headers=buyer).headers["x-catalog-cache"] == "HIT"
        patched = client.patch(
            f"/api/v1/categories/{category_id}", headers={**admin, **patch_type}, json={"name": "After"},
        )
        assert patched.status_code == 200, patched.text
        for path in categories:
            refreshed = client.get(path)
            assert refreshed.headers["x-catalog-cache"] == "MISS"
            assert any(row["id"] == category_id and row["name"] == "After" for row in refreshed.json()["data"])

        updated = client.get(category)
        assert updated.headers["x-catalog-cache"] == "MISS"
        assert updated.json()["data"]["name"] == "After"
        shops = "/api/v1/shops"
        assert client.get(shops).headers["x-catalog-cache"] == "MISS"
        shop = client.post("/api/v1/shops", headers=seller, json={"name": "Cache shop", "slug": slug})
        assert shop.status_code == 201, shop.text
        shop_id = shop.json()["data"]["id"]
        shop_path = f"{shops}/{shop_id}"
        assert client.get(shops).headers["x-catalog-cache"] == "MISS"
        assert client.get(shops, headers=buyer).headers["x-catalog-cache"] == "HIT"
        assert client.get(shops, headers={"Authorization": "Bearer invalid"}).status_code == 401
        assert client.get(shops + "?status=closed", headers=buyer).status_code == 403
        assert "x-catalog-cache" not in client.get(shops + "?status=closed", headers=admin).headers
        assert client.get(shop_path).headers["x-catalog-cache"] == "MISS"
        assert client.get(shop_path).headers["x-catalog-cache"] == "HIT"
        assert "x-catalog-cache" not in client.get(shop_path, headers=seller).headers
        assert client.get(products).headers["x-catalog-cache"] == "MISS"
        item = client.post(
            "/api/v1/shops/me/products", headers=seller,
            json={"title": "Original title", "category_id": category_id, "price": 1000, "stock_quantity": 3, "status": "published"},
        )
        assert item.status_code == 201, item.text
        product_id = item.json()["data"]["id"]
        product_detail = products + "/" + product_id

        def check_page(**values):
            response = client.get(products)
            assert response.headers["x-catalog-cache"] == "MISS"
            row = next(row for row in response.json()["data"] if row["id"] == product_id)
            assert all(row[field] == value for field, value in values.items())
            cached = client.get(products, params={"limit": 20})
            assert cached.headers["x-catalog-cache"] == "HIT"
            assert cached.content == response.content

        check_page(title="Original title")
        shared = client.get(products, headers=seller)
        assert shared.headers["x-catalog-cache"] == "HIT"
        assert shared.headers["cache-control"] == "private, no-store"
        for query in ("in_stock=true", "in_stock=false", "sort=price&direction=asc", "sort=price"):
            path = products + "?" + query
            first = client.get(path)
            assert first.headers["x-catalog-cache"] == "MISS"
            again = client.get(path, headers=buyer)
            assert again.headers["x-catalog-cache"] == "HIT"
            assert first.content == again.content
        for query in ("q=Original", f"category_id={category_id}", "q=Original&min_price=1001"):
            path = products + "?" + query
            cold = client.get(path)
            assert "x-catalog-cache" not in cold.headers
            assert client.get(path).headers["x-catalog-cache"] == "MISS"
            hit = client.get(path, headers=buyer)
            assert hit.headers["x-catalog-cache"] == "HIT"
            assert cold.content == hit.content
            assert any(row["id"] == product_id for row in hit.json()["data"]) == ("min_price" not in query)
        assert "x-catalog-cache" not in client.get(products + "?limit=1").headers
        guest = client.get(product_detail)
        assert guest.headers["x-catalog-cache"] == "MISS"
        hit = client.get(product_detail, headers={"If-None-Match": guest.headers["etag"]})
        assert hit.status_code == 304 and hit.headers["x-catalog-cache"] == "HIT"
        assert "x-catalog-cache" not in client.get(product_detail, headers=seller).headers
        assert client.get(products, params={"cursor": "invalid"}).status_code == 400
        assert client.get(products, params={"limit": 0}).status_code == 422

        detail = client.get(product_detail, headers=seller)
        changed = client.patch(
            product_detail, headers={**seller, **patch_type, "If-Match": detail.headers["etag"]},
            json={"title": "Updated title"},
        )
        assert changed.status_code == 200, changed.text
        check_page(title="Updated title", stock_quantity=3)
        assert client.get(product_detail).json()["data"]["title"] == "Updated title"
        assert client.get(product_detail).headers["x-catalog-cache"] == "HIT"
        assert all(row["id"] != product_id for row in client.get(products + "?q=Original").json()["data"])
        assert client.get(products + "?sort=price").headers["x-catalog-cache"] == "MISS"

        address = client.post("/api/v1/users/me/addresses", headers=buyer, json={
            "recipient_name": "Buyer", "recipient_phone": "09123456789", "province": "Tehran",
            "city": "Tehran", "address_line": "Example 1", "postal_code": "0123456789",
        })
        assert address.status_code == 201, address.text
        cart = client.put(f"/api/v1/users/me/cart/items/{product_id}", headers=buyer, json={"quantity": 1})
        assert cart.status_code in (200, 201), cart.text
        body = {"checkout_key": slug, "address_id": address.json()["data"]["id"], "displayed_total": 1000}
        failed = client.post("/api/v1/orders", headers=buyer, json={**body, "displayed_total": 1})
        assert failed.status_code == 409, failed.text
        assert client.get(products).headers["x-catalog-cache"] == "HIT"
        order = client.post("/api/v1/orders", headers=buyer, json=body)
        assert order.status_code == 201, order.text
        check_page(stock_quantity=2)
        assert client.get(product_detail).json()["data"]["stock_quantity"] == 2
        assert client.post("/api/v1/orders", headers=buyer, json=body).status_code == 200
        assert client.get(products).headers["x-catalog-cache"] == "HIT"

        assert client.get(product_detail).headers["x-catalog-cache"] == "HIT"
        # A category move changes both the ancestor path and the parent's
        # product list even though no product has been edited.
        parent = client.post("/api/v1/categories", headers=admin,
                             json={"slug": slug + "-parent", "name": "New parent"}).json()["data"]
        listing = products + "?category_id=" + str(parent["id"])
        for _ in range(3):
            before_move = client.get(listing)
        assert before_move.headers["x-catalog-cache"] == "HIT"
        assert before_move.json()["data"] == []
        assert client.get(category).json()["data"]["ancestors"] == []
        assert client.patch(category, headers={**admin, **patch_type},
                            json={"parent_id": parent["id"]}).status_code == 200
        assert client.get(category).json()["data"]["ancestors"] == [parent]
        assert [row["id"] for row in client.get(listing).json()["data"]] == [product_id]
        assert client.get(product_detail).headers["x-catalog-cache"] == "HIT"
        assert client.get(products).headers["x-catalog-cache"] == "MISS"

        detail = client.get(shop_path, headers=seller)
        renamed = client.patch(shop_path, headers={**seller, **patch_type, "If-Match": detail.headers["etag"]},
                               json={"name": "New shop name"})
        assert renamed.status_code == 200
        assert client.get(product_detail).json()["data"]["shop"]["name"] == "New shop name"
        assert client.get(shop_path).json()["data"]["name"] == "New shop name"
        detail = client.get(shop_path, headers=seller)
        closed = client.patch(
            f"/api/v1/shops/{shop_id}", headers={**seller, **patch_type, "If-Match": detail.headers["etag"]},
            json={"status": "closed"},
        )
        assert closed.status_code == 200, closed.text
        for path in (shop_path, product_detail):
            assert client.get(path).status_code == 404
            for actor in (seller, admin):
                private = client.get(path, headers=actor)
                assert private.status_code == 200
                assert private.headers["cache-control"] == "private, no-store"
                assert "x-catalog-cache" not in private.headers
            assert client.get(path).status_code == 404
        visible = client.get(products)
        assert visible.headers["x-catalog-cache"] == "MISS"
        assert all(row["id"] != product_id for row in visible.json()["data"])


def test_product_invalidation_is_targeted_and_fences_old_fill(redis_cache):
    cache, _ = redis_cache
    other = cache.lookup("product_details", "9")
    other.store('"product-9-1-1"', b'{"data":9}')
    old = cache.lookup("product_details", "8")
    cache.invalidate("products", products=(8,))
    fresh = cache.lookup("product_details", "8")
    old.store('"product-8-1-1"', b'{"data":"stale"}')
    fresh.store('"product-8-2-1"', b'{"data":"current"}')
    assert cache.lookup("product_details", "8").hit.body == b'{"data":"current"}'
    assert cache.lookup("product_details", "9").hit.body == b'{"data":9}'


def test_concurrent_miss_waits_for_one_fill_and_times_out_safely(redis_cache, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    cache, _ = redis_cache
    leader = cache.lookup("shops", "default")
    monkeypatch.setattr(caching, "WAIT_SECONDS", 0)
    assert cache.lookup("shops", "default") is None
    monkeypatch.setattr(caching, "WAIT_SECONDS", 1)
    waiting = Event()
    sleep = caching.sleep

    def signal(seconds):
        waiting.set()
        sleep(seconds)

    monkeypatch.setattr(caching, "sleep", signal)
    with ThreadPoolExecutor(max_workers=4) as pool:
        readers = [pool.submit(cache.lookup, "shops", "default") for _ in range(4)]
        assert waiting.wait(1)
        leader.store('"' + "a" * 64 + '"', b'{"data":[]}')
        assert all(reader.result().hit.body == b'{"data":[]}' for reader in readers)


def test_popular_slots_cannot_confuse_colliding_filters(redis_cache):
    from hashlib import sha256

    cache, _ = redis_cache
    seen = {}
    for i in range(4097):
        variant = f"term-{i}"
        slot = sha256(variant.encode()).hexdigest()[:3]
        if slot in seen:
            break
        seen[slot] = variant
    previous = seen[slot]
    assert previous != variant
    assert cache.lookup("products", previous, repeated=True) is None
    first = cache.lookup("products", previous, repeated=True)
    first.store('"' + "b" * 64 + '"', b'{"data":"first"}')
    assert cache.lookup("products", variant, repeated=True) is None
    second = cache.lookup("products", variant, repeated=True)
    assert second.value_key == first.value_key and second.hit is None
    second.store('"' + "c" * 64 + '"', b'{"data":"second"}')
    assert cache.lookup("products", previous, repeated=True) is None
    assert cache.lookup("products", variant, repeated=True).hit.body == b'{"data":"second"}'
