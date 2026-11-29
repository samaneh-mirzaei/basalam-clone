"""Shared HTTP behavior and account leases for simulated users."""

import logging
import time
from collections import deque
from itertools import cycle

from locust import HttpUser, between
from locust.exception import StopUser

from load_tests.config import Account, accounts, enabled, validate

log = logging.getLogger(__name__)
_accounts = accounts()
_read_accounts = cycle(_accounts) if _accounts else None
_write_accounts = deque(_accounts)
_leased: set[str] = set()
_checked_out: set[str] = set()


def lease_account() -> Account | None:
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
    account: Account | None = None
    user_id: str | None = None
    token_refresh_at: float = 0

    def on_start(self) -> None:
        if self.host.rstrip("/") != validate():
            raise RuntimeError("Locust host override must match the validated BASE_URL.")
        if enabled("LOAD_TEST_ENABLE_CART_WRITES") and type(self.environment.runner).__name__ in {"MasterRunner", "WorkerRunner"}:
            raise RuntimeError("Write workloads require a single Locust process.")
        self.account = None
        self.user_id = None
        self.token_refresh_at = 0
        if not self.authenticated:
            return
        self.account = lease_account() if enabled("LOAD_TEST_ENABLE_CART_WRITES") else (next(_read_accounts) if _read_accounts else None)
        if self.account is None:
            log.error("No test account available for %s", type(self).__name__)
            raise StopUser()
        if not self.login():
            log.warning("Login failed for a dedicated test account")
            self.on_stop()
            raise StopUser()

    def login(self) -> bool:
        if self.account is None:
            return False
        result = self.api("POST", "/api/v1/auth/tokens", "POST /auth/tokens", json={"mobile": self.account.mobile, "password": self.account.password}, validator=lambda value: isinstance(value, dict) and isinstance(value.get("access_token"), str) and isinstance(value.get("user"), dict) and bool(value["user"].get("id")))
        token = result.get("access_token") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token:
            return False
        lifetime = result.get("expires_in_seconds", 3600)
        if not isinstance(lifetime, int) or lifetime <= 0:
            return False
        self.client.headers.update({"Authorization": f"Bearer {token}"})
        self.user_id = result.get("user", {}).get("id")
        self.token_refresh_at = time.monotonic() + max(1, lifetime - 30)
        return True

    def on_stop(self) -> None:
        self.client.headers.pop("Authorization", None)
        release_account(self.account)
        self.account = None
        self.token_refresh_at = 0

    def api(self, method: str, path: str, name: str, expected: tuple[int, ...] = (200,), validator=None, **kwargs):
        """Record bad HTTP statuses and malformed API envelopes as Locust failures."""
        if path != "/api/v1/auth/tokens" and getattr(self, "authenticated", False) and time.monotonic() >= self.token_refresh_at:
            if not self.login():
                raise StopUser()
        with self.client.request(method, path, name=name, catch_response=True, timeout=10, **kwargs) as response:
            if response.status_code not in expected:
                error = getattr(response, "error", None)
                status = response.status_code or f"{type(error).__name__}: {error}"
                response.failure(f"HTTP {status}; expected {expected}")
                if response.status_code == 401 and path != "/api/v1/auth/tokens":
                    self.token_refresh_at = 0
                return None
            try:
                payload = response.json()
                if not isinstance(payload, dict) or "data" not in payload:
                    raise ValueError("missing data envelope")
                if validator is not None and not validator(payload["data"]):
                    raise ValueError("unexpected response data shape")
                return payload["data"]
            except (ValueError, TypeError):
                response.failure("Invalid JSON, data envelope, or response data shape")
                return None

    def api_delete(self, path: str) -> bool:
        if getattr(self, "authenticated", False) and time.monotonic() >= self.token_refresh_at:
            if not self.login():
                return False
        with self.client.delete(path, name="DELETE /users/me/cart/items/:id", catch_response=True, timeout=10) as response:
            if response.status_code != 204:
                response.failure(f"HTTP {response.status_code or 'timeout/network error'}; expected 204")
                return False
            return True

    def products(self, **params) -> list[dict]:
        data = self.api("GET", "/api/v1/products", "GET /products", params={"limit": 20, **params}, validator=lambda value: isinstance(value, list) and all(isinstance(item, dict) and item.get("id") and isinstance(item.get("title"), str) and isinstance(item.get("stock_quantity"), int) for item in value))
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def product_detail(self, product: dict) -> dict | None:
        product_id = product.get("id")
        if not product_id:
            return None
        result = self.api("GET", f"/api/v1/products/{product_id}", "GET /products/:id", validator=lambda value: isinstance(value, dict) and value.get("id") == product_id)
        return result if isinstance(result, dict) else None

    def categories(self) -> list[dict]:
        result = self.api("GET", "/api/v1/categories", "GET /categories", params={"format": "flat"}, validator=lambda value: isinstance(value, list) and all(isinstance(item, dict) and isinstance(item.get("id"), int) for item in value))
        return [item for item in result if isinstance(item, dict)] if isinstance(result, list) else []
