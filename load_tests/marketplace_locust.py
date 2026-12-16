"""Marketplace journeys for the isolated load_tests.marketplace launcher."""
import csv
import json
import os
import random
import re
import secrets
import time
from collections import Counter
from pathlib import Path
from uuid import uuid4

import gevent
from locust import LoadTestShape, between, events, task
from locust.runners import LocalRunner

from load_tests import locustfile as reporting  # reuse cache/status/journey listeners
from load_tests.common import ApiUser
from load_tests.config import enabled, validate
from load_tests.scenarios.reads import read_receipt
from load_tests.scenarios.register import signup_session_valid
from load_tests.scenarios.shopping_user import cart_journey, saved_journey

API = "/api/v1"
PATCH = {"Content-Type": "application/merge-patch+json"}
# The launcher records exactly the schedule that Locust will execute.
FOLDER = Path(os.environ["LOAD_TEST_REPORT_PREFIX"]).parent
PROFILE = json.loads((FOLDER / "settings.json").read_text(encoding="utf-8"))
STAGES = PROFILE["stages"]
SECONDS = PROFILE["seconds_per_stage"]
SMOKE = PROFILE["smoke"]
START = None
COUNTS = Counter()
TIMES = {}
SESSIONS = Counter()


class MarketplaceShape(LoadTestShape):
    def tick(self):
        index = int(self.get_run_time() // SECONDS)
        if index < len(STAGES):
            return STAGES[index], PROFILE["spawn_rate"]
        return None


@events.test_start.add_listener
def guard(environment, **kwargs):
    global START
    host = validate()
    if not (isinstance(environment.runner, LocalRunner)
            and environment.host == host == os.getenv("MARKET_ORIGIN")
            and re.fullmatch(r"http://127\.0\.0\.1:\d+", host)
            and re.fullmatch(r"basalam_market_[0-9a-f]{12}", os.getenv("MARKET_DB", ""))
            and all(enabled(key) for key in ("LOAD_TEST_DISPOSABLE_DB", "LOAD_TEST_UNCAPPED_CHECKOUT",
                                             "LOAD_TEST_ENABLE_CART_WRITES", "LOAD_TEST_ENABLE_CHECKOUT"))):
        raise SystemExit("Use the disposable marketplace launcher only")
    START = time.monotonic()


def stage():
    return min(len(STAGES), int((time.monotonic() - START) // SECONDS) + 1)


@events.request.add_listener
def collect(request_type, name, response_time, response_length, response=None, exception=None, **kw):
    phase = stage()
    status = getattr(response, "status_code", 0) or 0
    cache = getattr(response, "headers", {}).get("X-Catalog-Cache", "BYPASS")
    COUNTS[phase, request_type, name, status, cache, int(exception is not None)] += 1
    TIMES.setdefault(phase, Counter())[round(response_time)] += 1


@events.test_stop.add_listener
def export(environment, **kwargs):
    with (FOLDER / "phase-events.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["stage", "method", "label", "status", "cache", "failed", "count"])
        for key, n in sorted(COUNTS.items()):
            writer.writerow([*key, n])
    (FOLDER / "phase-times.json").write_text(json.dumps(TIMES))
    (FOLDER / "sessions.json").write_text(json.dumps(SESSIONS))


def register(user):
    credentials = dict(mobile="097" + f"{secrets.randbelow(10**8):08d}",
                       password=secrets.token_urlsafe(24), full_name="Marketplace shopper")
    data = user.api("POST", API + "/users", "POST /users", expected=(201,),
                    json=credentials, validator=signup_session_valid)
    if data:
        user.client.headers.update({"Authorization": "Bearer " + data["session"]["access_token"]})
    return data


def visit(user):
    """Use the returned page for product discovery and vary term popularity."""
    roll = random.random()
    data = user.fixture_data
    if roll < .10:
        rows = user.categories(random.choice(["tree", "flat"]))
        if rows:
            identifier = random.choice(rows)["id"]
            user.api("GET", f"{API}/categories/{identifier}", "GET /categories/:id")
            if random.random() < .4:
                user.products(category_id=identifier)
        return
    if roll < .17:
        rows = user.api("GET", API + "/shops", "GET /shops")
        if rows:
            identifier = random.choice(rows)["id"]
            user.api("GET", f"{API}/shops/{identifier}", "GET /shops/:id")
            if random.random() < .3:
                user.products(label="shop", shop_id=identifier)
        return
    if roll < .33:
        user.product_detail(random.choice(data["products"]))
        return
    params, label = {}, "default"
    if roll < .50:
        kind = random.choices(["common", "selective", "no-match", "varied"], [45, 20, 5, 30])[0]
        term = random.choice(data["products"])["title"] if kind == "varied" else data["search_terms"][kind]
        if not re.search(r"[^\W_]{3}", term):
            term = data["search_terms"]["common"]
        params, label = {"q": term}, "search-" + kind
    elif roll < .60:
        params, label = {"sort": "price", "direction": random.choice(["asc", "desc"])}, "price"
    elif roll < .70:
        params, label = {"in_stock": True}, "in-stock"
    page = user.product_page(label, **params)
    if page and page["page"]["next_cursor"] and random.random() < .12:
        gevent.sleep(random.uniform(1, 3))
        page = user.product_page("next", cursor=page["page"]["next_cursor"], **params)
    if page and page["data"] and random.random() < .55:
        gevent.sleep(random.uniform(1, 4))
        user.product_detail(random.choice(page["data"]))


class Visitor(ApiUser):
    weight = 62
    wait_time = between(2, 8)

    @task
    def browse(self):
        visit(self)
        if random.random() < (.08 if SMOKE else .001):
            if register(self):
                self.api("GET", API + "/users/me", "GET /users/me")
            self.client.headers.pop("Authorization", None)


class Buyer(ApiUser):
    weight = 38
    authenticated = True
    wait_time = between(2, 6)

    @task
    def session(self):
        # One shopping session is a sequence of 6-14 decisions by a signed-in buyer.
        SESSIONS["started"] += 1
        purchase = random.random() < (.4 if SMOKE else .02)
        if purchase:
            SESSIONS["selected"] += 1
        for _ in range(1 if SMOKE else random.randint(6, 14)):
            roll = random.random()
            if roll < .75:
                visit(self)
            elif roll < .83:
                path = random.choice(["", "/wallet", "/wallet/transactions", "/cart", "/saved-items"])
                self.api("GET", API + "/users/me" + path, "GET /users/me" + path)
            elif roll < .87:
                read_receipt(self)
            elif roll < .91:
                self.address()
            elif roll < .95:
                saved_journey(self)
            elif roll < .997:
                cart_journey(self)
            else:
                self.profile()
            if not SMOKE:
                gevent.sleep(random.uniform(2, 7))
        if purchase:
            cart_journey(self, checkout=True)
        if SMOKE:
            self.profile()
            self.address()
            saved_journey(self)
            read_receipt(self)
        SESSIONS["finished"] += 1

    def profile(self):
        self.api("PATCH", API + "/users/me", "PATCH /users/me", headers=PATCH,
                 json={"full_name": "Customer " + uuid4().hex[:8]})

    def address(self):
        path = API + "/users/me/addresses"
        items = self.api("GET", path, "GET /users/me/addresses")
        if SMOKE or not items or random.random() < .08:
            item = self.api("POST", path, "POST /users/me/addresses", expected=(201,), json={
                "recipient_name": "Demo shopper", "recipient_phone": self.account.mobile,
                "province": "Tehran", "city": "Tehran", "address_line": "Test street",
                "postal_code": "0123456789"})
        else:
            item = random.choice(items)
        if item:
            self.api("GET", path + "/" + str(item["id"]), "GET /users/me/addresses/:id")


class Staff(ApiUser):
    fixed_count = 1
    wait_time = between(70, 130)

    @task
    def manage(self):
        identity = json.loads(os.environ["MARKET_STAFF"])
        info = self.api("POST", API + "/auth/tokens", "POST /auth/tokens [staff]", json=identity)
        if not info:
            return
        self.client.headers.update({"Authorization": "Bearer " + info["access_token"]})
        path = API + "/admin/users"
        self.api("GET", path, "GET /admin/users")
        account = self.api("POST", path, "POST /admin/users", expected=(201,), json={
            "mobile": "096" + f"{secrets.randbelow(10**8):08d}", "password": secrets.token_urlsafe(24),
            "role": "operator", "full_name": "Demo operator"})
        if account:
            url = path + "/" + account["user"]["id"]
            self.api("GET", url, "GET /admin/users/:id")
            self.api("PATCH", url, "PATCH /admin/users/:id", json={"is_active": False}, headers=PATCH)
        category = self.api("POST", API + "/categories", "POST /categories", expected=(201,),
                            json={"name": "Seasonal", "slug": "promo-" + uuid4().hex})
        if category:
            self.api("PATCH", API + "/categories/" + str(category["id"]), "PATCH /categories/:id",
                     json={"name": "Seasonal offers"}, headers=PATCH)


class Merchant(ApiUser):
    fixed_count = 1
    wait_time = between(80, 160)

    @task
    def open_store(self):
        self.client.headers.pop("Authorization", None)
        if not register(self):
            return
        shop = self.api("POST", API + "/shops", "POST /shops", expected=(201,),
                        json={"name": "Test shop", "slug": "seller-" + uuid4().hex})
        if not shop:
            return
        if self.api("GET", API + "/shops/me", "GET /shops/me"):
            self.modify("shops", shop["id"], {"description": "Open for business"})
        item = self.api("POST", API + "/shops/me/products", "POST /shops/me/products", expected=(201,),
                        json={"title": "Seasonal tea", "price": 2500, "stock_quantity": 100, "status": "published"})
        if item and self.product_detail(item, label="seller"):
            self.modify("products", item["id"], {"price": 2450})

    def modify(self, resource, identifier, values):
        tag = {k.lower(): v for k, v in self.last_response_headers.items()}["etag"]
        self.api("PATCH", f"{API}/{resource}/{identifier}", f"PATCH /{resource}/:id",
                 headers={**PATCH, "If-Match": tag}, json=values)


class Probe(ApiUser):
    fixed_count = 1
    wait_time = between(15, 15)

    @task
    def probe(self):
        for path in ("/health", "/ready"):
            self.client.get(path, name="GET " + path, timeout=5)
