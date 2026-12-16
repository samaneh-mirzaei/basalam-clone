"""Shared HTTP behavior and account leases for simulated users."""

import logging
import os
import random
from datetime import datetime
import time
from collections import deque
from itertools import cycle

from locust import HttpUser, between
from locust.exception import StopUser

from load_tests.config import Account, accounts, enabled, validate, fixtures
from load_tests.outcomes import record
from load_tests.workloads import case_params, product_page_valid

log = logging.getLogger(__name__)
_accounts = []
_read_accounts = None
_write_accounts = deque()
_leased: set[str] = set()
_checked_out: set[str] = set()


def ensure_accounts():
    global _accounts, _read_accounts, _write_accounts
    if _accounts:
        return
    _accounts = accounts()
    _read_accounts = cycle(_accounts) if _accounts else None
    _write_accounts = deque(_accounts)


def lease_account() -> Account | None:
    ensure_accounts()
    if not _write_accounts:
        return None
    account = _write_accounts.popleft()
    _leased.add(account.mobile)
    return account


def release_account(account: Account | None) -> None:
    if account and account.mobile in _leased:
        _leased.remove(account.mobile)
        _write_accounts.append(account)


def reserve_checkout(mobile: str) -> bool:
    if enabled("LOAD_TEST_UNCAPPED_CHECKOUT") and enabled("LOAD_TEST_DISPOSABLE_DB"):
        return True
    if mobile in _checked_out or len(_checked_out) >= 10:
        return False
    _checked_out.add(mobile)
    return True


class ApiUser(HttpUser):
    abstract = True
    host = validate()
    wait_time = between(2, 6)
    authenticated = False
    account = None
    user_id = None
    token_refresh_at = 0

    def outcome(self, journey, outcome, reason=""):
        record(journey, outcome, reason)

    def on_start(self):
        if self.host.rstrip("/") != validate():
            raise RuntimeError("Locust host override must match validated BASE_URL")
        self.account = None
        self.user_id = None
        self.token_refresh_at = 0
        self.fixture_data = fixtures()
        self.last_response_headers = {}
        if not self.authenticated:
            return
        self.outcome("account-setup", "attempted")
        ensure_accounts()
        self.account = lease_account() if enabled("LOAD_TEST_ENABLE_CART_WRITES") else (next(_read_accounts) if _read_accounts else None)
        if self.account is None or not self.login():
            self.outcome("account-setup", "failed", "account-or-login-unavailable")
            self.on_stop()
            raise StopUser()
        if enabled("LOAD_TEST_ENABLE_CART_WRITES"):
            if type(self.environment.runner).__name__ in {"MasterRunner", "WorkerRunner"}:
                raise RuntimeError("Writes require a single Locust process")
            cart = self.api("GET", "/api/v1/users/me/cart", "GET /users/me/cart [preflight]", validator=cart_valid)
            saved = self.api("GET", "/api/v1/users/me/saved-items", "GET /users/me/saved-items [preflight]", validator=lambda x: isinstance(x, list))
            if cart is None or cart["items"] or saved is None or saved:
                self.outcome("account-setup", "failed", "writes-require-empty-cart-and-saved-items")
                self.on_stop()
                raise StopUser()
            if enabled("LOAD_TEST_ENABLE_CHECKOUT"):
                addresses = self.api("GET", "/api/v1/users/me/addresses", "GET /users/me/addresses [preflight]", validator=lambda x: isinstance(x, list))
                wallet = self.api("GET", "/api/v1/users/me/wallet", "GET /users/me/wallet [preflight]", validator=wallet_valid)
                if not addresses or not wallet or wallet["balance"] <= 0:
                    self.outcome("account-setup", "failed", "checkout-requires-address-and-wallet-funds")
                    self.on_stop()
                    raise StopUser()
        self.outcome("account-setup", "completed")

    def login(self, label="startup"):
        if self.account is None:
            return False
        result = self.api("POST", "/api/v1/auth/tokens", f"POST /auth/tokens [{label}]",
                          json={"mobile": self.account.mobile, "password": self.account.password},
                          validator=lambda x: isinstance(x, dict) and isinstance(x.get("access_token"), str) and isinstance(x.get("user"), dict) and bool(x["user"].get("id")))
        if not result or type(result.get("expires_in_seconds")) is not int or result["expires_in_seconds"] <= 0:
            return False
        self.client.headers.update({"Authorization": "Bearer " + result["access_token"]})
        self.user_id = result["user"]["id"]
        self.token_refresh_at = time.monotonic() + max(1, result["expires_in_seconds"] - 30)
        return True

    def on_stop(self):
        self.client.headers.pop("Authorization", None)
        release_account(self.account)
        self.account = None
        self.token_refresh_at = 0

    def api(self, method, path, name, expected=(200,), validator=None, envelope_validator=None, return_envelope=False, **kwargs):
        if path != "/api/v1/auth/tokens" and getattr(self, "authenticated", False) and time.monotonic() >= self.token_refresh_at:
            if not self.login(label="renewal"):
                self.outcome("account-session", "failed", "relogin-failed")
                raise StopUser()
        with self.client.request(method, path, name=name, catch_response=True, timeout=10, **kwargs) as response:
            if response.status_code not in expected:
                error = getattr(response, "error", None)
                response.failure(f"HTTP {response.status_code or f'{type(error).__name__}: {error}'}; expected {expected}")
                if response.status_code == 401 and path != "/api/v1/auth/tokens":
                    self.token_refresh_at = 0
                return None
            self.last_response_headers = dict(getattr(response, "headers", {}))
            if response.status_code == 304:
                return {"not_modified": True}
            try:
                payload = response.json()
                if not isinstance(payload, dict) or "data" not in payload:
                    raise ValueError("missing data envelope")
                if validator is not None and not validator(payload["data"]):
                    raise ValueError("unexpected response data shape")
                if envelope_validator is not None and not envelope_validator(payload):
                    raise ValueError("query results or pagination are incorrect")
                return payload if return_envelope else payload["data"]
            except (ValueError, TypeError, KeyError, IndexError):
                response.failure("Invalid JSON, data envelope, response data or query results")
                return None

    def api_delete(self, path, name="DELETE /users/me/cart/items/:id"):
        if getattr(self, "authenticated", False) and time.monotonic() >= self.token_refresh_at and not self.login(label="renewal"):
            return False
        with self.client.delete(path, name=name, catch_response=True, timeout=10) as response:
            if response.status_code != 204:
                response.failure(f"HTTP {response.status_code or 'timeout/network error'}; expected 204")
                return False
            return True

    def product_page(self, label="default", seen=(), previous=None, empty=False, **params):
        params = {"limit": 20, **params}
        return self.api("GET", "/api/v1/products", f"GET /products [{label}]", params=params,
                        envelope_validator=lambda x: product_page_valid(x, params, seen, previous) and (not empty or not x["data"]), return_envelope=True)

    def products(self, label=None, **params):
        if label is None:
            label = "search" if "q" in params else "category-filter" if "category_id" in params else "in-stock" if params.get("in_stock") else "default"
        payload = self.product_page(label, **params)
        return payload["data"] if payload else []

    def pick_product(self, rows=None, hot=False):
        pool = (self.fixture_data.get("products") or rows or [])
        if not pool:
            self.outcome("product-selection", "skipped", "empty-fixture")
            return None
        return random.choice(pool[:3] if hot else pool)

    def product_detail(self, product, label="browse"):
        if not product or not product.get("id"):
            return None
        product_id = str(product["id"])
        return self.api("GET", f"/api/v1/products/{product_id}", f"GET /products/:id [{label}]",
                        validator=lambda x: isinstance(x, dict) and str(x.get("id")) == product_id)

    def categories(self, format="flat"):
        return self.api("GET", "/api/v1/categories", f"GET /categories [{format}]", params={"format": format},
                        validator=lambda x: isinstance(x, list)) or []

    def product_case(self, case):
        journey = "products:" + case
        self.outcome(journey, "attempted")
        try:
            params = case_params(case, self.fixture_data)
        except (KeyError, IndexError):
            self.outcome(journey, "skipped", "fixture-unavailable")
            return
        pages = int(os.getenv("LOAD_TEST_DEEP_PAGES", "5")) if case == "cursor-price-deep" else 2 if case.startswith("cursor-") else 1
        seen = set()
        previous = None
        for number in range(1, pages + 1):
            payload = self.product_page(f"{case}:page-{number}" if pages > 1 else case, seen, previous, empty=(case == "search-no-match"), **params)
            if payload is None:
                self.outcome(journey, "failed", "request-or-validation")
                return
            rows = payload["data"]
            seen.update(int(row["id"]) for row in rows)
            if rows:
                row = rows[-1]
                value = row["price"] if params.get("sort") == "price" else datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
                previous = (value, int(row["id"]))
            if number < pages:
                cursor = payload["page"]["next_cursor"]
                if not cursor:
                    self.outcome(journey, "skipped", "not-enough-pages")
                    return
                params["cursor"] = cursor
        self.outcome(journey, "completed")


def cart_valid(value):
    return isinstance(value, dict) and isinstance(value.get("items"), list) and type(value.get("displayed_total")) is int


def wallet_valid(value):
    return isinstance(value, dict) and type(value.get("balance")) is int and value["balance"] >= 0
