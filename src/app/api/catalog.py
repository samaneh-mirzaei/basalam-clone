import base64
import hashlib
import json

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from app.core.errors import APIError
from app.services.catalog_cache import CacheGroup, CatalogCacheLookup, catalog_cache

PUBLIC_CACHE = "public, max-age=60, stale-while-revalidate=300"
PRIVATE_CACHE = "private, no-store"
REVALIDATE_PUBLIC = "public, no-cache"


def tag(kind: str, identifier: int, version: int) -> str:
    return f'"{kind}-{identifier}-{version}"'


def lookup_public(group: CacheGroup, variant: str, *, repeated: bool = False) -> CatalogCacheLookup | None:
    cache = catalog_cache()
    if cache is not None:
        return cache.lookup(group, variant, repeated=repeated)
    return None


def cached_catalog_response(
    request: Request, lookup: CatalogCacheLookup | None, cache_control: str = PUBLIC_CACHE,
) -> Response | None:
    if lookup is None or lookup.hit is None:
        return None
    entry = lookup.hit
    headers = {"Cache-Control": cache_control, "ETag": entry.etag, "X-Catalog-Cache": "HIT"}
    if request.headers.get("if-none-match") == entry.etag:
        return Response(status_code=304, headers=headers)
    return Response(content=entry.body, media_type="application/json", headers=headers)


def _public_json(request: Request, payload: dict, etag: str,
                 lookup: CatalogCacheLookup | None, cache_control: str) -> Response:
    headers = {"Cache-Control": cache_control, "ETag": etag}
    matches = request.headers.get("if-none-match") == etag
    if lookup is not None:
        headers["X-Catalog-Cache"] = "MISS"
    if matches and lookup is None:
        return Response(status_code=304, headers=headers)
    response = JSONResponse(payload, headers=headers)
    if lookup is not None:
        lookup.store(etag, response.body)
    if matches:
        return Response(status_code=304, headers=headers)
    return response


def catalog_response(request: Request, data, etag: str | None = None, private: bool = False,
                     *, cache_lookup: CatalogCacheLookup | None = None, cache_control: str = PUBLIC_CACHE) -> Response:
    if private:
        headers = {"Cache-Control": PRIVATE_CACHE}
        if etag:
            headers["ETag"] = etag
        return JSONResponse({"data": data}, headers=headers)
    if etag is None:
        encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        etag = '"' + hashlib.sha256(encoded).hexdigest() + '"'
    return _public_json(request, {"data": data}, etag, cache_lookup, cache_control)


def page_response(request: Request, data: list, limit: int, next_cursor: str | None, private: bool = False,
                  *, cache_lookup: CatalogCacheLookup | None = None, cache_control: str = PUBLIC_CACHE) -> Response:
    page = {"limit": limit, "next_cursor": next_cursor, "has_more": next_cursor is not None}
    payload = {"data": data, "page": page}
    if private:
        return JSONResponse(payload, headers={"Cache-Control": PRIVATE_CACHE})
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    etag = '"' + hashlib.sha256(encoded).hexdigest() + '"'
    return _public_json(request, payload, etag, cache_lookup, cache_control)


def filter_key(filters: dict) -> str:
    return hashlib.sha256(json.dumps(filters, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def encode_cursor(filters: dict, values: list) -> str:
    raw = json.dumps({"f": filter_key(filters), "v": values}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str | None, filters: dict) -> list | None:
    if cursor is None:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if data["f"] == filter_key(filters) and isinstance(data["v"], list):
            return data["v"]
    except (ValueError, KeyError, TypeError):
        pass
    raise APIError(400, "INVALID_CURSOR", "Cursor does not match the query.")
