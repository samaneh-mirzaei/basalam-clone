"""PostgreSQL regression coverage for bounded search and its sparse fallback."""
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.data.session import engine, get_session
from app.main import app
from app.schemas.categories.models import Category
from app.schemas.products.models import Product
from app.schemas.shops.models import Shop
from app.schemas.users.models import User


@pytest.mark.skipif(not os.getenv("BASALAM_DATABASE_URL"), reason="requires disposable PostgreSQL")
def test_search_filters_fallback_deduplication_and_cursor_pages():
    marker = "search" + uuid4().hex[:12]
    with engine().connect() as conn:
        transaction = conn.begin()
        session = Session(bind=conn)
        try:
            owners = [User(mobile="09"+str(int(uuid4().hex[:12],16)%10**9).zfill(9), full_name=marker, password_hash="not-a-login") for _ in range(2)]
            session.add_all(owners); session.flush()
            active = Shop(owner_id=owners[0].id, name=marker, slug=marker)
            closed = Shop(owner_id=owners[1].id, name=marker, slug=marker+"-closed", status="closed")
            root = Category(name=marker, slug=marker)
            session.add_all([active,closed,root]); session.flush()
            child = Category(name=marker,slug=marker+"-child",parent_id=root.id)
            session.add(child); session.flush()
            start = datetime(2026,1,1,tzinfo=timezone.utc)
            for i in range(4200):
                # Rare matches lie beyond the 4096-row ordered window.
                title = marker + (" Needle" if i<60 and i!=2 else " Common")
                description = marker+" Needle" if i in (1,2) else None
                session.add(Product(shop_id=active.id,category_id=child.id,title=title,description=description,
                                    price=100+(i%7),stock_quantity=i%3, status="published",created_at=start+timedelta(seconds=i//2)))
            session.add_all([Product(shop_id=active.id,title=marker+" Needle",price=100,stock_quantity=1,status="draft"),
                             Product(shop_id=closed.id,title=marker+" Needle",price=100,stock_quantity=1,status="published")])
            session.flush()
            def dependency():
                yield session
            app.dependency_overrides[get_session] = dependency
            cases = [dict(q=marker+" Needle"),dict(q=marker+" nEeDlE"),dict(q=marker+"_Needle"),dict(q=marker+" Common"),dict(q=marker+" absent"),
                     dict(q=marker+" %"),dict(q=marker+" Needle",sort="price",direction="asc"),
                     dict(q=marker+" Needle",sort="price",direction="desc",min_price=102,max_price=105),
                     dict(q=marker+" Needle",direction="asc",in_stock=True),
                     dict(q=marker+" Needle",in_stock=False,category_id=root.id),
                     dict(q=marker+" Needle",shop_id=active.id)]
            with TestClient(app) as client:
                for params in cases:
                    field = Product.price if params.get("sort")=="price" else Product.created_at
                    desc = params.get("direction","desc")=="desc"
                    query = select(Product.id).join(Shop,Shop.id==Product.shop_id).where(Product.status=="published",Shop.status=="active",or_(Product.title.ilike("%"+params["q"]+"%"),Product.description.ilike("%"+params["q"]+"%")))
                    if "min_price" in params: query=query.where(Product.price>=params["min_price"])
                    if "max_price" in params: query=query.where(Product.price<=params["max_price"])
                    if "in_stock" in params: query=query.where(Product.stock_quantity>0 if params["in_stock"] else Product.stock_quantity==0)
                    if "category_id" in params: query=query.where(Product.category_id==child.id)
                    if "shop_id" in params: query=query.where(Product.shop_id==params["shop_id"])
                    query=query.order_by(field.desc() if desc else field.asc(),Product.id.desc() if desc else Product.id.asc())
                    expected=[str(i) for i in session.scalars(query)]
                    found=[]; cursor=None
                    # Check up to three pages, including cursor continuity and metadata.
                    for _ in range(3):
                        response=client.get("/api/v1/products",params={**params,"limit":20,**({"cursor":cursor} if cursor else {})})
                        assert response.status_code==200,response.text
                        payload=response.json(); found.extend(row["id"] for row in payload["data"])
                        assert found==expected[:len(found)]
                        cursor=payload["page"]["next_cursor"]
                        assert payload["page"]["has_more"] == (len(expected)>len(found))
                        if not cursor: break
                    assert len(found)==len(set(found))
                first=client.get("/api/v1/products",params={"q":marker+" Needle","limit":20})
                assert client.get("/api/v1/products",params={"q":marker+" Needle","limit":20},headers={"If-None-Match":first.headers["etag"]}).status_code==304
                assert client.get("/api/v1/products",params={"q":marker+" Common","cursor":first.json()["page"]["next_cursor"]}).status_code==400
        finally:
            app.dependency_overrides.pop(get_session,None)
            session.close()
            if transaction.is_active: transaction.rollback()
