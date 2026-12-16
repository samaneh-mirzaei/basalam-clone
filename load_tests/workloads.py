"""Bounded query variants and pure response checks for the existing API."""
from datetime import datetime

VARIANTS = (
    "default", "newest-asc", "price-asc", "price-desc", "min-price", "max-price", "price-range",
    "in-stock", "out-of-stock", "in-stock-price-asc", "in-stock-price-desc",
    "search-common", "search-selective", "search-no-match", "category", "shop",
    "cursor-newest", "cursor-price-asc", "cursor-price-desc", "cursor-price-deep",
)


def case_params(case, fixtures):
    if case not in VARIANTS:
        raise ValueError("Unknown product variant")
    params = {}
    if case == "newest-asc":
        params["direction"] = "asc"
    if "price-asc" in case or case == "cursor-price-deep":
        params.update(sort="price", direction="asc")
    if "price-desc" in case:
        params.update(sort="price", direction="desc")
    if case.startswith("in-stock"):
        params["in_stock"] = True
    if case == "out-of-stock":
        params["in_stock"] = False
    if case in {"min-price", "price-range"}:
        params["min_price"] = fixtures["price_min"]
    if case in {"max-price", "price-range"}:
        params["max_price"] = fixtures["price_max"]
    if case.startswith("search-"):
        params["q"] = fixtures["search_terms"][case.removeprefix("search-")]
    if case == "category":
        params["category_id"] = fixtures["category_ids"][0]
    if case == "shop":
        params["shop_id"] = fixtures["shop_ids"][0]
    return params


def validate_products(rows, params, seen=(), previous=None):
    if not isinstance(rows, list) or len(rows) > params.get("limit", 20):
        return False
    keys, ids = [], []
    stock = params.get("in_stock")
    for row in rows:
        if not isinstance(row, dict) or not row.get("id") or not isinstance(row.get("title"), str):
            return False
        if type(row.get("price")) is not int or type(row.get("stock_quantity")) is not int:
            return False
        if params.get("sort") != "price" and not isinstance(row.get("created_at"), str):
            return False
        try:
            identifier = int(row["id"])
            value = row["price"] if params.get("sort") == "price" else datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError):
            return False
        if identifier in seen or identifier in ids:
            return False
        if stock is not None and (row["stock_quantity"] > 0) != stock:
            return False
        if row["price"] < params.get("min_price", 0) or row["price"] > params.get("max_price", float("inf")):
            return False
        if "shop_id" in params and str(row.get("shop_id")) != str(params["shop_id"]):
            return False
        keys.append((value, identifier))
        ids.append(identifier)
    descending = params.get("direction", "desc") == "desc"
    if keys != sorted(keys, reverse=descending):
        return False
    if previous is not None and keys:
        if descending and keys[0] >= previous or not descending and keys[0] <= previous:
            return False
    return True


def product_page_valid(payload, params, seen=(), previous=None):
    page = payload.get("page", {})
    if not isinstance(page, dict):
        return False
    if type(page.get("has_more")) is not bool or page.get("limit") != params.get("limit", 20):
        return False
    if page["has_more"] and (not isinstance(page.get("next_cursor"), str) or not page["next_cursor"]):
        return False
    if not page["has_more"] and page.get("next_cursor") is not None:
        return False
    return validate_products(payload.get("data"), params, seen, previous)
