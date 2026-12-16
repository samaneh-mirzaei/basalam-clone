"""Load test configuration and target safety checks."""

import json
from functools import lru_cache
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DISPOSABLE_DATABASES = frozenset({"basalam_loadtest", "basalam_loadtest_100k"})


def enabled(name: str) -> bool:
    if name in {"LOAD_TEST_ENABLE_CART_WRITES", "LOAD_TEST_ENABLE_CHECKOUT"} and enabled("LOAD_TEST_UNCAPPED_CHECKOUT"):
        return True
    return os.getenv(name, "").lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class Account:
    mobile: str
    password: str


def accounts() -> list[Account]:
    path = os.getenv("LOAD_TEST_ACCOUNTS_FILE")
    if path:
        records = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(records, list) or not records:
            raise ValueError("LOAD_TEST_ACCOUNTS_FILE must contain a nonempty JSON array.")
        result = [Account(**row) for row in records]
    elif os.getenv("TEST_USER_MOBILE") and os.getenv("TEST_USER_PASSWORD"):
        result = [Account(os.environ["TEST_USER_MOBILE"], os.environ["TEST_USER_PASSWORD"])]
    else:
        return []
    if any(not account.mobile.startswith("09") or len(account.mobile) != 11 or not account.password for account in result):
        raise ValueError("Each test account needs a valid mobile and a nonempty password.")
    if len({account.mobile for account in result}) != len(result):
        raise ValueError("Test account mobiles must be unique.")
    return result


def validate_target(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("BASE_URL must be an HTTP(S) origin without credentials, path, query, or fragment.")
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return base_url.rstrip("/")
    if host != os.getenv("LOAD_TEST_ALLOWED_HOST", "").lower() or not enabled("LOAD_TEST_CONFIRM_NON_PRODUCTION"):
        raise ValueError("Remote target requires exact LOAD_TEST_ALLOWED_HOST and LOAD_TEST_CONFIRM_NON_PRODUCTION=yes.")
    if parsed.scheme != "https":
        raise ValueError("Remote load-test targets must use HTTPS.")
    return base_url.rstrip("/")


def validate_writes() -> None:
    if enabled("LOAD_TEST_ENABLE_CHECKOUT") and not enabled("LOAD_TEST_ENABLE_CART_WRITES"):
        raise ValueError("Checkout requires LOAD_TEST_ENABLE_CART_WRITES=yes.")
    if (enabled("LOAD_TEST_ENABLE_CART_WRITES") or enabled("LOAD_TEST_ENABLE_CHECKOUT")) and not enabled("LOAD_TEST_DISPOSABLE_DB"):
        raise ValueError("Writes require LOAD_TEST_DISPOSABLE_DB=yes and a disposable target database.")
    if enabled("LOAD_TEST_ENABLE_CART_WRITES") and not os.getenv("LOAD_TEST_ACCOUNTS_FILE"):
        raise ValueError("Writes require LOAD_TEST_ACCOUNTS_FILE with dedicated accounts.")
    if enabled("LOAD_TEST_ENABLE_CHECKOUT") and not enabled("LOAD_TEST_UNCAPPED_CHECKOUT") and len(accounts()) > 10:
        raise ValueError("Checkout is capped at 10 dedicated accounts per run.")


def validate() -> str:
    url = validate_target(os.getenv("BASE_URL", "http://127.0.0.1:8000"))
    validate_writes()
    return url


def fixtures():
    path = os.getenv("LOAD_TEST_FIXTURES_FILE")
    if not path:
        return {"products": [], "category_ids": [], "shop_ids": [], "search_terms": {}, "warnings": []}
    return _read_fixtures(path)


@lru_cache
def _read_fixtures(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))
