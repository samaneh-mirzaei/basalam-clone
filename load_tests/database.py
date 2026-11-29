"""Database controls confined to explicitly allowed disposable databases."""
import argparse
import json
from sqlalchemy import text
from app.data.session import engine
from scripts.seed_bulk import check_database, counts, seed

from load_tests.presets import STAGES


def reset(database, confirmation):
    with engine().begin() as conn:
        check_database(conn, database)
        if confirmation != database:
            raise ValueError(f"Reset requires --confirm-disposable {database}")
        conn.execute(text("SELECT pg_advisory_xact_lock(66281943)"))
        tables = conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'"
        )).scalars().all()
        quoted = [conn.dialect.identifier_preparer.quote(table) for table in tables]
        if quoted:
            conn.exec_driver_sql("TRUNCATE " + ", ".join(quoted) + " RESTART IDENTITY")
        conn.execute(text("ANALYZE"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["reset", "counts", "seed"])
    parser.add_argument("--database", default="basalam_loadtest")
    parser.add_argument("--confirm-disposable")
    parser.add_argument("--stage", choices=STAGES, default="empty")
    parser.add_argument("--allow-large", action="store_true")
    args = parser.parse_args()
    if args.action == "reset":
        reset(args.database, args.confirm_disposable)
    if args.action == "seed":
        if args.stage != "empty" and not args.allow_large:
            parser.error("Large stages require --allow-large after reviewing resource estimates")
        print(json.dumps(seed(*STAGES[args.stage], 5000, args.database)))
    else:
        with engine().connect() as conn:
            check_database(conn, args.database)
            print(json.dumps(counts(conn)))


if __name__ == "__main__":
    main()
