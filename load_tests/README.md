# PostgreSQL size and Locust benchmarks

For login and signup comparisons, set the disposable database URL as described below, then start the API with `uv run --locked python -m app.serve --port 8001` (match the port to your `BASE_URL`). Check the startup line for API worker count and shared password limits. The default across one launcher is three active hashes plus eight waiting requests, with a 0.5-second timeout. Direct Uvicorn multiworker commands give each process its own limits. Record the launch method alongside worker counts, successful RPS, successful p95 and 503 counts. Registration includes sign-in by default.

All PowerShell commands below run from your clone root. Replace `C:\path\to\basalam-clone` and the PostgreSQL `USERNAME:PASSWORD` placeholders with your local values. Create the selected disposable database and install the application dependencies as described in [the main README](../README.md) before continuing.
Use the dedicated basalam_loadtest database on PostgreSQL. The database tools allow basalam_loadtest and basalam_loadtest_100k and check the requested name against the connected database. Each mutation requires LOAD_TEST_DISPOSABLE_DB=yes.

## Start the API

In terminal 1, set the disposable connection in this process. Use the actual local credentials.

```powershell
Set-Location 'C:\path\to\basalam-clone'
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest'
$env:LOAD_TEST_DISPOSABLE_DB = 'yes'
& .\.venv\Scripts\python.exe -m alembic upgrade head
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

Keep a random JWT secret of at least 32 characters in .env. PostgreSQL must be running on the host and port in the selected URL. Local database startup helpers and database files are not included in Git.

In terminal 2, configure the same connection and verify readiness.

```powershell
Set-Location 'C:\path\to\basalam-clone'
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest'
$env:LOAD_TEST_DISPOSABLE_DB = 'yes'
$env:BASE_URL = 'http://127.0.0.1:8001'
Invoke-RestMethod "$env:BASE_URL/ready"
uv venv load_tests/.venv
uv pip install --python load_tests/.venv/Scripts/python.exe -r load_tests/requirements.txt
```

## Exact data sizes

Stage size means product count and order count, separately. These are exact whole-table targets, not a total across all tables.

| Stage | Shops | Products | Users, wallets, carts each | Orders, parcels, items, payments each | Wallet transactions |
| --- | ---: | ---: | ---: | ---: | ---: |
| empty | 0 | 0 | 0 | 0 | 0 |
| 100k | 100 | 100,000 | 1,000 | 100,000 | 101,000 |
| 1m | 1,000 | 1,000,000 | 10,000 | 1,000,000 | 1,010,000 |
| 10m | 10,000 | 10,000,000 | 100,000 | 10,000,000 | 10,100,000 |

Categories and addresses are empty after reset. The seeder leaves them empty.
All orders have one parcel, one item and one unit of value. Fixture buyer 1 owns all historical orders. Users 2 onward own shops. This is a deliberately simple distribution and does not represent marketplace order diversity. Products have price 1 and stock 100,000. Historical fixtures do not simulate stock history. Wallet balances and debit/credit records agree.

Seeds grow existing fixture counts without adding duplicates. Shrinking and unrelated rows are refused. A failed seed rolls back all fixture changes. SQL inserts use generate_series in batches of 5,000 within one transaction. One Argon2 hash is reused per invocation. Set LOAD_TEST_SEED_PASSWORD consistently to log in as seeded users. Existing passwords are preserved. Numbered mobiles start at 09800000001. The final counts are verified before ANALYZE and commit.

## First empty baseline

The following reset deletes all application rows in basalam_loadtest and preserves Alembic history. Stop other writers first. It requires an explicit confirmation matching the connected database.

```powershell
& .\.venv\Scripts\python.exe -m load_tests.database reset --confirm-disposable basalam_loadtest
& .\load_tests\.venv\Scripts\python.exe -m load_tests.stages --database basalam_loadtest --preset empty --profile baseline --scenario catalog --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
```

The empty baseline measures empty lists. Product detail is skipped until products exist. For an identical request mix across empty and populated stages choose --scenario products, categories, or shops.

## Increasing stages

Review disk and memory capacity before these commands. They execute real benchmarks.

```powershell
& .\load_tests\.venv\Scripts\python.exe -m load_tests.stages --database basalam_loadtest --preset 100k --allow-large --profile baseline --scenario catalog --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
& .\load_tests\.venv\Scripts\python.exe -m load_tests.stages --database basalam_loadtest --preset 1m --allow-large --profile baseline --scenario catalog --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
```

The deferred 10M command is shown for planning. Execute it only after reviewing resources and authorizing the large run.

```powershell
& .\load_tests\.venv\Scripts\python.exe -m load_tests.stages --database basalam_loadtest --preset 10m --allow-large --profile baseline --scenario catalog --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
```

Capacity estimates are unmeasured planning ranges. 100K has roughly 604K rows across the listed tables and may need 1–3 GB free disk. 1M has about 6.04M rows and may need 5–20 GB. 10M has about 60.41M rows and may need 50–150 GB or more including indexes, temporary data and WAL. Concurrent transactions and retained WAL can increase that. Start with 8 GB RAM for small runs and review memory pressure before large runs. Large transactional seeds can take minutes to hours. No capacity or throughput claim has been measured.

For custom small targets, --stage accepts shops products users orders.

```powershell
& .\load_tests\.venv\Scripts\python.exe -m load_tests.stages --database basalam_loadtest --stage 2 20 3 10 --stage 4 40 5 20 --scenario catalog --users 1 --spawn-rate 1 --run-time 10s --warm-up 2s
& .\.venv\Scripts\python.exe -m load_tests.database counts
```

Use nondecreasing stages. Stage comparisons reject writes, verify table counts before and after each run, and stop on failures. They save settings.json, per-stage counts.json and counts-after.json, separate CSV/HTML reports and summary.csv.

## Workloads and standalone runs

These are version 2 workloads. Keep the workload version, code hash and fixture hash with results. Detail selection, search traffic and account journeys changed; older reports are not directly comparable even when the scenario name is the same. Re-run both sides with the same version before attributing a difference to application code or indexes.

- `catalog`: deliberately simple baseline. Task weights are 6 default product lists, 3 list-plus-detail journeys, 2 flat category lists and 1 shop list. With products present, approximate HTTP distribution is 60% product lists, 20% details, 13% categories and 7% shops. Details are sampled from the saved product working set. No search, price filtering or writes.
- `anonymous`: task weights 6 default lists, 3 categories, 3 list-plus-detail journeys and 2 text searches. Approximate HTTP distribution: 53% default lists, 18% details, 18% categories and 12% searches (rounding applies). Search is split equally between common, selective and no-match terms. It has no shop-list task. This exercises different SQL from `catalog`, despite sharing the products route.
- `products`: default first-page product list only. `product-detail`: detail requests only during measurement; discovery is outside Locust statistics. `categories`: flat/tree list task weights 2:1. `shops`: shop list only. `category-detail` and `shop-detail`: isolated detail requests using saved IDs.
- `product-variants`: cycle through the 20 cases below, or select one with `--variant`. Each filter/sort/cursor page has a separate statistics label. `product-search`: equal-probability common, selective and no-match searches.
- `registered`: authenticated browsing; task weights 5 lists, 2 searches, 1 category-plus-stock filter, 3 details, 2 profile and 1 wallet. Missing categories produce an explicit skip and stock-only fallback.
- `account`: weighted profile (3), wallet (2), transactions (1), addresses (1), orders (2), saved items (2), cart (3), receipt journey (1). Paginated collections also request page 2 when available. Receipts first discover an owned order. `order-detail` isolates that owned-order journey and fails coverage if no receipt completes.
- `login`: repeatedly signs in with existing dedicated accounts through `POST /api/v1/auth/tokens`.
- `register`: creates and signs in a new customer with one `POST /api/v1/users` request. The scenario validates the returned session and counts a completed registration-login journey. It requires a disposable PostgreSQL target. A busy password queue returns HTTP 503 and counts as a failed request.

- `shopping`: task weights 5 stock lists, 4 product selections/details, 3 cart reads, 1 cart journey and 1 saved-item/transfer journey. Write tasks fall back to cart reads when disabled. Selection makes one detail request per candidate, rather than requesting the chosen detail twice.
- `campaign`: task weights 7 stock-list-plus-hot-detail journeys, 4 common-term stock searches, 2 cart reads and 1 optional cart/checkout journey. Hot details use the first three saved fixture products; ordinary details vary across the fixture. Think time is 0.5–2 seconds, versus 2–6 seconds for other visitors.
- `mix`: visitor-class weights anonymous 6, registered 3, shopping 2, campaign 1. These are virtual-user proportions, not HTTP percentages; task request counts and think times differ.
- `catalog-cache`: product list followed by `If-None-Match` revalidation; 200 and 304 are reported separately in status counters. A 304 can follow either a Redis hit or a database query. Check the cache report to distinguish them.

Task weights are selection probabilities, not guaranteed percentages. Request counts vary with extra cursor pages, empty datasets, startup logins and failed requests. None of these scenarios is a complete functional or security test of all application endpoints.

```powershell
& .\load_tests\.venv\Scripts\python.exe -m load_tests.run --scenario products --host http://127.0.0.1:8001 --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
```

Profiles default to baseline 10/1/2m, normal 50/2/5m, high 100/5/5m and stress 200/10/5m (users/spawn rate/duration). Spike uses a fixed 150 second schedule. Any positive user count is configurable subject to available resources and write safeguards. The stage runner explicitly fixes concurrency and timing across stages.

Warm-up is a separate read run to exercise connections and caches. Its CSV/HTML files have a warmup suffix and are excluded from summary.csv. Measured users reconnect after warm-up. This measures a warm server/database with fresh client sessions. It does not guarantee a steady state.

## Optional writes

Register creates a new random mobile each iteration and separately records POST /users and POST /auth/tokens. It requires the disposable declaration. It permanently grows the database.

Authenticated workloads need TEST_USER_MOBILE/TEST_USER_PASSWORD or LOAD_TEST_ACCOUNTS_FILE, a private JSON array of objects with mobile and password. Cart writes require LOAD_TEST_ENABLE_CART_WRITES=yes, a disposable declaration, and one exclusive dedicated account per virtual user. Use shopping, campaign or mix. Preflight requires empty carts and saved-item lists; checkout additionally requires an address and positive wallet balance. Insufficient funds for a particular cart are recorded as a skip. The bulk seeder does not create delivery addresses: prepare those on dedicated accounts before enabling checkout.

Checkout additionally needs LOAD_TEST_ENABLE_CHECKOUT=yes, owned addresses, sufficient stock and wallet funds. Its default caps are one attempt per account and ten accounts. LOAD_TEST_UNCAPPED_CHECKOUT=yes enables cart writes and checkout and removes the caps, still requiring a disposable declaration and dedicated accounts. Use a single Locust process. Writes cannot be used for exact-size stage comparisons. Reset before returning to read comparisons.

## Results and reproduction

Locust writes aggregate and endpoint statistics with request count, mean, median/p50, p95, p99, min/max, RPS and failures. summary.csv includes p50/p95/p99, RPS and failure fraction. Multiply failure fraction by 100 for percentage. Read the same columns per endpoint in *_stats.csv. *_stats_history.csv captures history, *_failures.csv captures failures, *_response_times.csv captures histogram buckets and *_status_codes.csv captures status/network/timeout counts. HTML provides charts. Generated reports and secrets are ignored by Git.

### Redis cache measurements

Each run adds `*_cache.csv` with one row per Locust GET label. It covers HTTP 200 and 304 responses. Hits and misses come from `X-Catalog-Cache`. Bypasses include private requests, disabled caching, first-time search admission, Redis failure and lock timeouts. Hit rate is `100 × hits / (hits + misses)` and stays blank when both are zero. P50, P95 and P99 are in milliseconds for each outcome. Use the status and failures reports separately.

With the [API Redis configuration](../README.md#optional-redis-catalog-cache) also set in the monitor terminal, `load_tests.capture_benchmark monitor` saves `redis-before.json` and `redis-after.json`. Compare `used_memory` in bytes and the change in `evicted_keys`. These counters cover the whole Redis server. Redis key hits include internal bookkeeping. Use the Locust CSV for HTTP response hits.

For SQL counts, start a single API worker with a new `BASALAM_TIMING_FILE` path. Each JSONL row includes `catalog_cache`, `route`, `sql_count` and `server_ms`. A public catalog hit avoids catalog SQL. Authentication dependencies can still issue SQL. Compare Redis off and on with identical fixture, database, worker, pool, user and warm-up settings. Use a fresh cache namespace for each cold run. Fixed search fixtures favor hits, so check a varied mix before estimating real-world savings.

Use the same source revision, dependency versions, server worker count, machine, database configuration, seed targets, workload, users, spawn rate, duration and warm-up. Reset and reseed to repeat a full comparison. Each run records workload settings and random seed 42; scheduling, response timing, generated timestamps and cache state still vary. Do not treat one short run as a capacity measurement. Record PostgreSQL version and hardware beside the reports.

The HTTP client cannot prove which database the API process uses. Start the API with the explicit disposable URL above and keep other writers stopped. Remote hosts retain the exact-host allowlist and nonproduction confirmation checks from config.py.

Use [PERFORMANCE_ANALYSIS.md](PERFORMANCE_ANALYSIS.md) as the empty evidence template. Internal audits, local performance investigations, raw captures and backups are intentionally excluded from Git; published source does not include measured benchmark results.


## Capture query plans and resource metrics

Use this workflow for each approved benchmark repetition. The collector is
[capture_benchmark.py](capture_benchmark.py). It uses the application's Python
environment, SQLAlchemy and psycopg, plus psutil for Windows process metrics.
If psutil is missing, install it in that environment before capturing.

```powershell
uv pip install --python .venv/Scripts/python.exe psutil
```

The collector accepts `basalam_loadtest` and `basalam_loadtest_100k`. Pass --database to select the expected connection.
It runs diagnostic SELECTs and, in plans mode, EXPLAIN ANALYZE SELECTs. It writes
files under the output directory and refuses to overwrite existing files.
Choose a fresh run folder for every repetition. Label it with the actual
seeded stage and user count. The commands below assume the existing 1M stage
and ten virtual users. Seeding is handled separately by the earlier commands.

### Terminal 1 - API server

Start the API with the explicit disposable connection. Keep the existing JWT
secret in .env. Record the source revision, PostgreSQL version, hardware and
server worker count with the benchmark artifacts. Keep these settings the same
across dataset-size comparisons.

```powershell
Set-Location 'C:\path\to\basalam-clone'
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest'
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

If the API is already running with this connection, use that process.

### Terminal 2 - query plans, then live metrics

Configure the same connection and verify the actual table counts before
choosing the dataset label.

```powershell
Set-Location 'C:\path\to\basalam-clone'
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest'
$env:LOAD_TEST_DISPOSABLE_DB = 'yes'
$run = 'load_tests\reports\diagnostics-1m-10users-01'

& .\.venv\Scripts\python.exe -m load_tests.database counts
& .\.venv\Scripts\python.exe -m load_tests.capture_benchmark plans --output "$run\plans"
```

Plans mode saves `identity.json`, `products-plan.json`, `shops-plan.json` and
`categories-plan.json`. It captures the existing default first-page list SQL,
including the product/shop visibility join and LIMIT 21. Each plan contains
actual execution time, row counts, settings and buffer statistics. Other
filters, cursor pages and detail queries need their own matching SQL plans.

EXPLAIN ANALYZE executes the SELECT. Run these plans before the benchmark's
warm-up so their extra query work is outside the measured load interval.
Plans collected this way describe execution under light diagnostic load.
They do not measure execution under concurrent traffic.
[PostgreSQL EXPLAIN documentation](https://www.postgresql.org/docs/18/using-explain.html)

Then start monitoring in the same terminal before launching Locust.

```powershell
& .\.venv\Scripts\python.exe -m load_tests.capture_benchmark monitor --seconds 600 --interval 2 --output "$run\metrics"
```

Leave it running while Locust executes. When Locust finishes, press Ctrl+C in
this terminal. The collector then saves its final database snapshots. Increase
`--seconds` to cover longer benchmarks, including warm-up and ramp time.

The metrics directory contains the following artifacts.

- `identity.json` records the connected database, PostgreSQL version and
  `track_io_timing` setting.
- `samples.jsonl` records a UTC timestamp and monotonic time, system CPU and
  memory, cumulative disk counters, process CPU/RSS/thread counts, and
  PostgreSQL connection states, wait events, query ages and blocking PIDs.
- `database-before.json` and `database-after.json` capture pg_stat_database.
- `io-before.json` and `io-after.json` capture pg_stat_io.

Process samples include accessible Python and PostgreSQL processes on the
machine, including the collector itself, which is labeled. Use PIDs to
identify the API and Locust processes. Other PostgreSQL clusters may also be
present in process samples. Database activity is filtered to the database selected with --database,
while pg_stat_io and operating-system disk counters cover broader activity.
The first CPU sample for a newly observed process is null because the
collector needs a previous sample to calculate its percentage.

### Terminal 3 - Locust

Use the same run-folder label as terminal 2. This standalone command measures
the existing dataset and writes its reports alongside the diagnostics.

```powershell
Set-Location 'C:\path\to\basalam-clone'
$env:BASE_URL = 'http://127.0.0.1:8001'
$env:LOAD_TEST_REPORT_DIR = 'load_tests\reports\diagnostics-1m-10users-01\locust'

Invoke-RestMethod "$env:BASE_URL/ready"
& .\load_tests\.venv\Scripts\python.exe -m load_tests.run --scenario catalog --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
```

Keep scenario, user count, spawn rate, duration and warm-up equal for matching
comparisons. Record the observed peak users and time at target from history.
For automatic staged runs, keep the monitor active over the intended stage
and use the timestamps and stage folders to align the measurements.
The standalone report-directory setting above applies to load_tests.run;
the staged runner creates its own numbered report directories.

### Terminal 4 - Python CPU profiles and thread stacks

PostgreSQL exposes waits inside PostgreSQL. Requests waiting for an
application thread or SQLAlchemy connection may not yet appear as active SQL.
Use Python stack sampling to collect supporting evidence about those waits.
Install the external profiler once.

```powershell
uv tool install py-spy
```

While Locust is running, identify the process listening on port 8001.

```powershell
Set-Location 'C:\path\to\basalam-clone'
$apiPid = Get-NetTCPConnection -LocalPort 8001 -State Listen |
    Select-Object -ExpandProperty OwningProcess -Unique
$apiPid
$run = 'load_tests\reports\diagnostics-1m-10users-01'
```

For the single-process server above, this should identify one PID. Save
repeated thread stacks while the workload is active.

```powershell
1..12 | ForEach-Object {
    py-spy dump --pid $apiPid |
        Out-File "$run\threads-$_.txt" -Encoding utf8
    Start-Sleep -Seconds 5
}
```

Optionally collect a 60-second CPU profile while Locust is still running.
Use a separate profiling terminal if it should overlap the stack snapshots.

```powershell
py-spy record --pid $apiPid --duration 60 -o "$run\api-profile.svg"
```

If attaching produces an access-denied error, run the profiling terminal as
Administrator. Multi-worker servers require identifying and sampling the
worker processes as well. py-spy supports inspecting running Python processes
without modifying their source.
[py-spy documentation](https://github.com/benfred/py-spy)

### Interpret the combined evidence

- Query plans show actual execution time, rows and buffer operations. Compare
  estimated versus actual rows, sorts and temporary-file work. A sequential
  scan alone does not establish a performance problem.
- Repeated active `IO` or `Lock` waits identify PostgreSQL waiting categories.
  Idle `ClientRead` connections commonly indicate PostgreSQL is waiting for
  its client. Query age is elapsed time, not a CPU-time measurement.
- Repeated SQLAlchemy pool/queue frames suggest connection contention. Stack
  snapshots do not provide exact per-request checkout durations. Threads
  waiting on unrelated work must be distinguished by their full stacks.
- Application thread counts do not quantify time spent waiting for an AnyIO
  thread token. Exact thread-queue and pool-checkout durations require temporary
  diagnostic instrumentation because the current app does not emit them.
- Compare application, PostgreSQL and Locust CPU/memory together. A process can
  exceed 100% CPU when using multiple cores. RSS is process resident memory;
  summing it across processes can double-count shared memory.
- Disk counters are cumulative. Read throughput is the change in read_bytes
  divided by elapsed seconds, and write throughput uses write_bytes. Device
  counters can include unrelated processes. Available timing counters vary on
  Windows and should not automatically be interpreted as disk saturation.
- Subtract database and I/O snapshots to obtain activity during the interval.
  Check stats_reset timestamps before comparing cumulative values.
  PostgreSQL buffer reads may be served from the operating-system cache.
  I/O timing values require the corresponding timing settings to be enabled.
- Align UTC timestamps with Locust history. Keep warm-up and measured intervals
  distinct. Monitoring and profiling introduce overhead, so apply the same
  collection settings to each compared run and record them with the results.

The collector records the existing timing configuration. Enabling database
I/O timing or adding exact application wait instrumentation is a separate
setup decision. Existing samples alone cannot attribute every millisecond
of HTTP latency to a particular resource.
[PostgreSQL monitoring documentation](https://www.postgresql.org/docs/18/monitoring-stats.html)


## Keep separate 100K and 1M databases

Use basalam_loadtest for the existing 1M dataset and basalam_loadtest_100k for
100K. Run these commands from the project root. PostgreSQL prompts for its
password when needed. Create the new database only once; if it already exists,
verify its identity and proceed to migration and counts.

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\createdb.exe' -h 127.0.0.1 -p 5432 -U postgres basalam_loadtest_100k
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest_100k'
$env:LOAD_TEST_DISPOSABLE_DB = 'yes'
& .\.venv\Scripts\python.exe -m alembic upgrade head
& .\.venv\Scripts\python.exe -m load_tests.database seed --database basalam_loadtest_100k --stage 100k --allow-large
& .\.venv\Scripts\python.exe -m load_tests.database counts --database basalam_loadtest_100k
```

This creates 100 shops, 100K products, 1K users/wallets/carts each, 100K
orders/parcels/items/payments each and 101K wallet transactions, followed by
ANALYZE. Budget roughly 1–3 GB of free disk as an unmeasured planning estimate.
Verify the printed counts before benchmarking.

Stop the previous API with Ctrl+C. Start the API against the selected dataset,
using the same port and worker settings for both datasets.

```powershell
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest_100k'
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

In a monitoring terminal, set the same URL, verify counts and collect plans
once per dataset. Pick a fresh folder for each repetition.

```powershell
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest_100k'
$env:LOAD_TEST_DISPOSABLE_DB = 'yes'
& .\.venv\Scripts\python.exe -m load_tests.capture_benchmark plans --database basalam_loadtest_100k --output 'load_tests/reports/investigation-100k/plans'
& .\.venv\Scripts\python.exe -m load_tests.capture_benchmark monitor --database basalam_loadtest_100k --seconds 720 --interval 2 --output 'load_tests/reports/investigation-100k/users-10/repeat-01/metrics'
```

In the load-generator terminal, run the matching experiment.

```powershell
$env:BASE_URL = 'http://127.0.0.1:8001'
$env:LOAD_TEST_REPORT_DIR = 'load_tests/reports/investigation-100k/users-10/repeat-01/locust'
& .\load_tests\.venv\Scripts\python.exe -m load_tests.run --scenario catalog --users 10 --spawn-rate 5 --run-time 8m --warm-up 110s
```

Repeat three times using repeat-01, repeat-02 and repeat-03 in both output
paths. Then use 100 and 400 users with matching folder labels and otherwise
identical settings. Review failures before escalating concurrency.

For the existing 1M dataset, stop the API, change its URL and the monitoring
terminal URL to basalam_loadtest, use --database basalam_loadtest for database
tools, and replace investigation-100k with investigation-1m in report paths.
Verify the existing 1M counts. Read-only experiments can reuse both seeded
databases. Use the reset workflow only when deliberately rebuilding fixtures.


## Performance fixes and repeat testing

Migration 0007_product_browse_index adds a concurrent partial index on published
products in created_at DESC, id DESC order. Apply migrations to the explicitly
selected database before comparing the optimized server. The query retains its
active-shop visibility checks, cursor pagination and response contract.

The API now retains up to 15 pooled connections per worker with zero overflow,
keeping the previous maximum concurrent connection capacity. Configure
BASALAM_DATABASE_POOL_SIZE and BASALAM_DATABASE_MAX_OVERFLOW if deployment
capacity differs. Multiple API workers multiply the connection budget.
Database sessions close after response construction and before network sending.
The required FastAPI minimum is 0.121.1 for this dependency scope.

Restart existing API processes after updating code/configuration. Existing
processes retain their already imported code and pools. Any pre-change backups
and measured optimization reports are local artifacts excluded from Git.
Capture new comparable before/after results rather than assuming a throughput
improvement from the presence of the index or pool changes alone.

Transport failures in load_tests/common.py now retain their exception type and
message. They remain failures in Locust statistics. This helps distinguish
Windows connection resets/aborts from server HTTP errors and timeouts.

## Stop monitoring when the run ends

After setting `$database`, `$sessionRoot`, `BASALAM_DATABASE_URL`, `BASE_URL`
and account/write settings, load the runner from the repository root:

```powershell
. .\load_tests\benchmark.ps1
Invoke-BasalamBenchmark -Scenario anonymous -Users 10 -Repeat 1
```

This replaces the earlier pasted function. Monitoring starts before Locust and
receives a `--stop-file` signal in `finally` as soon as the launcher exits,
including a failed measured run or an aborted warm-up. The collector stops sampling and saves the final
database and I/O snapshots. No fixed monitoring countdown remains; final
queries/export can take a few seconds. Signals are checked every 100 ms between
samples. An in-flight query can delay shutdown; the runner reports a timeout
after 15 seconds rather than forcibly killing the collector or claiming success.
Use a fresh session folder to retry. Existing running functions and monitors
are not upgraded by loading this file.

The PowerShell runner retains the redirected monitor process handle so Windows
PowerShell 5.1 can read its exit code. Missing status is reported separately
from a nonzero collector exit; successful captures are not marked failed just
because a process exit-code property was unavailable.

### Warm-up request failures do not stop measurement

```powershell
. .\load_tests\benchmark.ps1
Invoke-BasalamBenchmark -Scenario anonymous -Users 100 -Repeat 1
```

Warm-up exit code 1 no longer stops the measured run, and no extra switch is
needed. Warm-up failures remain in their separate CSV/HTML reports and JSON
phase status. The final exit code reflects the measured phase, so a failed
warm-up alone does not stop a batch of benchmarks. Other warm-up exit codes
(such as argument errors or interruption) still stop execution. Measured-phase
failures still produce a nonzero result. The former continuation flag remains
accepted for compatibility. Monitoring spans both phases and stops afterward.


## Product variants and reproducible public fixtures

`product-variants --variant all` cycles through:

- `default`, `newest-asc`, `price-asc`, `price-desc`;
- `min-price`, `max-price`, `price-range`;
- `in-stock`, `out-of-stock`, `in-stock-price-asc`, `in-stock-price-desc`;
- `search-common`, `search-selective`, `search-no-match`;
- `category`, `shop`;
- `cursor-newest`, `cursor-price-asc`, `cursor-price-desc`, `cursor-price-deep`.

Cursor cases request pages 1 and 2; deep price pagination requests five pages by default (`--deep-pages 2..10`). Each page gets its own request label. Checks verify page metadata, page length, sort order including ID tie-breaking, price/stock/shop constraints and cursor continuity without duplicate products. The no-match case requires an empty response. Category descendants and text matching remain application behavior; these checks do not independently reconstruct every SQL predicate.

Discovery runs once before warm-up and measurement. It reads up to three newest product pages of 100 plus one oldest page of 100, a flat category list and up to 100 shops. `--discovery-pages 1..10` adjusts the bounded newest-page sample. Both Locust phases reuse the saved manifest; discovery traffic is outside Locust RPS, although resource monitoring may include it. Isolated login/account/order scenarios avoid product discovery.

Each run saves `*_fixtures.json` with product IDs, search terms, price bounds and warnings. Default terms are heuristic: a frequent sampled title word, one sampled full title, and a checked no-match string. `search_probes` records each term's first-page result count and `has_more`, not an exact total match count. A full title can still match multiple products because the API uses substring search. Bounds come from sampled distinct prices. Uniform-price datasets and missing categories generate warnings rather than pretending those cases have realistic selectivity. Missing selected detail/filter fixtures fail preflight; missing cases in an all-variant cycle are recorded as skipped.

This is a bounded working set, not a uniform sample of all one million products. For different locality/selectivity, edit a copy of the public manifest, preserve its version 2 structure and use `--fixtures`. IDs and query values must be valid in the target database. Reusing the same manifest avoids changing the working set between repeats. Its hash and the Python workload hash are recorded in the run metadata. A fixed random seed makes task selection more repeatable, but concurrent scheduling and cache state still vary.

In the configured load-generator terminal, with the API already pointing to the chosen disposable database:

```powershell
$locustPython = (Resolve-Path '.\load_tests\.venv\Scripts\python.exe').Path
$env:BASE_URL = 'http://127.0.0.1:8001'
$env:LOAD_TEST_REPORT_DIR = 'load_tests\reports\variants-first-run'
Remove-Item Env:LOAD_TEST_ENABLE_CART_WRITES,Env:LOAD_TEST_ENABLE_CHECKOUT,Env:LOAD_TEST_UNCAPPED_CHECKOUT -ErrorAction SilentlyContinue

& $locustPython -m load_tests.run --scenario product-variants --variant price-asc --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
if ($LASTEXITCODE -ne 0) { throw 'Inspect the failed run before increasing load.' }

# Reuse this run's public inputs for a matching repeat.
$fixturePath = (Get-ChildItem -LiteralPath $env:LOAD_TEST_REPORT_DIR -Filter '*_fixtures.json' | Sort-Object LastWriteTime | Select-Object -Last 1).FullName
$env:LOAD_TEST_REPORT_DIR = 'load_tests\reports\variants-repeat'
& $locustPython -m load_tests.run --scenario product-variants --variant price-asc --fixtures $fixturePath --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
```

Run `product-search` separately to inspect the three search labels; `products` isolates the default page and `product-detail` isolates detail requests. For cursor testing, change only `--variant cursor-price-asc` (or `cursor-price-desc`, `cursor-newest`, `cursor-price-deep`). Preserve settings across 100K and 1M comparisons. Reusing a manifest across different databases requires IDs that refer to equivalent records in both; record dataset-specific manifests when that is not possible.

The stage runner also accepts `--variant` and `--fixtures`. An empty stage cannot run a scenario that requires products or detail IDs. Keep `products` as the identical-request baseline across empty and populated stages. No automatic 10M run is enabled.

With the monitoring helper configured as above, reload it to pick up the new parameters. Variants get separate output folder names:

```powershell
. .\load_tests\benchmark.ps1
Invoke-BasalamBenchmark -Scenario product-variants -Variant price-asc -Users 10 -Repeat 1
Invoke-BasalamBenchmark -Scenario product-variants -Variant cursor-price-asc -Users 10 -Repeat 1
# Optional fixed inputs for a subsequent repeat:
Invoke-BasalamBenchmark -Scenario product-variants -Variant price-asc -Fixtures $fixturePath -Users 10 -Repeat 2
```

The helper retains its 8-minute measurement, 120-second warm-up and spawn rate 10. Use `load_tests.run` for short custom runs. Start at 10 users, inspect failures/resources, then progress to 100, 400 and 1000 only when justified; do not launch the whole matrix blindly.

## Journey outcomes and write coverage

`*_journeys.csv` and `*_journeys.json` contain attempted, completed, failed and skipped business journeys, including reasons such as missing addresses, empty fixtures, insufficient funds or checkout caps. These counters do not add synthetic requests to HTTP statistics. A run can have successful HTTP requests while skipping a business operation, so always review this file alongside `_stats.csv`.

Cart journeys add a product, optionally change quantity, verify readback and remove it. Saved-item journeys save, read, transfer to cart, verify, transfer back, verify and clean up. Cleanup is checked with follow-up reads. Checkout validates the receipt/payment amount and preserves the existing caps. Do not mix other users of these accounts into the run.

Any failed journey makes the measured process return nonzero. Enabled writes require at least one completed cart-write journey; enabled checkout requires a completed checkout; `order-detail` requires a completed receipt. A short run that never selected a required task therefore fails coverage. Other optional cases can still be skipped: review every case's completed counters before claiming full coverage. Once an account hits its checkout attempt cap, later attempts are explicitly skipped. Warm-up request failures continue to be nonblocking and remain in separate reports.

Read-only scenarios require no write flags. Login needs dedicated credentials but makes no marketplace data changes. Registration permanently adds users, wallets and carts; checkout changes financial/order/stock data. Keep all writes restricted to the explicitly configured disposable API/database and stop other writers during comparable read benchmarks. The HTTP client cannot independently prove the API's database connection.

Developer checks (no HTTP load):

```powershell
& .\load_tests\.venv\Scripts\python.exe -m load_tests.smoke
& .\load_tests\.venv\Scripts\python.exe -m load_tests.journey_smoke
```


## Attribute request latency and compare pool sizes

Opt-in `BASALAM_TIMING_FILE` enables local single-worker request diagnostics. Leave it unset for normal operation. It creates a new JSONL file and refuses to overwrite an existing one. Do not share one output path across multiple API workers. No SQL text, bound values, authorization headers or query strings are recorded.

Each request record contains its request ID, route template, search/default classification, pool queue wait, physical connection-creation time, SQL execute time and total ASGI time through response sending. Pool waiting measures blocking capacity-wait queue gets and excludes new connection creation. It includes the lock/get bookkeeping of those blocking calls and may be near zero when a connection is immediately available. Nonblocking queue lookup overhead remains unattributed. SQL execute time includes the driver/server round trip, but not subsequent ORM row processing; it is not PostgreSQL-only execution time. Pre-ping/reconnection outside pool allocation, row fetching, ORM work, Python processing, scheduling and sending remain in unattributed server time. Do not call that residual pure thread wait. Server completion does not prove a disconnected client received the response.

The queue timer uses SQLAlchemy 2.x internal pool extension points, covered by regression tests. Retest it when upgrading SQLAlchemy. Instrumentation has overhead; compare all configurations with the same instrumentation. Writer I/O is offloaded to a bounded queue and dropped records invalidate attribution. The summarizer checks the final flush sentinel and drop count.

Run from the project root, with the disposable URL set in the shell. This performs read-only load on the existing data; it does not seed, reset, migrate, or change PostgreSQL limits:

```powershell
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest'
& .\.venv\Scripts\python.exe -m load_tests.pool_experiment --database basalam_loadtest --confirm-disposable basalam_loadtest --fixtures 'load_tests/reports/prior-run/fixtures.json'
```

The default comparison is pool/overflow 15/0, 15/15, 30/0 and 30/15, with 1000 users, spawn rate 20, 60s separate warm-up and 180s measurement. Selective search runs first; anonymous runs in reversed configuration order. This takes roughly 35 minutes and may use substantial CPU/RAM. PostgreSQL connection headroom is verified before starting. Use `--pool SIZE OVERFLOW` repeatedly for custom pairs; `--users`, `--spawn-rate`, `--run-time`, and `--warm-up` are configurable. Confirm resources before increasing the defaults.

The runner restarts only its own single-worker API for each case, captures API and Locust process-tree CPU/RSS separately, stops monitoring with the test and cleans up its own process trees. Reports, request timings, API logs and CPU samples go under a fresh `load_tests/reports/pool-experiment-*` folder. CPU core-percent uses 100% for one logical core; host-share divides by the recorded logical CPU count.

After completion:

```powershell
& .\.venv\Scripts\python.exe -m load_tests.pool_summary 'load_tests/reports/pool-experiment-YYYYMMDDTHHMMSSZ'
```

`pool-summary.csv/json` compares pool waiting, SQL time, server time, remaining unattributed time, client HTTP statistics, process CPU and connection creation. `route-timing-summary.csv` separates server route/search classes. Measurement windows come from launcher UTC phase timestamps; crossing-boundary requests and warm-up records are excluded. Percentiles of individual components do not add up to the percentile of total time. The summarizer refuses incomplete captures and existing CSV outputs. Defaults in application configuration and .env remain unchanged by the experiment.


## Compare reusable search statements

The optional API flag `BASALAM_SEARCH_TEMPLATES` changes statement construction only for nonempty product searches. Default `0` keeps the original builder; `1` enables a bounded cache of 128 value-free statement shapes. It is not a response/result cache. Each execution receives a fresh required-parameter dictionary. Filter presence, sorting, stock mode and cursor presence select a shape; search text, IDs, price bounds, cursor values and page size never enter the cache. Restart the API after changing the flag. The flag is read directly from the API process environment, so an entry only in `.env` has no effect; export it in the terminal that starts the API.

Use the same existing disposable database and frozen fixture file in both modes. Keep one API worker, the 15/0 pool, workload, fixture hash, seed, spawn rate and duration fixed. Run the legacy and template modes in both orders across repeats. Existing diagnostics can add overhead: leave `BASALAM_TIMING_FILE` unset in both modes for this throughput comparison.

In the API terminal, select mode `0` first, then repeat with `1` after stopping that API with Ctrl+C:

```powershell
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest'
$env:BASALAM_DATABASE_POOL_SIZE = '15'
$env:BASALAM_DATABASE_MAX_OVERFLOW = '0'
$env:BASALAM_SEARCH_TEMPLATES = '0'
Remove-Item Env:BASALAM_TIMING_FILE -ErrorAction SilentlyContinue
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

In the load-generator terminal, use a unique folder for every mode/workload/repeat. Replace the fixture path with one fixed snapshot from your existing database:

```powershell
$env:BASE_URL = 'http://127.0.0.1:8000'
$fixtures = 'load_tests/reports/YOUR-EXISTING-RUN/fixtures.json'
$env:LOAD_TEST_REPORT_DIR = Join-Path (Get-Location) ('load_tests/reports/template-legacy-selective-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
& .\load_tests\.venv\Scripts\python.exe -m load_tests.run --scenario product-variants --variant search-selective --users 1000 --spawn-rate 20 --run-time 180s --warm-up 60s --random-seed 42 --fixtures $fixtures
```

Repeat with `--scenario anonymous` and omit `--variant search-selective`. Use matching CPU/resource monitoring from this guide in both modes. Each run takes about four minutes and can saturate an API core. The 60s warm-up is separate from the 180s measured phase; the measured Locust process ramps users again. Preserve CSV, HTML, failure details, workload/fixture hashes and process CPU data. Compare endpoint statistics as well as aggregate RPS, p50, p95, p99 and failure percentage. Do not infer endpoint gains solely from Python construction microbenchmarks. No seed, reset, index or migration is needed for this experiment.

To roll back, stop the API with Ctrl+C, set `$env:BASALAM_SEARCH_TEMPLATES = '0'` in its terminal and run the same single-worker startup command again. No database changes are involved. Current evidence supports keeping the option experimental: selective throughput improved locally, while anonymous controls varied and connection failures persisted in both modes. Generated evidence stays in the ignored `load_tests/reports/` directory; it is not included in a fresh clone.

## Marketplace simulation with every API operation

Use this dedicated launcher for the 30-minute test. The existing `--scenario mix` keeps its
usual safety limits and smaller set of journeys. Run the marketplace launcher from the
repository root in **one** PowerShell terminal. It starts its own API, Redis and Locust.

1. Use a disposable, already migrated local PostgreSQL database named `basalam_loadtest`
   with 1,000,000 to 1,000,999 products. Close sessions using it, including any API
   pointed at it. Allow disk space for a second copy, PostgreSQL WAL and reports.
   The database role must be able to clone the source and drop its own copy.
2. Use a Python environment containing this application, Locust and psutil. Provide
   a trusted local Redis server executable that accepts standard Redis CLI options.
   The automatic API worker selector needs to support four workers on this machine.
3. Run a smoke check, then the full simulation.

```powershell
$python = '.\.venv\Scripts\python.exe'
$redis = 'C:\path\to\redis-server.exe'
$env:BASALAM_DATABASE_URL = 'postgresql+psycopg://USERNAME:PASSWORD@127.0.0.1:5432/basalam_loadtest'
uv pip install --python $python -r .\load_tests\requirements.txt psutil
& $python -B -m load_tests.marketplace --confirm-disposable-clone --redis-server $redis --smoke
# Check the smoke report and the clone removal message before running the full test.
& $python -B -m load_tests.marketplace --confirm-disposable-clone --redis-server $redis
```

The launcher creates a random `basalam_market_*` clone, checks its database name and
product count, and provisions fresh shopper and staff accounts. It uses ephemeral
credentials, a private Redis instance on loopback (128 MiB, allkeys-lru), and four API
workers with 15 pooled connections each and zero overflow. It checks for a product list
MISS then HIT before Locust starts. Product page, category and shop TTLs are 10, 60 and
30 seconds respectively. All mutations, including uncapped checkout, use the clone.
Normal exits and caught failures clean up the child processes and the clone. If forcibly
terminated, check for leftover processes and the exact printed clone name before retrying.
Keep logs and fixture data local.

### Traffic model

These are synthetic concurrent users. There is no production traffic trace. The six
five-minute windows target **150, 400, 800, 1,000, 1,200 and 150** users, including
transitions at 10 users per second. The last window measures recovery. Pauses between
actions and API latency determine actual requests per second. The separate smoke test
uses 32 users over 50 seconds, shorter journeys and a 40% checkout probability to
exercise the workflows quickly.

- One staff user manages new operators and categories. One merchant registers shops,
  publishes products and edits both using ETags. One probe checks liveness and readiness.
- Of the remaining users, about 62% browse anonymously with occasional signup and
  38% log in as buyers. Browsing includes product lists and details, price sorting,
  stock filters, varied search terms, pagination, categories and shops. Visitors wait
  2-8 seconds between tasks.
- A buyer session contains 6-14 decisions, with 2-7 second pauses. About 75% of decisions
  are browsing. Other choices exercise profiles, addresses, wallet, transactions, orders,
  saved items, cart edits and transfers. Each session has a 2% chance of checkout at the
  end. This is a share of buyer sessions, not of requests or all visitors.
- Buyer setup, verification and cleanup requests count toward the measured load.
  The fixture sample and frequently purchased products are deliberately limited.
  Do not extrapolate these results directly to production traffic or unique visitors.

### Reading a run

Look under `load_tests/reports/marketplace-1m-<timestamp>/` (or `smoke-1m-<timestamp>/`).
Use `report.md` for the summary, `stages.csv` for each window and `operation-coverage.csv`
for successful and failed counts by OpenAPI method and path. Sampled user counts show if
a target was reached. The windows include ramps and request latencies include failures.
Stage percentiles use nearest-rank millisecond samples. Locust HTML groups latencies into
coarser buckets. Cache hit rate is HIT / (HIT + MISS) for GET responses with status
200 or 304. Bypassed requests are counted separately.

Check `locust.html`, `locust_failures.csv`, `locust_journeys.json` and `orders.json`
even if Locust exits with code 1. Request errors or failed journeys can produce that exit
code after the full duration. A selected session can be interrupted before checkout.
The paid count is verified in PostgreSQL before clone removal. Regenerate the summary
offline from the printed report folder with the following command.

```powershell
& $python -B -m load_tests.marketplace_report '.\load_tests\reports\marketplace-1m-<timestamp>'
```
