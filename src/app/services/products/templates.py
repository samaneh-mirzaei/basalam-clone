"""Bounded cache of value-free, generative SQLAlchemy search statements.

Only structural choices enter the cache. Bind values are supplied in a new
execution dictionary; cached statements are never .params()-cloned or mutated.
No database session, request, user value or result row is retained.
"""
from datetime import datetime
from functools import lru_cache
import os

from sqlalchemy import BigInteger, DateTime, Integer, String, bindparam, literal_column, select

from app.schemas.categories.models import Category
from app.schemas.products.models import Product
from app.schemas.shops.models import Shop
from app.services.products.queries import build_search_statement


def enabled():
    # Isolated experiment. Explicit 0 is the rollback path after evaluation.
    return os.getenv("BASALAM_SEARCH_TEMPLATES", "0").lower() in {"1", "true", "yes"}


def parameter(name, type_):
    return bindparam(name, type_=type_, required=True)


@lru_cache(maxsize=128)
def _statement(sort, direction, category, shop, minimum, maximum, stock, cursor):
    """Private template factory: arguments describe shape, never request values."""
    if sort not in {"created_at", "price"} or direction not in {"asc", "desc"}:
        raise ValueError("Invalid search ordering")
    base = select(Product).join(Shop, Shop.id == Product.shop_id).where(
        Product.status == literal_column("'published'"), Shop.status == "active")
    if category:
        descendants = select(Category.id).where(Category.id == parameter("search_category", Integer), Category.is_active.is_(True)).cte(recursive=True)
        descendants = descendants.union_all(select(Category.id).where(Category.parent_id == descendants.c.id, Category.is_active.is_(True)))
        base = base.where(Product.category_id.in_(select(descendants.c.id)))
    if shop:
        base = base.where(Product.shop_id == parameter("search_shop", BigInteger))
    if minimum:
        base = base.where(Product.price >= parameter("search_min_price", BigInteger))
    if maximum:
        base = base.where(Product.price <= parameter("search_max_price", BigInteger))
    if stock is not None:
        base = base.where(Product.stock_quantity > 0 if stock else Product.stock_quantity == 0)
    field = Product.price if sort == "price" else Product.created_at
    if cursor:
        value = parameter("search_cursor_value", BigInteger if sort == "price" else DateTime(timezone=True))
        identifier = parameter("search_cursor_id", BigInteger)
        comparison = (field > value) | ((field == value) & (Product.id > identifier)) if direction == "asc" else (field < value) | ((field == value) & (Product.id < identifier))
        base = base.where(comparison)
    return build_search_statement(base, parameter("search_pattern", String), field, direction,
                                  parameter("search_fetch", Integer))


def search_query(term, category_id=None, shop_id=None, min_price=None, max_price=None,
                 in_stock=None, sort="created_at", direction="desc", marker=None, limit=20):
    statement = _statement(sort, direction, category_id is not None, shop_id is not None,
                           min_price is not None, max_price is not None, in_stock, bool(marker))
    values = {"search_pattern": f"%{term}%", "search_fetch": limit + 1}
    for name, value in (("search_category", category_id), ("search_shop", shop_id),
                        ("search_min_price", min_price), ("search_max_price", max_price)):
        if value is not None:
            values[name] = value
    if marker:
        values["search_cursor_value"] = int(marker[0]) if sort == "price" else datetime.fromisoformat(marker[0])
        values["search_cursor_id"] = marker[1]
    return statement, values
