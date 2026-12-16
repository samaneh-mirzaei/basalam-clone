from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, SmallInteger, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import ENUM

from app.data.base import Base


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("price >= 0", name="ck_product_price"),
        CheckConstraint("stock_quantity >= 0", name="ck_product_stock"),
        CheckConstraint("status IN ('draft', 'published', 'hidden', 'archived')", name="ck_product_status"),
        UniqueConstraint("id", "shop_id", name="uq_product_id_shop"),
        Index("ix_products_shop_status", "shop_id", "status"),
        Index("ix_products_published_shop_created_id", "shop_id", text("created_at DESC"), text("id DESC"),
              postgresql_where=text("status = 'published'")),
        Index("ix_products_category_id", "category_id"),
        Index("ix_products_published_price_id", "price", "id", postgresql_where=text("status = 'published'")),
        Index("ix_products_published_unavailable_created_id", text("created_at DESC"), text("id DESC"), postgresql_where=text("status = 'published' AND stock_quantity = 0")),
        Index("ix_products_published_title_trgm", "title", postgresql_using="gin", postgresql_ops={"title": "gin_trgm_ops"}, postgresql_where=text("status = 'published'")),
        Index("ix_products_published_description_trgm", "description", postgresql_using="gin", postgresql_ops={"description": "gin_trgm_ops"}, postgresql_where=text("status = 'published'")),
        Index("ix_products_published_created_id", text("created_at DESC"), text("id DESC"), postgresql_where=text("status = 'published'")),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    shop_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("shops.id", ondelete="RESTRICT"), nullable=False)
    category_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("categories.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    stock_quantity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(ENUM("draft", "published", "hidden", "archived", name="product_status", create_type=False), nullable=False, server_default="draft")
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class ProductImage(Base):
    __tablename__ = "product_images"
    __table_args__ = (UniqueConstraint("product_id", "sort_order", name="uq_product_image_order"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id", ondelete="CASCADE"), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    sort_order: Mapped[int] = mapped_column(SmallInteger, nullable=False)
