"""Exercise real migrations only against an explicitly supplied throwaway DB."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


@pytest.mark.skipif(not os.getenv("BASALAM_INDEX_TEST_URL"), reason="requires fresh disposable index-test PostgreSQL")
def test_search_indexes_upgrade_downgrade_and_search_results():
    url = make_url(os.environ["BASALAM_INDEX_TEST_URL"])
    assert url.host in {"localhost", "127.0.0.1"} and url.database.startswith("basalam_index_test_")
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "BASALAM_DATABASE_URL": url.render_as_string(hide_password=False), "PYTHONDONTWRITEBYTECODE": "1"}
    db = create_engine(url, hide_parameters=True)

    def migrate(action, target):
        result = subprocess.run([sys.executable, "-B", "-m", "alembic", action, target], cwd=root, env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr

    try:
        migrate("upgrade", "0007_product_browse_index")
        with db.begin() as conn:
            conn.execute(text("INSERT INTO users(id,mobile,full_name,password_hash) VALUES (1,'09800000001','Index fixture','not-a-login-account')"))
            conn.execute(text("INSERT INTO shops(id,owner_id,name,slug) VALUES (1,1,'Index shop','index-shop')"))
            conn.execute(text("INSERT INTO products(id,shop_id,title,description,price,stock_quantity,status) VALUES (1,1,'Blue Ceramic Mug',NULL,1,1,'published'),(2,1,'Cup','Handmade CERAMIC vessel',1,1,'published'),(3,1,'Ceramic draft',NULL,1,1,'draft')"))
        for cycle in range(2):
            migrate("upgrade", "head")
            with db.connect() as conn:
                indexes = conn.execute(text("SELECT c.relname,i.indisvalid,i.indisready,pg_get_indexdef(c.oid) AS definition FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid WHERE c.relname IN ('ix_products_published_title_trgm','ix_products_published_description_trgm')")).mappings().all()
                assert len(indexes) == 2
                assert all(row["indisvalid"] and row["indisready"] and "gin_trgm_ops" in row["definition"] and "published" in row["definition"] for row in indexes)
                assert conn.execute(text("SELECT p.id FROM products p JOIN shops s ON s.id=p.shop_id WHERE p.status='published' AND s.status='active' AND (p.title ILIKE '%ceramic%' OR p.description ILIKE '%ceramic%') ORDER BY p.id")).scalars().all() == [1, 2]
            migrate("downgrade", "0007_product_browse_index")
            with db.connect() as conn:
                assert conn.execute(text("SELECT count(*) FROM products")).scalar_one() == 3
                assert conn.execute(text("SELECT count(*) FROM pg_indexes WHERE indexname IN ('ix_products_published_title_trgm','ix_products_published_description_trgm')")).scalar_one() == 0
                assert conn.execute(text("SELECT count(*) FROM pg_extension WHERE extname='pg_trgm'")).scalar_one() == 1
    finally:
        db.dispose()
