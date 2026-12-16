"""Shared cache of public catalog representations. Redis failures fall back to SQL."""

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from time import monotonic, sleep
from typing import Literal
from uuid import uuid4

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy.engine import make_url

from app.core.config import settings

logger = logging.getLogger(__name__)
CacheGroup = Literal["categories", "products", "product_details", "shops", "shop_details"]
ETAG = re.compile(rb'"(?:[0-9a-f]{64}|product-\d+-\d+-\d+|shop-\d+-\d+)"')
WAIT_SECONDS = 0.04
LEASE_MS = 2000

# Check and claim in one operation. Changing the generation makes an old
# lease immediately replaceable. Deleting a detail and its lease fences its fill.
LOOKUP = """
local generation = redis.call('GET', KEYS[1])
if not generation then
    generation = ARGV[1]
    redis.call('SET', KEYS[1], generation)
end
local prefix = generation .. ':' .. ARGV[3] .. '\\n'
local value = redis.call('GET', KEYS[2])
if value and string.sub(value, 1, #prefix) == prefix then
    return {'hit', string.sub(value, #prefix + 1)}
end
local lease = redis.call('GET', KEYS[3])
if lease and string.sub(lease, 1, #generation) == generation then
    return {'wait'}
end
if ARGV[3] ~= '' and redis.call('GET', KEYS[4]) ~= ARGV[3] then
    redis.call('SET', KEYS[4], ARGV[3], 'EX', 60)
    return {'bypass'}
end
redis.call('SET', KEYS[3], generation .. ARGV[1], 'PX', ARGV[2])
return {'miss', generation}
"""

FILL_IF_CURRENT = """
if redis.call('GET', KEYS[3]) == ARGV[1] .. ARGV[2] then
    redis.call('DEL', KEYS[3])
    if redis.call('GET', KEYS[1]) == ARGV[1] and ARGV[3] ~= '' then
        redis.call('SET', KEYS[2], ARGV[3], 'EX', ARGV[4])
    end
end
"""


@dataclass(frozen=True)
class CachedCatalogResponse:
    etag: str
    body: bytes


@dataclass(frozen=True)
class CatalogCacheLookup:
    client: Redis
    generation_key: str
    value_key: str
    generation: bytes
    token: bytes
    fingerprint: bytes
    ttl: int
    hit: CachedCatalogResponse | None

    def store(self, etag: str, body: bytes) -> None:
        value = b"\n".join((self.generation + b":" + self.fingerprint, etag.encode("ascii"), body))
        self._finish(value)

    def release(self) -> None:
        self._finish(b"")

    def _finish(self, value: bytes) -> None:
        try:
            self.client.eval(
                FILL_IF_CURRENT, 3, self.generation_key, self.value_key, self.value_key + ":lock",
                self.generation, self.token, value, self.ttl,
            )
        except RedisError:
            logger.debug("Catalog cache fill failed")


class CatalogCache:
    def __init__(self, client: Redis, prefix: str, category_ttl: int, product_ttl: int, shop_ttl: int):
        self.client = client
        self.prefix = prefix
        self.ttls = {
            "categories": category_ttl, "products": product_ttl, "product_details": product_ttl,
            "shops": shop_ttl, "shop_details": shop_ttl,
        }
        self._lookup = client.register_script(LOOKUP)

    def enabled(self, group: CacheGroup) -> bool:
        return self.ttls[group] > 0

    def lookup(self, group: CacheGroup, variant: str, *, repeated: bool = False) -> CatalogCacheLookup | None:
        ttl = self.ttls[group]
        if not ttl:
            return None
        fingerprint = b""
        if repeated:
            # One admission marker and one response per slot. Verify the full
            # digest even on collisions. Never put search text in Redis keys.
            fingerprint = sha256(variant.encode()).hexdigest().encode()
            variant = f"popular:{int(fingerprint[:3], 16)}"
            ttl = min(ttl, 15)
        generation_key = f"{self.prefix}:{group}:generation"
        value_key = f"{self.prefix}:{group}:{variant}"
        keys = [generation_key, value_key, value_key + ":lock", value_key + ":seen"]
        token = uuid4().hex.encode()
        deadline = monotonic() + WAIT_SECONDS
        try:
            while True:
                result = self._lookup(keys=keys, args=[token, LEASE_MS, fingerprint])
                if result[0] == b"hit":
                    tag, _, body = result[1].partition(b"\n")
                    if not ETAG.fullmatch(tag) or not body:
                        return None
                    hit = CachedCatalogResponse(tag.decode("ascii"), body)
                    return CatalogCacheLookup(self.client, generation_key, value_key, b"", token, fingerprint, ttl, hit)
                if result[0] == b"miss":
                    return CatalogCacheLookup(self.client, generation_key, value_key, result[1], token, fingerprint, ttl, None)
                if result[0] != b"wait" or monotonic() >= deadline:
                    return None
                sleep(0.005)
        except RedisError:
            logger.debug("Catalog cache lookup failed")
            return None

    def invalidate(self, *groups: CacheGroup, products: tuple[int, ...] = (), shop: int | None = None) -> None:
        # Rotate lists and fence only the affected item fills in one transaction.
        keys = [f"{self.prefix}:product_details:{product}" for product in products]
        if shop is not None:
            keys.append(f"{self.prefix}:shop_details:{shop}")
        try:
            with self.client.pipeline() as pipe:
                for group in groups:
                    pipe.set(f"{self.prefix}:{group}:generation", uuid4().hex)
                if keys:
                    pipe.delete(*keys, *(key + ":lock" for key in keys))
                pipe.execute()
        except RedisError:
            logger.warning("Redis catalog invalidation failed for %s; entries expire by TTL", groups)


@lru_cache(maxsize=1)
def catalog_cache() -> CatalogCache | None:
    config = settings()
    url = config.redis_url.get_secret_value() if config.redis_url else ""
    if not url.strip() or not (config.category_cache_ttl_seconds or config.product_page_cache_ttl_seconds or config.shop_cache_ttl_seconds):
        return None
    try:
        client = Redis.from_url(
            url,
            socket_connect_timeout=0.1,
            socket_timeout=0.1,
            retry=Retry(NoBackoff(), 0),
            max_connections=32,
        )
    except ValueError:
        logger.warning("Invalid Redis cache URL; catalog reads will use PostgreSQL")
        return None
    # Keep deployments isolated by explicit namespace and configured database.
    database = make_url(config.database_url.get_secret_value()).render_as_string(hide_password=True)
    identity = sha256(database.encode()).hexdigest()[:16]
    return CatalogCache(
        client,
        f"{config.redis_cache_namespace}:catalog:v2:{identity}",
        config.category_cache_ttl_seconds,
        config.product_page_cache_ttl_seconds,
        config.shop_cache_ttl_seconds,
    )


def invalidate_catalog_cache(
    *groups: CacheGroup, products: tuple[int, ...] = (), shop: int | None = None,
) -> None:
    cache = catalog_cache()
    if cache is not None:
        cache.invalidate(*groups, products=products, shop=shop)
