"""Real migrations and API pagination, isolated to a throwaway PostgreSQL DB."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session


@pytest.mark.skipif(not os.getenv("BASALAM_INDEX_TEST_URL"), reason="requires disposable index-test PostgreSQL")
def test_price_stock_migration_and_tied_cursor_pages():
    url = make_url(os.environ["BASALAM_INDEX_TEST_URL"])
    assert url.host in {"127.0.0.1", "localhost"} and url.database.startswith("basalam_index_test_")
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "BASALAM_DATABASE_URL": url.render_as_string(hide_password=False), "PYTHONDONTWRITEBYTECODE": "1"}
    db = create_engine(url, hide_parameters=True)

    def migrate(action, target):
        result = subprocess.run([sys.executable, "-B", "-m", "alembic", action, target], cwd=root, env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr

    migrate("upgrade", "0008_product_search_indexes")
    with db.begin() as conn:
        conn.execute(text("INSERT INTO users(id,mobile,full_name,password_hash) VALUES (1000,'09800001000','Sort fixture','not-a-login-account'),(1001,'09800001001','Closed shop fixture','not-a-login-account')"))
        conn.execute(text("INSERT INTO shops(id,owner_id,name,slug,status) VALUES (1000,1000,'Sort shop','sort-fixture','active'),(1001,1001,'Closed shop','sort-closed','closed')"))
        conn.execute(text("INSERT INTO products(id,shop_id,title,price,stock_quantity,status,created_at) SELECT 1000+i,CASE WHEN i%5=0 THEN 1001 ELSE 1000 END,'Sort fixture '||i,i%9,CASE WHEN i%3=0 THEN 0 ELSE 7 END,CASE WHEN i%7=0 THEN 'draft'::product_status ELSE 'published'::product_status END,'2026-11-01'::timestamptz+(i/4)*interval '1 second' FROM generate_series(1,80) i"))
        count = conn.execute(text("SELECT count(*) FROM products")).scalar_one()
    migrate("upgrade", "head")
    from app.main import app
    from app.data.session import get_session

    def session():
        with Session(db) as current:
            yield current

    previous = app.dependency_overrides.get(get_session)
    app.dependency_overrides[get_session] = session
    try:
        with TestClient(app) as client:
            for sort in ("price", "created_at"):
                for direction in ("asc", "desc"):
                    for stock in (None, True, False):
                        for bounds in (False, True):
                            params = dict(sort=sort, direction=direction, limit=7)
                            sql = "SELECT p.id FROM products p JOIN shops s ON s.id=p.shop_id WHERE p.status='published' AND s.status='active'"
                            if stock is not None:
                                params["in_stock"] = str(stock).lower()
                                sql += " AND p.stock_quantity>0" if stock else " AND p.stock_quantity=0"
                            if bounds:
                                params.update(min_price=2, max_price=6)
                                sql += " AND p.price BETWEEN 2 AND 6"
                            with db.connect() as conn:
                                expected = conn.execute(text(sql+f" ORDER BY p.{sort} {direction},p.id {direction}")).scalars().all()
                            actual = []
                            for page in range(30):
                                response = client.get("/api/v1/products", params=params)
                                assert response.status_code == 200, response.text
                                payload = response.json()
                                actual.extend(int(row["id"]) for row in payload["data"])
                                if not payload["page"]["has_more"]:
                                    break
                                params["cursor"] = payload["page"]["next_cursor"]
                            else:
                                pytest.fail("Pagination did not terminate")
                            assert actual == expected
                            assert len(actual) == len(set(actual))
        with db.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid WHERE c.relname IN ('ix_products_published_price_id','ix_products_published_unavailable_created_id') AND i.indisvalid AND i.indisready")).scalar_one() == 2
        migrate("downgrade", "0008_product_search_indexes")
        with db.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM products")).scalar_one() == count
            assert conn.execute(text("SELECT count(*) FROM pg_indexes WHERE indexname IN ('ix_products_published_price_id','ix_products_published_unavailable_created_id')")).scalar_one() == 0
        migrate("upgrade", "head")
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_session, None)
        else:
            app.dependency_overrides[get_session] = previous
        db.dispose()
