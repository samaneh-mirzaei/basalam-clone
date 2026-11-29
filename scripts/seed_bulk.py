"""Grow synthetic fixtures to the requested counts in a migrated disposable database."""
import argparse
import os
import secrets
import json

from sqlalchemy import text

from app.core.security import hash_password
from app.data.session import engine
from load_tests.config import DISPOSABLE_DATABASES


TABLES = ("users", "wallets", "carts", "wallet_transactions", "shops", "products",
          "orders", "order_parcels", "order_items", "payments")


def expected_counts(shops, products, users, orders):
    return dict(users=users, wallets=users, carts=users, wallet_transactions=users + orders,
                shops=shops, products=products, orders=orders, order_parcels=orders,
                order_items=orders, payments=orders)


def counts(conn):
    return {table: conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
            for table in TABLES}


def check_database(conn, database):
    if os.getenv("LOAD_TEST_DISPOSABLE_DB", "").lower() not in {"yes", "true", "1"}:
        raise ValueError("Set LOAD_TEST_DISPOSABLE_DB=yes first")
    if database not in DISPOSABLE_DATABASES or conn.execute(text("SELECT current_database()")).scalar_one() != database:
        raise ValueError("Select basalam_loadtest or basalam_loadtest_100k and match the connected database")


def seed(shops, products, users, orders, batch_size, database):
    if os.getenv("LOAD_TEST_DISPOSABLE_DB", "").lower() not in {"yes", "true", "1"}:
        raise ValueError("Set LOAD_TEST_DISPOSABLE_DB=yes first")
    if min(shops, products, users, orders) < 0 or batch_size < 1 or users > 99_999_999:
        raise ValueError("Invalid fixture counts or batch size")
    if shops and users <= shops or products and not shops or orders and not products:
        raise ValueError("Reserve user 1 for purchases: users > shops; products need shops; orders need products")
    password_hash = hash_password(os.getenv("LOAD_TEST_SEED_PASSWORD") or secrets.token_urlsafe(32))
    with engine().begin() as conn:
        def execute(sql, **params):
            return conn.execute(text(sql), params)

        check_database(conn, database)
        execute("SELECT pg_advisory_xact_lock(66281943)")
        before = counts(conn)
        # Refuse unrelated rows so target sizes mean exact whole-table counts.
        for table, marker in (("users", "full_name LIKE 'Bulk fixture user %'"),
                              ("shops", "slug LIKE 'bulk-fixture-%'"),
                              ("products", "title LIKE 'Bulk fixture product %'"),
                              ("orders", "checkout_key LIKE 'bulk-fixture-%'")):
            owned = execute(f"SELECT count(*) FROM {table} WHERE {marker}").scalar_one()
            if owned != before[table]:
                raise ValueError(f"Unrelated rows in {table}; use the explicit reset command for a fresh comparison")
        def batches(table, marker, target):
            current = execute(f"SELECT count(*) FROM {table} WHERE {marker}").scalar_one()
            if current > target:
                raise ValueError(f"Requested {table} count is below existing bulk fixtures")
            for first in range(current + 1, target + 1, batch_size):
                yield dict(lo=first, hi=min(target, first + batch_size - 1))

        for bounds in batches("users", "full_name LIKE 'Bulk fixture user %'", users):
            execute("""
                WITH u AS (
                  INSERT INTO users(mobile, full_name, password_hash)
                  SELECT '098'||lpad(i::text,8,'0'), 'Bulk fixture user '||i, :hash
                  FROM generate_series(CAST(:lo AS bigint),CAST(:hi AS bigint)) i RETURNING id
                ), c AS (INSERT INTO carts(user_id) SELECT id FROM u),
                w AS (INSERT INTO wallets(user_id,balance) SELECT id,1000000000 FROM u RETURNING id)
                INSERT INTO wallet_transactions(wallet_id,reason,amount,balance_after)
                SELECT id,'initial_credit',1000000000,1000000000 FROM w
            """, hash=password_hash, **bounds)
        for bounds in batches("shops", "slug LIKE 'bulk-fixture-%'", shops):
            execute("""INSERT INTO shops(owner_id,name,slug,shipping_fee)
                SELECT u.id,'Bulk shop '||i,'bulk-fixture-'||i,0 FROM generate_series(CAST(:lo AS bigint),CAST(:hi AS bigint)) i
                JOIN users u ON u.mobile='098'||lpad((i+1)::text,8,'0')""", **bounds)
        for bounds in batches("products", "title LIKE 'Bulk fixture product %'", products):
            execute("""INSERT INTO products(shop_id,title,price,stock_quantity,status)
                SELECT s.id,'Bulk fixture product '||i,1,100000,'published'
                FROM generate_series(CAST(:lo AS bigint),CAST(:hi AS bigint)) i JOIN shops s
                ON s.slug='bulk-fixture-'|| (1+mod(i-1,:shops))""", shops=shops, **bounds)
        if orders:
            execute("""CREATE TEMP TABLE bulk_catalog ON COMMIT DROP AS
                SELECT row_number() OVER (ORDER BY id) AS n,id,shop_id,title
                FROM products WHERE title LIKE 'Bulk fixture product %'""")
            execute("CREATE UNIQUE INDEX ON bulk_catalog(n)")
        for bounds in batches("orders", "checkout_key LIKE 'bulk-fixture-%'", orders):
            execute("""
                WITH lines AS (
                  SELECT i,p.id product_id,p.shop_id,p.title FROM generate_series(CAST(:lo AS bigint),CAST(:hi AS bigint)) i
                  JOIN bulk_catalog p ON p.n=1+mod(i-1,:products)
                ), bought AS (
                  INSERT INTO orders(customer_id,checkout_key,request_hash,total_amount,
                      ship_recipient_name,ship_recipient_phone,ship_province,ship_city,ship_address_line,ship_postal_code)
                  SELECT u.id,'bulk-fixture-'||i,repeat('0',64),1,'Fixture buyer',u.mobile,'Test','Test','Test street','1234567890'
                  FROM lines CROSS JOIN users u WHERE u.mobile='09800000001'
                  RETURNING id,checkout_key,customer_id
                ), parcel AS (
                  INSERT INTO order_parcels(order_id,shop_id)
                  SELECT b.id,l.shop_id FROM bought b JOIN lines l ON b.checkout_key='bulk-fixture-'||l.i
                  RETURNING id,order_id,shop_id
                ), items AS (
                  INSERT INTO order_items(parcel_id,shop_id,product_id,product_title,unit_price,quantity)
                  SELECT p.id,p.shop_id,l.product_id,l.title,1,1 FROM parcel p
                  JOIN bought b ON b.id=p.order_id JOIN lines l ON b.checkout_key='bulk-fixture-'||l.i
                ), debit AS (
                  UPDATE wallets SET balance=balance-(:hi-:lo+1) WHERE user_id=(SELECT min(customer_id) FROM bought)
                  RETURNING id,balance
                ), ledger AS (
                  INSERT INTO wallet_transactions(wallet_id,reason,reference_id,amount,balance_after)
                  SELECT d.id,'order_payment',b.id,-1,d.balance+:hi-l.i FROM bought b
                  JOIN lines l ON b.checkout_key='bulk-fixture-'||l.i CROSS JOIN debit d RETURNING id,reference_id
                )
                INSERT INTO payments(order_id,wallet_transaction_id,amount)
                SELECT reference_id,id,1 FROM ledger
            """, products=products, **bounds)
        actual = counts(conn)
        expected = expected_counts(shops, products, users, orders)
        if actual != expected:
            raise ValueError(f"Seed count mismatch: expected {expected}, got {actual}")
        execute("ANALYZE")
        return actual


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("shops", "products", "users", "orders"):
        parser.add_argument("--" + name, type=int, required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--batch-size", type=int, default=5000)
    print(json.dumps(seed(**vars(parser.parse_args())), sort_keys=True))
