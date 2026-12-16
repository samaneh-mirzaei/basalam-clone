"""Index published product title/description substring searches."""

from alembic import op
import sqlalchemy as sa

revision = "0008_product_search_indexes"
down_revision = "0007_product_browse_index"
branch_labels = None
depends_on = None


def upgrade():
    # pg_trgm supports the endpoint's existing ILIKE '%term%' predicates.
    # Concurrent builds preserve catalog write availability on populated tables.
    with op.get_context().autocommit_block():
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        for column in ("title", "description"):
            op.create_index(
                f"ix_products_published_{column}_trgm",
                "products",
                [column],
                postgresql_using="gin",
                postgresql_ops={column: "gin_trgm_ops"},
                postgresql_where=sa.text("status = 'published'"),
                postgresql_concurrently=True,
            )


def downgrade():
    with op.get_context().autocommit_block():
        for column in ("description", "title"):
            op.drop_index(f"ix_products_published_{column}_trgm", table_name="products", postgresql_concurrently=True)
    # Keep the extension: other database objects may depend on it.
