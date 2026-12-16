"""Bounded ordered search with an indexed fallback for sparse text matches."""
from sqlalchemy import func, or_, select, union_all

from app.schemas.products.models import Product

SEARCH_WINDOW = 4096


def search_page_query(base, term, field, direction, fetch):
    """Preserve all base visibility/filter/cursor predicates in one SQL snapshot.

    Common searches finish inside an ordered window. Sparse searches use a
    deduplicated title/description union, allowing each GIN path to be costed
    independently. The fallback is gated in SQL, not by guessing term length.
    """
    return build_search_statement(base, f"%{term}%", field, direction, fetch)


def build_search_statement(base, pattern, field, direction, fetch):
    """Build the same graph with either scalar values or execution bind parameters."""
    descending = direction == "desc"
    def ordering(value, identifier):
        return (value.desc(), identifier.desc()) if descending else (value.asc(), identifier.asc())

    window = (base.with_only_columns(Product.id, field.label("sort_value"), Product.title, Product.description)
              .order_by(*ordering(field, Product.id)).limit(SEARCH_WINDOW)
              .cte("search_window").prefix_with("MATERIALIZED"))
    front = (select(window.c.id, window.c.sort_value)
             .where(or_(window.c.title.ilike(pattern), window.c.description.ilike(pattern)))
             .order_by(*ordering(window.c.sort_value, window.c.id)).limit(fetch)
             .cte("search_front").prefix_with("MATERIALIZED"))
    enough = select(func.count()).select_from(front).scalar_subquery() >= fetch
    columns = (Product.id, field.label("sort_value"))
    title = base.with_only_columns(*columns).where(Product.title.ilike(pattern), ~enough)
    description = base.with_only_columns(*columns).where(Product.description.ilike(pattern), ~enough)
    matches = title.union(description).cte("search_matches").prefix_with("MATERIALIZED")
    fallback = (select(matches.c.id, matches.c.sort_value)
                .order_by(*ordering(matches.c.sort_value, matches.c.id)).limit(fetch)
                .cte("search_fallback"))
    page = union_all(select(front.c.id, front.c.sort_value).where(enough),
                     select(fallback.c.id, fallback.c.sort_value).where(~enough)).cte("search_page")
    return (select(Product).join(page, page.c.id == Product.id)
            .order_by(*ordering(page.c.sort_value, page.c.id)).limit(fetch))
