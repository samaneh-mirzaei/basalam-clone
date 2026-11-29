# Basalam backend

[فارسی](README.fa.md)

FastAPI and PostgreSQL marketplace backend. The implemented API covers registration, JWT authentication, profiles, shops, categories, products and SQL catalog search; owned addresses, wallet and ledger reads, cart and saved items; atomic item transfers, wallet checkout, order receipts, and admin user management. Operators and admins retain ordinary shopping access. Parcel fulfilment, returns, refunds, wallet adjustments, and product-image management are not exposed yet.

## Requirements

- Python 3.11 or newer and [uv](https://docs.astral.sh/uv/)
- PostgreSQL 18 or a compatible recent version, with a database you have created

## Local setup

Run from this repository root:

```powershell
uv sync --locked --extra test
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Create the PostgreSQL database before migrating. Edit `.env` with its real connection URL and a random JWT signing secret of at least 32 characters:

```text
BASALAM_DATABASE_URL=postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam
BASALAM_JWT_SECRET=YOUR_RANDOM_SECRET_OF_AT_LEAST_32_CHARACTERS
BASALAM_DATABASE_POOL_SIZE=15
BASALAM_DATABASE_MAX_OVERFLOW=0
```

Use the actual host, port, database, and credentials for your PostgreSQL instance. The JWT secret is separate from the database password. Percent-encode special characters in URL credentials. `.env.example` contains unusable placeholders. Never commit `.env`.

```powershell
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open [Swagger UI](http://127.0.0.1:8000/docs) to test the API. Call `POST /api/v1/auth/tokens` with a registered mobile number and password, copy `data.access_token`, then paste **only the token** into Swagger's **Authorize** dialog. `GET /health` checks process liveness; `GET /ready` checks PostgreSQL connectivity and returns 503 if unavailable. Alembic creates the schema in the existing database, including enums, foreign keys, indexes, and checks. The current migration head is `0007_product_browse_index`, which adds a partial index for published-product browsing in `created_at DESC, id DESC` order. Migrations preserve existing records; do not recreate the database to apply them. The original DBML and SQL design files are not needed to run migrations.

## Administrative access

Accounts have `customer`, `operator`, or `admin` roles. Every role retains its own wallet, cart, addresses, and checkout. Operator and admin accounts can inspect private catalog entries and use operational shop views and status controls. Full order receipts and shipping details are available only to the customer who placed the order or an admin; admin reads of another customer's receipt are audit logged without address contents. Admins can search users with `GET /api/v1/admin/users`, inspect with `GET /api/v1/admin/users/{user_id}`, create operators/admins with `POST /api/v1/admin/users`, and change role or activity with `PATCH /api/v1/admin/users/{user_id}`. PATCH requires `Content-Type: application/merge-patch+json`; it cannot remove the acting admin's access or the last active admin. These routes do not directly alter wallet balances.

Admins can create and edit categories with `POST /api/v1/categories` and `PATCH /api/v1/categories/{category_id}`. Slugs must be unique; parent categories must exist and be active; circular parent links are rejected. Setting `is_active=false` hides a category from public category reads while preserving product references. Deactivate active children first.

Public registration always creates a customer. The local demo seed below creates a demo admin. The existing local bootstrap command for promoting a separate account is shown below. **Known limitation:** it still requires exactly migration `0005_admin_role` and refuses the current migration head. Until that check is corrected, use the local demo seed for an initial demo admin, or an existing admin for account management. Do not downgrade the database to work around this limitation.

```powershell
uv run python scripts/promote_admin.py --mobile 09XXXXXXXXX --confirm
```

When its migration precondition is met, the command preserves the account password, wallet, ledger, and cart. Keep local database access and `.demo-credentials` private. Demo operator and admin accounts can both shop normally.

For checkout in Swagger UI: register and authenticate a buyer and seller, create the seller's shop and a published product, create a buyer address, add that product to the buyer's cart, and read `GET /api/v1/users/me/cart`. Send its `displayed_total`, the address ID **as a string**, and a new `checkout_key` to `POST /api/v1/orders`. Checkout rechecks stock, product/shop status, price, and wallet funds. An exact retry with the same key and payload returns the original receipt; a changed payload returns 409. The buyer can read `GET /api/v1/users/me/orders` and `GET /api/v1/orders/{order_id}`.

A fresh clone needs its own PostgreSQL database and `.env`; database files and local credentials are never included in Git.

## Demo data

`uv run python scripts/seed_demo.py` creates a buyer, seller, operator, **admin**, shop, two categories, and four products **only** when the configured database is local and named `basalam`. Run migrations first. Each new demo account receives a wallet, one 1,000,000 Toman welcome credit, and an empty cart. The seed is repeatable: it does not reset existing passwords or grant duplicate welcome credits. It writes the shared demo password and account mobiles to the Git-ignored `.demo-credentials` file; read it locally with `Get-Content .demo-credentials`. When upgrading an older seed, it adds the admin account and appends its mobile to the existing credentials file. Three demo products are public; the draft cup is visible to its owner, an operator, or an admin. If the demo accounts already exist but `.demo-credentials` is missing, the seed refuses to reset their passwords.

## Load testing and PostgreSQL data sizes

The separate [load-testing guide](load_tests/README.md) documents Windows PowerShell setup, disposable-database seeding, workload selection, warm-up, staged comparisons, CSV/HTML reports, query plans, and CPU/memory/disk/database monitoring.

- Install Locust in its own environment with `uv venv load_tests/.venv` and `uv pip install --python load_tests/.venv/Scripts/python.exe -r load_tests/requirements.txt`.
- Run the API against the explicitly selected disposable PostgreSQL database. Database tooling accepts only `basalam_loadtest` and `basalam_loadtest_100k`, verifies the connected database name, and requires `LOAD_TEST_DISPOSABLE_DB=yes` for mutations. Reset also requires an explicit matching confirmation.
- `scripts/seed_bulk.py` grows exact shop/product/user/order targets, including dependent wallets, carts, ledger entries, parcels, items, and payments, then verifies counts and runs `ANALYZE`. Presets are empty, 100K, 1M, and 10M; the size refers separately to products and orders, not total rows. Large stages require resource review; do not start 10M casually.
- `load_tests.run` configures host, users, spawn rate, duration, scenario, and warm-up. Public catalog scenarios and independent read scenarios are available. Registration/login, account reads, and optional cart/checkout scenarios need their own configuration; running `catalog` does not exercise those other endpoints.
- `load_tests.stages` keeps workload settings constant across growing datasets and writes separate stage reports plus a summary. Pass the required `--database` argument. Writes are rejected for exact-size comparisons.
- Reports include endpoint and aggregate RPS, failures, p50, p95, p99, response-time distributions, and HTML charts. Restart monitoring for each repetition and use a fresh output folder.

Generated reports, account files, local environments, backups, and internal investigation notes stay outside Git. [PERFORMANCE_ANALYSIS.md](load_tests/PERFORMANCE_ANALYSIS.md) is an empty evidence-report template, not published benchmark results.

## Database connection lifecycle

The default pool retains up to 15 connections per API worker with zero overflow. Override `BASALAM_DATABASE_POOL_SIZE` and `BASALAM_DATABASE_MAX_OVERFLOW` for the deployment's connection budget; multiple workers multiply it. Sessions close after response construction and before network transmission, so slow clients do not retain request transactions. This requires FastAPI 0.121.1 or newer. Current endpoints materialize their data before returning; future streaming endpoints must choose an appropriate session lifetime. Restart running API processes after code or pool-setting changes.

## Current authentication limitations

Access tokens expire after 60 minutes by default. Logout, refresh tokens, password recovery, application-level login/registration throttling, and mobile-ownership verification are not implemented. Changing a password does not revoke existing JWTs. Public registration currently grants a 1,000,000 Toman welcome credit, so treat this as demo behavior before exposing a real marketplace. These limitations have not been fixed by the performance changes. Production TLS, secret handling, and abuse controls require a separate deployment review.

## Tests

```powershell
uv run --locked --extra test pytest -q
```

PostgreSQL integration tests write data and are skipped unless **both** `BASALAM_DATABASE_URL` and `BASALAM_JWT_SECRET` are exported as environment variables; values in `.env` alone do not enable them. Point these variables at a **separate, disposable, migrated database**, never shared or development data. The suite covers authorization, seed account invariants, transfers, checkout rollback and replay, stock and wallet contention, and order ownership. For example, after creating a disposable database:

```powershell
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_test'
$env:BASALAM_JWT_SECRET = 'a-test-only-secret-with-at-least-32-characters'
uv run --locked alembic upgrade head
uv run --locked --extra test pytest -q
```

Clear those two shell variables before using the development database again.


The optional Locust smoke test is skipped if Locust is absent from the test interpreter. Run the no-traffic request-validation/report-writer checks separately with `& .\load_tests\.venv\Scripts\python.exe -m load_tests.smoke`. This uses stub responses and temporary files; it does not benchmark the API.
