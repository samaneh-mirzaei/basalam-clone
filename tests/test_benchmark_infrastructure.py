import os
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from scripts.seed_bulk import expected_counts, seed, check_database
from load_tests.config import validate_writes
from load_tests.presets import STAGES


def test_stage_totals_and_disposable_guard(monkeypatch):
    assert expected_counts(*STAGES["empty"]) == dict.fromkeys(expected_counts(0, 0, 0, 0), 0)
    assert expected_counts(*STAGES["10m"])["wallet_transactions"] == 10_100_000
    monkeypatch.delenv("LOAD_TEST_DISPOSABLE_DB", raising=False)
    with pytest.raises(ValueError, match="DISPOSABLE"):
        check_database(None, "basalam_loadtest")
    monkeypatch.setenv("LOAD_TEST_UNCAPPED_CHECKOUT", "yes")
    with pytest.raises(ValueError, match="DISPOSABLE"):
        validate_writes()


@pytest.mark.parametrize("name", ["basalam_loadtest", "basalam_loadtest_100k"])
def test_named_disposable_database_matches_connection(monkeypatch, name):
    monkeypatch.setenv("LOAD_TEST_DISPOSABLE_DB", "yes")
    conn = SimpleNamespace(execute=lambda statement: SimpleNamespace(scalar_one=lambda: name))
    check_database(conn, name)
    other = "basalam_loadtest_100k" if name == "basalam_loadtest" else "basalam_loadtest"
    with pytest.raises(ValueError):
        check_database(conn, other)
    with pytest.raises(ValueError):
        check_database(conn, "basalam")


@pytest.mark.skipif(not os.getenv("BASALAM_DATABASE_URL"), reason="requires dedicated disposable PostgreSQL")
def test_seed_exact_growth_and_rollback(monkeypatch):
    from scripts import seed_bulk
    from app.data.base import Base
    from app.data.session import engine
    import app.main
    with engine().connect() as conn:
        monkeypatch.setenv("LOAD_TEST_DISPOSABLE_DB", "yes")
        check_database(conn, "basalam_loadtest")
        # Create all fixture tables in an isolated transactional schema.
        schema = "benchmark_test_" + uuid4().hex
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
        conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}, public")
        Base.metadata.create_all(conn, checkfirst=False)
        monkeypatch.setattr(seed_bulk, "engine", lambda: SimpleNamespace(begin=lambda: nullcontext(conn)))
        for sizes in [(0, 0, 0, 0), (2, 4, 3, 4), (3, 6, 4, 6), (3, 6, 4, 6)]:
            assert seed(*sizes, 2, "basalam_loadtest") == expected_counts(*sizes)
            conn.exec_driver_sql("DROP TABLE IF EXISTS pg_temp.bulk_catalog")
        assert conn.execute(text("SELECT sum(amount) FROM wallet_transactions")).scalar() == 3_999_999_994
        assert conn.execute(text("SELECT sum(balance) FROM wallets")).scalar() == 3_999_999_994
        with pytest.raises(ValueError, match="below existing"):
            seed(1, 2, 2, 1, 2, "basalam_loadtest")
        conn.rollback()
