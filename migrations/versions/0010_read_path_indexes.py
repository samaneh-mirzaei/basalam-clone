"""Index shop browsing and both parts of the history sort keys."""

from alembic import op
from sqlalchemy import text

revision = "0010_read_path_indexes"
down_revision = "0009_product_price_stock"
branch_labels = None
depends_on = None


def upgrade():
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_products_published_shop_created_id", "products", ["shop_id", text("created_at DESC"), text("id DESC")],
            postgresql_where=text("status = 'published'"), postgresql_concurrently=True,
        )
        op.create_index(
            "ix_orders_customer_placed_id", "orders", ["customer_id", text("placed_at DESC"), text("id DESC")],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_orders_customer_cancelled_placed_id", "orders", ["customer_id", text("placed_at DESC"), text("id DESC")],
            postgresql_where=text("status = 'cancelled'"), postgresql_concurrently=True,
        )
        op.create_index(
            "ix_wallet_transactions_wallet_created_id", "wallet_transactions",
            ["wallet_id", text("created_at DESC"), text("id DESC")], postgresql_concurrently=True,
        )
        # Replace the shorter history indexes only after the new ones are ready.
        op.drop_index("ix_orders_customer_placed", table_name="orders", postgresql_concurrently=True)
        op.drop_index("ix_wallet_transactions_wallet_created", table_name="wallet_transactions", postgresql_concurrently=True)


def downgrade():
    with op.get_context().autocommit_block():
        op.create_index("ix_orders_customer_placed", "orders", ["customer_id", "placed_at"], postgresql_concurrently=True)
        op.create_index("ix_wallet_transactions_wallet_created", "wallet_transactions",
                        ["wallet_id", "created_at"], postgresql_concurrently=True)
        op.drop_index("ix_wallet_transactions_wallet_created_id", table_name="wallet_transactions",
                      postgresql_concurrently=True)
        op.drop_index("ix_orders_customer_cancelled_placed_id", table_name="orders", postgresql_concurrently=True)
        op.drop_index("ix_orders_customer_placed_id", table_name="orders", postgresql_concurrently=True)
        op.drop_index("ix_products_published_shop_created_id", table_name="products", postgresql_concurrently=True)
