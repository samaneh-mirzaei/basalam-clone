"""Index published price ordering and sparse unavailable-product pages."""

from alembic import op
import sqlalchemy as sa

revision = "0009_product_price_stock"
down_revision = "0008_product_search_indexes"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        # One B-tree supports both forward and backward price/id ordering.
        op.create_index("ix_products_published_price_id", "products", ["price", "id"],
                        postgresql_where=sa.text("status = 'published'"), postgresql_concurrently=True)
        # Positive stock is common in the fixtures; zero stock otherwise scans the catalog.
        op.create_index("ix_products_published_unavailable_created_id", "products",
                        [sa.text("created_at DESC"), sa.text("id DESC")],
                        postgresql_where=sa.text("status = 'published' AND stock_quantity = 0"),
                        postgresql_concurrently=True)


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index("ix_products_published_unavailable_created_id", table_name="products", postgresql_concurrently=True)
        op.drop_index("ix_products_published_price_id", table_name="products", postgresql_concurrently=True)
