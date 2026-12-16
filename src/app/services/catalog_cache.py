"""Shared Redis cache for the public category lists and default product page."""

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy.engine import make_url

from app.core.config import settings

logger = logging.getLogger(__name__)
CacheGroup = Literal["categories", "products"]
ETAG = re.compile(rb'"[0-9a-f]{64}"')

# The generation was read before querying PostgreSQL. Fill only if that
# generation is still current, so an older reader cannot undo invalidation.
FILL_IF_CURRENT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
end
return false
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
    ttl: int
    hit: CachedCatalogResponse | None

    def store(self, etag: str, body: bytes) -> None:
        value = b"\n".join((self.generation, etag.encode("ascii"), body))
        try:
            self.client.eval(
                FILL_IF_CURRENT, 2, self.generation_key, self.value_key, self.generation, value, self.ttl
            )
        except RedisError:
            logger.debug("Catalog cache fill failed")


class CatalogCache:
    def __init__(self, client: Redis, prefix: str, category_ttl: int, product_ttl: int):
        self.client = client
        self.prefix = prefix
        self.ttls = {"categories": category_ttl, "products": product_ttl}

    def enabled(self, group: CacheGroup) -> bool:
        return self.ttls[group] > 0

    def lookup(self, group: CacheGroup, variant: str) -> CatalogCacheLookup | None:
        ttl = self.ttls[group]
        if not ttl:
            return None
        generation_key = f"{self.prefix}:{group}:generation"
        value_key = f"{self.prefix}:{group}:{variant}"
        try:
            generation, value = self.client.mget(generation_key, value_key)
            if generation is None:
                generation = uuid4().hex.encode("ascii")
                if not self.client.set(generation_key, generation, nx=True):
                    # Another worker initialized or invalidated the group.
                    return None
        except RedisError:
            logger.debug("Catalog cache lookup failed")
            return None

        hit = None
        if value is not None:
            stored_generation, _, remainder = value.partition(b"\n")
            etag, _, body = remainder.partition(b"\n")
            if stored_generation == generation and ETAG.fullmatch(etag) and body:
                hit = CachedCatalogResponse(etag.decode("ascii"), body)
        return CatalogCacheLookup(self.client, generation_key, value_key, generation, ttl, hit)

    def invalidate(self, group: CacheGroup) -> None:
        try:
            # One atomic generation change invalidates every variant in this group.
            self.client.set(f"{self.prefix}:{group}:generation", uuid4().hex)
        except RedisError:
            logger.warning("Redis catalog invalidation failed for %s; entries expire by TTL", group)


@lru_cache(maxsize=1)
def catalog_cache() -> CatalogCache | None:
    config = settings()
    url = config.redis_url.get_secret_value() if config.redis_url else ""
    if not url.strip() or not (config.category_cache_ttl_seconds or config.product_page_cache_ttl_seconds):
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
        f"{config.redis_cache_namespace}:catalog:v1:{identity}",
        config.category_cache_ttl_seconds,
        config.product_page_cache_ttl_seconds,
    )


def invalidate_catalog_cache(group: CacheGroup) -> None:
    cache = catalog_cache()
    if cache is not None and cache.enabled(group):
        cache.invalidate(group)
