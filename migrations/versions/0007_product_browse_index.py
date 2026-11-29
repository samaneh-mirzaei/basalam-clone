"""Read published product pages in their default cursor order."""

from alembic import op
import sqlalchemy as sa

revision = "0007_product_browse_index"
down_revision = "0006_category_active"
branch_labels = None
depends_on = None


def upgrade():
    # Concurrent construction keeps catalog writes available during deployment.
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_products_published_created_id",
            "products",
            [sa.text("created_at DESC"), sa.text("id DESC")],
            postgresql_where=sa.text("status = 'published'"),
            postgresql_concurrently=True,
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.drop_index("ix_products_published_created_id", table_name="products", postgresql_concurrently=True)
