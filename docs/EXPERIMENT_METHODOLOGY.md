# Experimental methodology

## Questions and hypotheses

1. Does the Redis bidding path increase throughput or reduce engine acknowledgement latency compared with committed PostgreSQL transactions? We expect different bottlenecks under one hot auction and distributed auctions.
2. How do persistent Redis settings affect bid latency, throughput, resource usage, and retained acknowledgements after a process kill? Frequent fsync can raise latency. A process crash can retain page-cache data, so the durability hypothesis requires careful interpretation.
3. How does delivery change when viewers reconnect? We expect a Redis Streams viewer to replay a contiguous retained gap and a Pub/Sub viewer to recover current state from a fresh snapshot.

## Comparison design

| Variable | Core comparison |
| --- | --- |
| Engine | Redis and PostgreSQL |
| Concurrent clients | 10, 50, 100, 250 |
| Contention | One popular auction and 100 independent auctions |
| Traffic | Steady and periodic bursts |
| Repetitions | Three per combination, for 96 measured trials |
| Full timing | 30-second warm-up after target concurrency, followed by 120 seconds measured |
| Quick timing | One short high-contention steady trial per engine |

The runner creates an isolated Compose project and fresh volumes and auctions per trial. It shuffles engine order for each matched condition using the recorded seed. Each client performs a read and then submits an offer based on the returned price and a seeded random choice. Some offers intentionally fall below the minimum. Concurrent reads of the same state produce additional contention-induced rejections. Wallets, real users, and external infrastructure are outside this workload.

The traffic model is closed loop. Users wait between read–bid cycles and a slower engine can reduce observed arrival rates. Burst traffic periodically changes the target between a quarter of the requested peak and the full peak. Use the arrival samples to verify actual active users, transition time, and achieved requests. Fixed seeds stabilize random decisions and starting prices. Concurrent scheduling and network arrival order can still vary.

Both engines share HTTP validation, authentication, pool settings, workload code, starting prices, increments, service topology, and machine settings. The SQL baseline retains normal PostgreSQL durability, including fsync and synchronous commit. In Redis mode, record the cost of the accompanying PostgreSQL service and archival and recovery workers. Record any resource limits or Docker Desktop VM allocation. Sequential trials avoid cross-engine competition. Close resource-intensive unrelated processes during measured runs and note the machine configuration in the report.

## Presets and artifacts

On Windows, run these commands from the repository root in PowerShell.

```powershell
.\scripts\benchmark.ps1 -Preset quick
.\scripts\benchmark.ps1 -Preset full
.\scripts\benchmark.ps1 -Preset custom -Engine redis -Clients 50 -Contention low -Seed 2026
.\scripts\benchmark.ps1 -Preset persistence
.\scripts\benchmark.ps1 -Preset events
```

The PowerShell benchmark wrapper automatically analyzes each invocation into a new
`results/reports/<label>-<timestamp>-<id>/` folder. It contains `raw/`, `processed/`,
`charts/`, `reports/report.md`, and `suite.json`. The suite records host information,
arguments, failures, and the Git revision; `source.patch` preserves tracked local
changes. `untracked-files.txt` identifies additional source files that must be saved
separately if relevant. Docker VM resources and service settings are recorded in
individual manifests. Use `-MachineNotes` for Docker Desktop allocation, power mode,
and other conditions that cannot be inferred reliably. Generated results are ignored
by Git. To regenerate a named suite's report from its raw data, run
`.\scripts\analyse.ps1 -Results results/reports/<suite-folder>` from the repository
root. Add `-P95LimitMs` to reclassify the existing measurements at a different
latency reference. With no arguments, `analyse.ps1` uses the top-level results
directory.

### Windows limit-testing sequence

Start Docker Desktop in Linux container mode. Stop any running demo workload before
measurement. Run the real-database regression suite first, then a short matched
1,000-client smoke test. A successful smoke test is required before treating the
expanded roster as verified on this machine.

```powershell
.\scripts\test.ps1
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 1000 -Contention high -Repetitions 1 -Warmup 4 -Duration 12 -Label smoke1000
```

Screen both workloads with one command (28 sequential trials). These short runs
locate candidate boundaries; they do not establish a sustained capacity limit.
Append `-Plan` to preview arguments without building images or creating results.

```powershell
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 10,50,100,250,499,750,1000 -Contention high,low -Repetitions 1 -Warmup 4 -Duration 12 -Label screening
```

Confirm the observed transition using longer repeated trials. These example levels
bracket the earlier laptop's hot-auction transition; adjust them after screening.

```powershell
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 50,75,100,125,150,200 -Contention high -Repetitions 3 -Warmup 30 -Duration 120 -Label hot-confirmation
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 250,499,750,1000 -Contention low -Repetitions 3 -Warmup 30 -Duration 120 -Label spread-confirmation
```

Each invocation keeps both engines together and previous machines separate. Failed
trials remain in the raw manifests, remaining trials continue, and analysis lists
excluded runs; the wrapper exits with an error if any workload failed. An interruption
may leave a manifest marked `running`; inspect it before reporting. Send the entire
named folder for analysis, including failures. Use `arrivals.csv` to verify target
concurrency and `metrics.json` to check generator CPU and observed duration.
The default 250 ms HTTP p95 threshold is a working reference. Use `-P95LimitMs`
to set the reference for a suite. The report and `processed/threshold_summary.csv`
count steady trials whose HTTP p95 meets the reference, have zero observed system
errors, and reach the target in every recorded arrival sample. The denominator
includes failed or incomplete trials with manifests, so check the count against
the planned repetitions. The report also shows expected rejections, accepted
throughput, p99, and generator CPU per trial.

On Linux or macOS, use `bash scripts/research.sh quick`, `bash scripts/research.sh full`, or `bash scripts/research.sh analyse`. The scripts wrap Docker Compose. The equivalent direct invocation for a quick run is:

```text
docker compose build api redis
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build benchmark python -m benchmarks.run_experiments --preset quick
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build analysis
docker compose cp results/processed/. api:/app/results/processed
```

The last command copies finished summaries into a running API for the Results page. The copied summaries persist in the local Compose results volume. The analysis scripts handle the copy when the API is running. Open the exported report and charts on the host for the full plot collection.

The runner accepts `--preset quick`, `full`, `custom`, `persistence`, or `events`. Set `--engine`, `--clients`, `--contention`, `--traffic`, `--event-mode`, `--persistence`, `--repetitions`, `--seed`, `--warmup`, and `--duration` as needed. Use `--list` to inspect trial definitions before starting workloads. The persistence preset covers all four policies at the custom preset defaults of 50 clients, high contention, steady traffic, and three repetitions. The events preset compares Pub/Sub and Streams with the same archival path.

### Load sweep and stress interpretation

On Windows, the four-process comparison keeps the existing read-then-bid
behavior and runs on one Docker host. The generator partitions the bidder
roster and deterministic request-ID slots across four independent Locust
processes. Every worker starts with the same warm-up and measurement boundary,
and the analyzer combines frequency counts before calculating percentiles.

```powershell
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 250,500,750,1000 -Auctions 1 -Contention high -Traffic steady -Workers 4 -MatchedBudget -Warmup 4 -Duration 16 -Repetitions 1 -Label windows-distributed-hot
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 250,500,750,1000 -Auctions 1000 -Contention low -Traffic steady -Workers 4 -MatchedBudget -Warmup 4 -Duration 16 -Repetitions 1 -Label windows-distributed-many
```

Repeat a selected point by replacing `-ClientLevels` with `-Clients` and
setting the measurement duration and repetition count. The 250-bidder
confirmation used `-Clients 250 -Warmup 5 -Duration 35 -Repetitions 2 -Seed 2046`
for each workload.

Each stack receives a total of 5.5 CPUs and 1,792 MiB, with identical API
and closure allocations and a split data-tier budget in the hybrid. Redis
uses Streams and AOF every second, with SQL archival. PostgreSQL alone uses
synchronous WAL commits. Each trial records per-worker CPU, sampled active
bidders, bid HTTP latency, business rejections, system errors, and accepted
throughput. The 250 ms p95 reference applies to bid HTTP responses for
multi-process runs. The single-process reports retain their overall HTTP
p95 reference.

The archive monitor brackets a SQL row count with the API's cumulative
accepted-bid counters. The resulting intervals estimate how far the API's
acceptance count leads the SQL history at each sample. Compare early, late, and
peak intervals, the sample times, and archive heartbeat age. A brief increase
does not establish the long-run sustainable ingest rate.

Use `--client-levels` to run both engines at a sequence of bidder counts in one suite. Each engine trial starts on fresh Compose volumes. Use the same levels, warm-up, and measurement window for both engines and keep their measured trials sequential.

```bash
bash scripts/research.sh custom --client-levels 10 50 100 250 499 --contention high --repetitions 2 --warmup 4 --duration 12 --output results/reports/stress/raw
bash scripts/research.sh custom --client-levels 250 499 --contention low --repetitions 1 --warmup 4 --duration 12 --output results/reports/stress/raw
bash scripts/research.sh analyse --results results/reports/stress
```

On Windows, pass the same arguments after `benchmark python -m benchmarks.run_experiments` in the direct Compose command above. Replace the analysis service command with `analysis python -m benchmarks.analyse_results --results results/reports/stress`.

These short trials screen for load levels worth retesting. Compare request and accepted-bid throughput with p95/p99 latency, errors, and expected bid rejections. A throughput plateau with increasing latency is evidence of saturation somewhere in the tested stack. Check active bidders against their target, request starts against completions, and CPU for the load generator, API, and database services before attributing a plateau to a database. The runner uses one Locust process and accepts up to 1,000 clients. It seeds max(499, clients) bidders identically for each engine and verifies every requested login before measurement. The demo still defaults to 499 bidders. See the implementation status for the measured Windows sweep. If the generator approaches one core or the sweep ends before throughput levels off, report the highest tested level and the bottleneck evidence available. Confirm any proposed service limit with longer trials near the boundary.

Each trial writes a manifest and measured artifacts under `results/raw/<id>/`. Inspect runtime settings, environment details, status, and errors in the manifest. The analysis service reads completed runs to produce summaries in `results/processed/`, plots in `results/charts/`, and a report in `results/reports/`. Keep quick runs separate from data used for research conclusions. Use an empty raw output directory or filter by manifest when assembling evidence.

## Many active auctions

```powershell
.\scripts\benchmark.ps1 -Preset custom -Auctions 1000 -Clients 100 -Warmup 3 -Duration 6 -Repetitions 1 -Label windows-many-auctions-smoke
.\scripts\benchmark.ps1 -Preset custom -Auctions 1000 -ClientLevels 100,250,499,1000 -Warmup 5 -Duration 20 -Repetitions 3 -Label windows-many-auctions
```

`-Auctions` sets the active catalog size and defaults to the spread workload
when contention is unspecified. Each engine starts from fresh data with the
same seeded prices and bid-selection rules. A catalog check verifies the
fixture before measurement. `auction_coverage.csv` tracks completed reads,
completed bid requests, and accepted bids for each targeted auction. A finite
uniform-random run may leave some of the verified open auctions untouched.

The report includes bid POST p95 and p99, accepted bids per second, per-service
Docker CPU, and Redis archival lag sampled from the archive worker heartbeat in
PostgreSQL. For large catalogs this heartbeat query replaces the dashboard
monitor's full Stream scan. The lag percentile describes the sampled worker
reports, not a percentile over all bids. Inspect sample counts and heartbeat
age in the CSV when interpreting the result. These closed-loop trials match
bidder concurrency and workload rules. The observed offered rates can differ
as response latency changes.

## Storage for equal bid histories

```powershell
.\scripts\storage.ps1 -Auctions 100 -BidsPerAuction 20 -Workers 16 -Label windows-storage-smoke
.\scripts\storage.ps1 -Label windows-storage-100k
```

Each engine starts with 1,000 open, empty auctions in a fresh Compose project.
The full run uses 32 independent HTTP clients, with one client writing each
auction's bids in sequence. Each auction receives 100 ascending offers with
deterministic request IDs and the same starting price and increment. Offer
counts and identities match across engines. Dispatch is closed loop. Redis uses
AOF `everysec` and PostgreSQL uses synchronous WAL.

After 100,000 HTTP acknowledgements, the runner verifies the exact stored count
and waits for an empty Redis archive backlog and pending list. It independently
checks each auction's live bid count and SQL history, including the request ID
digest, sequence and amount. Drain time starts after ingestion and includes the
polling and verification request latency. PostgreSQL alone has no archive stage.

The baseline and settled database volumes are measured after PostgreSQL
checkpoints. Redis AOF is sampled after the pending fsync and rewrite finish.
Allocated PostgreSQL data, retained WAL, and Redis AOF are reported separately.
Generated WAL, from the change in WAL position, measures writes across the run.
Database volume measurements exclude Docker images and container logs. Docker
RAM includes the API and all running stack services, including the hybrid
archive and recovery workers. The baseline and settled values are medians of
three snapshots, and the ingestion peak is the highest sampled stack total.

The suite saves a compressed per-bid journal, archive drain samples, per-auction
checks, RAM samples, disk snapshots, CSV output, and a report.

## Sustained Redis archive capacity

```powershell
.\scripts\archive-capacity.ps1 -Rates 100 -Seconds 16 -Auctions 100 -Workers 16 -Label windows-archive-smoke
.\scripts\archive-capacity.ps1 -RepeatBoundary -Label windows-archive-capacity
```

The full suite schedules 400, 650, and 850 bids/s for 180 seconds per trial
across 1,000 open auctions, with fresh volumes and Redis AOF `everysec` each
time. Each auction's scheduled bids run in order through one HTTP client lane.
Independent lanes can have overlapping requests. The runner journals scheduled
times, send times, acknowledgements, and authoritative event timestamps.
It verifies pacing using p99 send delay of at most 100 ms, maximum delay of
at most 500 ms, and completion within one second of the scheduled window.

A snapshot of the client acknowledgements is compared with each auction's
verified SQL archive prefix about every two seconds. The recorded backlog
counts acknowledged bids still beyond those prefixes. The oldest age uses the
earliest such Redis event timestamp and the SQL sampling clock. SQL snapshots
can include commits that occurred while a sample was in progress. After load,
the runner waits for the full SQL count and empty Redis backlog and pending
lists, then checks request IDs, amounts, and live bid counts for every auction.

The screening classifies backlog as growing when the fitted slope during the
second half exceeds 5% of the offered rate. `-RepeatBoundary` repeats the first
pacing-valid growing rate and the preceding valid rate. If all valid rates fit
one classification, it repeats the closest pair at the applicable edge. The
suite saves the selection, raw bid journals, time series, drain records, and
per-run metrics. The threshold describes this workload and configuration.

## Live leaderboard

Run both engines and all three conditions with one command.

```powershell
.\scripts\leaderboard.ps1 -Label windows-leaderboard
```

Each fresh Compose project starts with 250 auctions and 40 accepted bids per
auction. The runner seeds prices and request IDs, sends bids through the regular
HTTP route, and waits for the seeded history to reach SQL before measuring.
Three matched seeds each exercise 15 seconds at 300 scheduled bids per second
across 16 independent lanes. Conditions are the regular bid path, index maintenance without reads,
and index maintenance with 160 scheduled leaderboard reads per second. Reads
are split evenly between top 10 and top 100. The runner records actual read
starts and dispatch delay.

The benchmark-only endpoint ranks accepted bids across all auctions by integer
amount, request ID, and auction ID in descending order. Redis maintains a
sorted set in the same Lua call as the accepted bid. PostgreSQL uses a B-tree
maintained by its existing transaction on accepted bids. The runner records the
real SQL query plan, verifies the seeded and final rankings, and checks each
concurrent response for ordering, acknowledged history, and in-flight bounds.

Both stacks have total limits of 5.5 CPUs and 1,792 MiB. The shared API and
closure worker receive the same allocations. The hybrid splits the remaining
budget across Redis, PostgreSQL, and the archive and recovery workers.
The Redis sorted set uses in-memory allocation bytes, while the PostgreSQL
B-tree uses on-disk relation bytes. Docker working-set samples for all services
are saved separately at the matched seeded bid count.

Each invocation saves a Markdown comparison, a per-trial CSV, and raw
compressed request and response journals under a unique `results/reports`
folder. The benchmark index and data are removed with each disposable project.

## Concurrent watcher fan-out

```powershell
.\scripts\fanout.ps1 -Watchers 100 -Seconds 6 -Label windows-fanout-smoke -Verify
.\scripts\fanout.ps1 -Watchers 100,500,1000 -Rate 5 -Seconds 12 -Repetitions 3 -Label windows-fanout
```

Each trial creates one auction on a fresh Compose project and opens the requested
watchers before a two-second warm-up. One bidder schedules escalating offers at
the same rate for all modes, including when a prior request still awaits a
response. The two Redis modes use AOF `everysec`. PostgreSQL
uses its existing polling gateway and synchronous WAL. The runner records bid
start delay and actual accepted rate, so a delayed bidder cannot silently be
treated as delivering the target load.

The measurement runs through a two-second drain for accepted bid deliveries.
Each accepted bid should reach each requested watcher once. Missing events,
duplicates, out-of-order events, failed setups, and dropped connections remain
in the output. `-Verify` returns an error for incomplete delivery or a bid start
at least one interval late, and still saves the report. Percentiles measure
database event time to receipt by the synthetic WebSocket client on the same
Docker host. The clients connect directly to the API gateway, so the timing
excludes browser rendering and the production reverse proxy. Docker samples
capture gateway CPU and memory during the bid window.
Reports, per-viewer summaries, bid timings, histograms, and Docker samples are
stored under the unique suite directory in `results/reports/`.

## Last-second auction close

```powershell
.\scripts\deadline-spike.ps1 -Auctions 1 -Watchers 12 -BidsPerPhase 12 -Repetitions 1 -Label windows-deadline-smoke
.\scripts\deadline-spike.ps1 -Label windows-deadline-spike
```

The full suite runs three trials per engine and contention condition. Each trial
uses 120 bidder identities, 120 watchers, and 240 scheduled bid attempts. For
one hot auction all watchers observe the same room. For 60 auctions each room
gets two watchers and two attempts on each side of the deadline. Auctions are
seeded through the configured engine using one database-clock deadline. Bids,
snapshots, histories, and WebSocket observations use the normal application API.
Redis uses Streams with AOF `everysec`. PostgreSQL uses SQL polling and
synchronous WAL. Bid prices and engine order use recorded seeds.

Requests are submitted from 400 to 15 ms before the deadline and from 15 to
400 ms after it. The runner records each actual start and rejects a trial whose
request crosses to the other side of the schedule. The database timestamps
determine whether accepted events met the deadline. The trial verifies exactly
one close event per auction, contiguous and price-increasing accepted history,
matching HTTP receipts, the highest accepted bid as the winner, and consistent
close payloads at the viewers. `bid_too_low` and `auction_closed` are counted as
business-rule outcomes.

Bid HTTP latency, deadline-to-close, close-to-watcher, and deadline-to-watcher
are measured separately. The close event timestamp records the database's
finalization time, while its delivery time includes commit and gateway work.
The end-to-end watcher percentile comes from each watcher's observed wait.
Each suite saves per-bid, per-auction, and per-watcher measurements, both
engines' histories, CSV summaries, and a report under `results/reports/`.

## Measurements and interpretation

- **Request throughput** divides measured request completions by observed duration. Bid throughput uses bid requests as the numerator. Accepted-bid throughput counts only newly accepted bids.
- **Latency percentiles** describe observed distributions. P95 means at least 95% of the observed samples have a latency at or below that value. Compare P50, P95, P99, mean, and maximum, along with counts and per-run variation.
- **Engine acknowledgement latency** is the time around the engine method in the API, including pool wait and engine work. PostgreSQL finishes after commit. Redis finishes after the script response under the configured persistence policy.
- **WebSocket delivery latency** uses a dedicated viewer receive timestamp minus the database event timestamp. It is independent of HTTP response timing and includes delivery and gateway behavior. A viewer observes the first workload auction. When the workload spreads across 100 auctions this samples only that auction's traffic.
- **Rejections and system errors** are separate. A business-rule rejection is an expected result. Report its rate per bid request. Unexpected transport failures and server errors belong in the system error count.
- **Resource and queue measurements** come from Docker stats and system endpoints. Examine database containers, the API, workers, and load-generator CPU together. A saturated generator can cap observed throughput before either database reaches capacity.
- **Failure metrics** use the externally acknowledged bid set as the denominator for loss. Replay recovery divides observed replayed sequences by events deliberately missed during disconnection. Zero denominators leave no measured rate.

Keep raw output and manifests so a graph can be traced to individual trials. State observed effect sizes and variability without inferring an engine ranking in advance.

## Persistence profiles and validity limits

| Policy | Redis server behavior |
| --- | --- |
| `none` | Scheduled RDB and AOF disabled |
| `rdb` | Snapshot after 15 seconds with at least one change, AOF disabled |
| `aof_everysec` | AOF enabled, fsync every second, scheduled RDB disabled |
| `aof_always` | AOF enabled, fsync on every write batch, scheduled RDB disabled |

Use the `durability` preset to run these profiles and the `wal_sync` PostgreSQL
baseline at the same load and seeds. The runner verifies PostgreSQL `fsync=on`
and `synchronous_commit=on`, and records actual Redis settings and persistence
counters before and after each trial. Compare the Redis `aof_always` and
PostgreSQL `wal_sync` rows for the configurations that flush before
acknowledgement. The process-crash procedure and its separate results are in
[Failure and recovery experiments](RELIABILITY.md).

Use fresh volumes when switching policies to prevent previous RDB or AOF files from influencing results. Verify actual settings with `CONFIG GET` and use Redis `INFO persistence` to inspect snapshot and rewrite state. Running on one host can introduce shared scheduling and caching, especially with Docker Desktop virtualization. HTTP end-to-end latency includes API and authentication costs. SQL event polling and Redis event push use different delivery strategies and affect the interpretation of WebSocket samples. Event timestamps cross process boundaries and assume a common host time base. The lab runs single-instance services and its SIGKILL behavior captures process failure under live host conditions.

## Evidence for the report, slides, and recorded demo

Use the same run IDs in the report, slides, and demo narration. Keep the raw trial directories with the submission artifacts so each figure can be traced to a manifest, seed, settings, and measured samples. Start the submission runs with an empty results directory or move previous outputs to a separate archive before running analysis.

| Evidence | Artifact | How to present it |
| --- | --- | --- |
| Engine performance | `results/processed/paired_engine_comparison.csv`, `repetition_summary.csv`, and PNGs in `results/charts/` | Show HTTP p50, p95, and p99 with request and accepted-bid throughput. Include client count, target count, persistence mode, and repetition count in the caption. |
| Correctness | `test-results/pytest.xml` from the real-database test runner, plus the Git revision | Show the contention, deadline, and winner tests alongside the live auction demo. |
| Reconnection and recovery | Reliability trial manifests and metrics under `results/raw/`, plus `results/reports/report.md` | Show replayed events out of missed events and missing bids out of acknowledged bids. Name the failure injected and report duplicates when measured. |
| Resources | `results/processed/resources.csv` | Include the PostgreSQL archive and workers in the hybrid stack’s resource measurements. |

Record the auction room in two browser sessions. Place a bid in one session, show it arriving in the other, and show the final winner after the deadline. Follow with a chart from the same evidence package and explain the workload, measured result, and limitation. For the viewer reconnect experiment, show the replay counts and whether the final snapshot matched in each mode. Keep quick-preset figures labelled as smoke tests.
