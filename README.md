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
uv run --locked python -m app.serve
```

Open [Swagger UI](http://127.0.0.1:8000/docs) to test the API. Call `POST /api/v1/auth/tokens` with a registered mobile number and password, copy `data.access_token`, then paste **only the token** into Swagger's **Authorize** dialog. `GET /health` checks process liveness; `GET /ready` checks PostgreSQL connectivity and returns 503 if unavailable. Alembic creates the schema in the existing database, including enums, foreign keys, indexes, and checks. The current migration head is `0010_read_path_indexes`. Migration `0007_product_browse_index` adds a partial index for published-product browsing in `created_at DESC, id DESC` order. Migration `0008` enables `pg_trgm` and concurrently adds separate partial GIN trigram indexes on published-product titles and descriptions for the existing `ILIKE '%term%'` search. PostgreSQL chooses their use by query cost; very short or common terms may gain little. GIN indexes add storage and write overhead. The migration user needs permission to install the extension; downgrade removes the two indexes and retains the shared extension. Migration `0009` adds a published `(price, id)` B-tree for both price directions and bounds, plus a partial newest-order index for published zero-stock products. The existing cursor comparison is preserved; price pages benefit from the new ordering index. The default positive-stock and newest-page queries already use the date index; no duplicate index is added for them. Migration 0010 builds indexes concurrently for shop-filtered product browsing, order and cancelled-order history, and wallet transactions. It replaces the shorter history indexes after the new ones are ready. Budget temporary disk space for the overlap. If interrupted, inspect the new indexes and their validity before retrying. Nonempty product search terms must contain three consecutive letters or digits. Shorter or wildcard-only terms return HTTP 422. Migrations preserve existing records. The original DBML and SQL design files are not needed to run migrations.

## Authentication concurrency

Login reads the password hash, releases its database connection during Argon2id verification and rechecks the hash and account status before issuing a token. Registration creates the user, wallet, welcome credit and cart in one PostgreSQL statement and commits before returning a token.

Start with `python -m app.serve` to share a single login and registration budget across the API workers launched together. The defaults are three active password operations (`BASALAM_ARGON2_WORKERS=3`), eight additional waiting requests (`BASALAM_ARGON2_QUEUE_SIZE=8`) and a 0.5-second wait (`BASALAM_ARGON2_QUEUE_TIMEOUT_SECONDS=0.5`). A full queue or timeout returns HTTP 503 with `AUTH_BUSY` and `Retry-After: 1`. Existing environment overrides still apply. Change an old value of 4 to 3 to use the new default, then restart.

Each separate launcher has its own budget. Direct `uvicorn app.main:app --workers N` creates a separate budget per worker. Use the launcher for multiworker authentication benchmarks. If a worker is forcibly killed while holding a permit, restart the launcher to restore the full budget.

Registration through `POST /api/v1/users` signs the new customer in by default. After a successful HTTP 201, use `data.session.access_token` as the Bearer token. Set `?sign_in=false` for account creation only. Existing customers can sign in through `POST /api/v1/auth/tokens`.

## Automatic API workers

The launcher reads the logical CPU count from the operating system at startup, using process CPU availability when supported. It leaves one logical CPU out of the worker count when possible, then applies these limits from `.env`:

```env
BASALAM_SERVER_MAX_WORKERS=8
BASALAM_SERVER_DB_CONNECTION_BUDGET=60
```

With the default PostgreSQL pool of 15 plus zero overflow per worker, the 60-connection budget allows up to four workers. Set the worker cap to `2` for lighter local use. A budget of 120 would allow eight workers at 15/0 if the CPU count and PostgreSQL headroom permit it. The launcher prints its choice and never runs a load test.

```powershell
uv run --locked python -m app.serve --dry-run   # Show the selected worker count
uv run --locked python -m app.serve --reload    # Development auto-reload, one worker
```

The default address is `127.0.0.1:8000`. Use `--host` and `--port` to change it. `BASALAM_TIMING_FILE` also forces one worker so the diagnostics file has a single writer. Restart after config changes. The fixed-worker benchmark commands still use explicit Uvicorn settings for reproducibility. The Windows launcher prepares the shared listener before spawning workers. Uvicorn's Windows multiworker selector still has a per-worker socket limit under high connection counts.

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
- Version 2 workloads add isolated login, product search, 20 product filter/sort/cursor variants, category/shop/owned-order details and HTTP conditional reads. Public fixtures are discovered before measurement and can be reused; request labels and separate journey outcomes reveal failed or skipped coverage. Re-run older comparisons with the same workload version.
- `load_tests.run` configures host, users, spawn rate, duration, scenario, and warm-up. Public catalog scenarios and independent read scenarios are available. Registration/login, account reads, and optional cart/checkout scenarios need their own configuration; running `catalog` does not exercise those other endpoints.
- `load_tests.stages` keeps workload settings constant across growing datasets and writes separate stage reports plus a summary. Pass the required `--database` argument. Writes are rejected for exact-size comparisons.
- Reports include endpoint and aggregate RPS, failures, p50, p95, p99, response-time distributions, and HTML charts. Restart monitoring for each repetition and use a fresh output folder.

Generated reports, account files, local environments, backups, and internal investigation notes stay outside Git. [PERFORMANCE_ANALYSIS.md](load_tests/PERFORMANCE_ANALYSIS.md) is an empty evidence-report template, not published benchmark results.

## Database connection lifecycle

The default pool retains up to 15 connections per API worker with zero overflow. Override `BASALAM_DATABASE_POOL_SIZE` and `BASALAM_DATABASE_MAX_OVERFLOW` for the deployment's connection budget; multiple workers multiply it. Sessions close after response construction and before network transmission, so slow clients do not retain request transactions. This requires FastAPI 0.121.1 or newer. Current endpoints materialize their data before returning; future streaming endpoints must choose an appropriate session lifetime. Restart running API processes after code or pool-setting changes.

Optional pool diagnostics correlate request IDs with pool-capacity waits, connection creation, SQL execution and total ASGI time, while recording API and Locust CPU separately. See `load_tests.pool_experiment` and the load-testing guide. Timing is off by default; experiments override pool settings only in their API subprocesses and leave the default 15/0 pool/overflow configuration unchanged.

## Product search and query-template experiment

Product substring searches (`GET /api/v1/products?q=...`) use a bounded 4096-row ordered window and a deduplicated title/description fallback in [queries.py](src/app/services/products/queries.py). Both paths retain the same publication, active-shop, filter, ordering and cursor predicates in one SQL statement. Existing trigram indexes support the fallback; non-search listing keeps its existing query. Sparse/no-match searches also pay for the initial window, and PostgreSQL index selection remains dataset-dependent.

The optional [template factory](src/app/services/products/templates.py) reuses up to **128 value-free SQLAlchemy statement shapes per API process**. Filter presence, sorting, stock mode and cursor presence select a shape. Search text, IDs, price bounds, cursor values and page size are supplied through a fresh required-parameter dictionary for each execution. Sessions, request values and query results are not cached. Visibility rules, pagination, response handling, transactions and the default **15/0** connection pool are preserved.

**This experiment is disabled by default.** Selective-search throughput improved in the local comparisons, but anonymous-workload comparisons were inconsistent and connection failures persisted in both modes. Keep it opt-in until broader endpoint testing supports enabling it; construction microbenchmarks alone do not establish an application-wide improvement.

To enable it, stop the API with Ctrl+C, then run these commands from the repository root in the API terminal:

```powershell
$env:BASALAM_SEARCH_TEMPLATES = '1'
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

To return to the original builder, stop the API and restart it with:

```powershell
$env:BASALAM_SEARCH_TEMPLATES = '0'
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

The flag is read directly from the process environment; putting it only in `.env` does not enable it. Export it in the terminal that starts the API. No migration, index creation or database reset is needed. See [the comparison instructions](load_tests/README.md#compare-reusable-search-statements) for fixed-dataset, fixed-workload comparisons with separate CSV/HTML and CPU reports.

## Optional Redis catalog cache

The [catalog cache](src/app/services/catalog_cache.py) shares public response bytes and ETags across API workers. A hit skips the catalog query and response serialization. The cache is disabled when the Redis URL is blank. PostgreSQL remains the source of truth.

If you have Docker, start a local Redis instance in a separate terminal:

```powershell
docker run --rm --name basalam-redis -p 127.0.0.1:6379:6379 redis:8-alpine
```

Add these settings to the API's local `.env` and restart the API:

```env
BASALAM_REDIS_URL=redis://127.0.0.1:6379/0
BASALAM_CATEGORY_CACHE_TTL_SECONDS=60
BASALAM_SHOP_CACHE_TTL_SECONDS=30
BASALAM_PRODUCT_PAGE_CACHE_TTL_SECONDS=10
```

The product TTL defaults to `0` (off). A zero TTL disables that resource family. With the settings above, the following GET responses can use Redis.

| Route under `/api/v1` | Eligible requests | Who shares the entry |
|---|---|---|
| `/categories`, `/categories/{id}` | Active tree, flat list, or detail with ancestors | Everyone |
| `/products` | First 20, newest first or price ascending/descending, optionally filtered by stock | Everyone |
| `/products` with search or category | Repeated first pages of 20, keyed by all filters and ordering | Everyone |
| `/products/{id}` | Published item in an active shop, including shop summary and images | Guests |
| `/shops` | First 20 active shops without search or status filters | Everyone |
| `/shops/{id}` | Active shop | Guests |

Authenticated callers retain `private, no-store` HTTP headers even when a shared public listing hits Redis. Product and shop details can vary by ownership and staff permissions, so signed-in callers follow the normal visibility checks. Personal, financial, staff-only and cursor-paginated responses bypass Redis. Checkout always checks prices, stock and visibility in PostgreSQL.

Try a cold page twice, then repeat a new search three times.

```powershell
$base = 'http://127.0.0.1:8000/api/v1'
foreach ($path in 'products?sort=price&direction=asc','products?q=ceramic') {
    1..3 | ForEach-Object {
        $r = Invoke-WebRequest -UseBasicParsing -Uri "$base/$path"
        "$path  $($r.StatusCode)  $($r.Headers['X-Catalog-Cache'])"
    }
}
```

A cold page normally gives `MISS`, then `HIT`. An absent header means bypass. For searches and category filters the first request records only a digest. A repeat within 60 seconds can fill the response, then the third request can hit. These variants share 4,096 slots with full digest checks and TTLs capped at 15 seconds. Collisions can evict a result but cannot return another filter's data.

A per-key, two-second Redis lease guards fills. Concurrent readers poll for about 40 ms before using PostgreSQL without filling. A generation and lease check prevents stale readers from repopulating invalidated entries. After commit, product edits and new purchases invalidate listings and only the affected item details. Category writes invalidate the category tree, details and product pages. Shop edits invalidate the shop listing, edited shop and product detail group because responses embed shop metadata. Shop status changes also invalidate product listings.

Redis failures fall back to PostgreSQL. Failed invalidations can leave old entries until expiry. Product and shop details require HTTP revalidation. Category lists retain their existing HTTP freshness window. Disable caching for resources requiring immediate visibility during Redis outages. Direct SQL and seed scripts bypass API invalidation. After out-of-band writes, rotate `BASALAM_REDIS_CACHE_NAMESPACE` or wait for expiry. Use consistent settings across workers, separate namespaces per deployment and restart all workers together when upgrading to the v2 cache keys.

See [load test cache reporting](load_tests/README.md#redis-cache-measurements) for hit rates, response times, SQL counts and Redis memory.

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

Search-template regressions in [test_search_templates.py](tests/test_search_templates.py) cover SQL equivalence, required binds, bounded caching, concurrent parameter isolation and first/second-page results. The PostgreSQL HTTP isolation test requires a separately created disposable database whose name starts with `basalam_scenario_smoke_`; it uses and removes its own schema. Index migration tests require a separate fresh `BASALAM_INDEX_TEST_URL` database starting with `basalam_index_test_`. The bulk-seed integration test currently hardcodes `basalam_loadtest`; do not point the suite at an existing benchmark dataset to satisfy it.
