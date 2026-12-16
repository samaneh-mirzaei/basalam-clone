"""Read-only bounded discovery; save public fixtures before measured traffic."""
from collections import Counter
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request

VERSION = 2
SEARCH_TOKEN = re.compile(r"[^\W_]{3}")
NO_PRODUCTS_NEEDED = {"register", "login", "account", "order-detail", "categories", "category-detail", "shops", "shop-detail"}


def get(base, path, **params):
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    with urllib.request.urlopen(url, timeout=15) as response:
        payload = json.load(response)
    if not isinstance(payload, dict) or "data" not in payload:
        raise ValueError("Discovery received an invalid API envelope")
    return payload


def validate(fixtures):
    if not isinstance(fixtures, dict) or fixtures.get("version") != VERSION:
        raise ValueError("Expected a version 2 public fixture manifest")
    products = fixtures.get("products")
    if not isinstance(products, list) or len(products) > 3000:
        raise ValueError("Fixture products must be a bounded list (max 3000)")
    for row in products:
        if not isinstance(row, dict) or not str(row.get("id", "")).isdigit() or int(row["id"]) <= 0 or not isinstance(row.get("title"), str):
            raise ValueError("Invalid fixture product")
        if type(row.get("price")) is not int or type(row.get("stock_quantity")) is not int or row["price"] < 0 or row["stock_quantity"] < 0:
            raise ValueError("Invalid fixture price/stock")
    for field in ("category_ids", "shop_ids"):
        if not isinstance(fixtures.get(field), list) or any(not str(i).isdigit() for i in fixtures[field]):
            raise ValueError("Invalid fixture identifiers")
    terms = fixtures.get("search_terms", {})
    if any(not isinstance(terms.get(k), str) or len(terms[k]) > 200 or not SEARCH_TOKEN.search(terms[k]) for k in ("common", "selective", "no-match")):
        raise ValueError("Provide common/selective/no-match search terms of at most 200 characters, each containing three consecutive letters or digits")
    if type(fixtures.get("price_min")) is not int or type(fixtures.get("price_max")) is not int or not 0 <= fixtures["price_min"] <= fixtures["price_max"]:
        raise ValueError("Invalid fixture price range")
    return fixtures


def prepare(base, scenario, source=None, pages=3):
    if source:
        fixtures = validate(json.loads(Path(source).read_text(encoding="utf-8-sig")))
        return fixtures
    products = {}
    warnings = []
    if scenario not in NO_PRODUCTS_NEEDED:
        cursor = None
        for number in range(pages):
            params = dict(limit=100)
            if cursor:
                params["cursor"] = cursor
            page = get(base, "/api/v1/products", **params)
            products.update((str(r["id"]), r) for r in page["data"])
            cursor = page.get("page", {}).get("next_cursor")
            if not cursor:
                break
        # Sample the opposite end as well; this remains a bounded working set.
        page = get(base, "/api/v1/products", limit=100, direction="asc")
        products.update((str(r["id"]), r) for r in page["data"])
    rows = list(products.values())
    categories = get(base, "/api/v1/categories", format="flat")["data"] if scenario not in {"register", "login", "account", "order-detail"} else []
    shops = get(base, "/api/v1/shops", limit=100)["data"] if scenario not in {"register", "login", "account", "order-detail"} else []
    words = Counter(word for row in rows for word in row["title"].split() if SEARCH_TOKEN.search(word))
    prices = sorted(set(row["price"] for row in rows))
    if not categories:
        warnings.append("No categories discovered: category-filter/detail coverage is unavailable.")
    if rows and len(prices) == 1:
        warnings.append("Sampled products have one price: bounds do not represent varied price selectivity.")
    if rows and all(row["stock_quantity"] > 0 for row in rows):
        warnings.append("No zero-stock product sampled: out-of-stock may legitimately return an empty list.")
    titles = [row["title"][:200] for row in sorted(rows, key=lambda row: int(row["id"]))]
    searchable_titles = [title for title in titles if SEARCH_TOKEN.search(title)]
    selective = searchable_titles[min(73, len(searchable_titles) - 1)] if searchable_titles else "Bulk fixture product 1"
    terms = dict(common=words.most_common(1)[0][0] if words else "Bulk", selective=selective)
    terms["no-match"] = "zz_benchmark_no_match_a842bb39"
    fixtures = dict(version=VERSION, products=rows, category_ids=[r["id"] for r in categories],
                    shop_ids=[r["id"] for r in shops], search_terms=terms,
                    price_min=prices[len(prices)//3] if prices else 0,
                    price_max=prices[len(prices)*2//3] if prices else 100,
                    warnings=warnings, discovery_pages=pages)
    if scenario in {"anonymous", "registered", "campaign", "mix", "product-search", "product-variants"}:
        fixtures["search_probes"] = {}
        for kind, term in terms.items():
            probe = get(base, "/api/v1/products", q=term, limit=20)
            fixtures["search_probes"][kind] = dict(rows_on_first_page=len(probe["data"]), has_more=probe.get("page", {}).get("has_more"))
            if kind == "no-match" and probe["data"]:
                raise ValueError("The no-match search unexpectedly found products")
    return validate(fixtures)
