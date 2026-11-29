# PostgreSQL size and Locust benchmarks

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

Catalog has task weights 6 product lists, 3 product journeys, 2 category lists, 1 shop list. A product journey makes a list request then reads the first returned product. For a populated catalog this yields approximately 60% product lists, 20% product details, 13% categories and 7% shops. Think time is 2–6 seconds.

Independent products/categories/shops scenarios isolate list endpoints. The product-detail scenario discovers products and reads one detail per journey. Account reads profile, wallet, ledger, addresses, orders, saved items and cart with existing dedicated credentials. Anonymous retains its original browsing/search workload. Registered, shopping, campaign, mix and register remain available. Existing search requests benchmark the current endpoint behavior.

```powershell
& .\load_tests\.venv\Scripts\python.exe -m load_tests.run --scenario products --host http://127.0.0.1:8001 --users 10 --spawn-rate 1 --run-time 2m --warm-up 30s
```

Profiles default to baseline 10/1/2m, normal 50/2/5m, high 100/5/5m and stress 200/10/5m (users/spawn rate/duration). Spike uses a fixed 150 second schedule. Any positive user count is configurable subject to available resources and write safeguards. The stage runner explicitly fixes concurrency and timing across stages.

Warm-up is a separate read run to exercise connections and caches. Its CSV/HTML files have a warmup suffix and are excluded from summary.csv. Measured users reconnect after warm-up. This measures a warm server/database with fresh client sessions. It does not guarantee a steady state.

## Optional writes

Register creates a new random mobile each iteration and separately records POST /users and POST /auth/tokens. It requires the disposable declaration. It permanently grows the database.

Authenticated workloads need TEST_USER_MOBILE/TEST_USER_PASSWORD or LOAD_TEST_ACCOUNTS_FILE, a private JSON array of objects with mobile and password. Cart writes require LOAD_TEST_ENABLE_CART_WRITES=yes and one exclusive dedicated account per virtual user.

Checkout additionally needs LOAD_TEST_ENABLE_CHECKOUT=yes, owned addresses, sufficient stock and wallet funds. Its default caps are one attempt per account and ten accounts. LOAD_TEST_UNCAPPED_CHECKOUT=yes enables cart writes and checkout and removes the caps, still requiring a disposable declaration and dedicated accounts. Use a single Locust process. Writes cannot be used for exact-size stage comparisons. Reset before returning to read comparisons.

## Results and reproduction

Locust writes aggregate and endpoint statistics with request count, mean, median/p50, p95, p99, min/max, RPS and failures. summary.csv includes p50/p95/p99, RPS and failure fraction. Multiply failure fraction by 100 for percentage. Read the same columns per endpoint in *_stats.csv. *_stats_history.csv captures history, *_failures.csv captures failures, *_response_times.csv captures histogram buckets and *_status_codes.csv captures status/network/timeout counts. HTML provides charts. Generated reports and secrets are ignored by Git.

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
