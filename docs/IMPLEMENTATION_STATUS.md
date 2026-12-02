# Implementation status

## Testing checklist

Use this checklist to choose the next test and this document's dated sections
to find the corresponding observations. A checked item has recorded evidence
for the scope stated. Each linked local run includes its raw inputs or
observations and processed comparison. Generated results are ignored by Git.
The [methodology](EXPERIMENT_METHODOLOGY.md) records the commands and workload
definitions.

### Completed

- [x] **Shared auction behavior.** Verified creation, authentication, bid
  validation, minimum increments, auction-scoped request IDs, idempotent
  retries, closure, and event delivery on real database containers.
  [Engine tests](../tests/integration/test_bidding_engines.py) · [HTTP and WebSocket tests](../tests/integration/test_http_websocket.py)
- [x] **Correctness under contention.** Checked simultaneous identical and
  mixed offers, one acceptance per retry, strictly increasing accepted prices,
  and the final winner. Verified auction isolation and the deadline race with
  a PostgreSQL bid waiting on a row lock. [Concurrency tests](../tests/concurrency/test_bid_contention.py)
- [x] **Hot-item bidding performance.** Screened 10–1,000 bidders and repeated
  250 bidders. The latest four-worker, matched-budget comparison covers 250,
  500, 750, and 1,000 bidders, with two longer trials per stack at 250.
  [Matched sweep](../results/reports/windows-distributed-hot-20261201-175440-efcd059d/reports/report.md) · [Longer repeats](../results/reports/windows-distributed-confirm-hot-20261201-180426-b65af3dd/reports/report.md)
- [x] **Many-auction bidding performance.** Ran the matched four-worker sweep
  across 1,000 auctions and repeated the 250-bidder point. Recorded bid
  latency, acceptance rate, errors, generator CPU, and the hybrid archive
  backlog. [Matched sweep](../results/reports/windows-distributed-many-20261201-175909-8e4df5e4/reports/report.md) · [Longer repeats](../results/reports/windows-distributed-confirm-many-20261201-180801-88bef407/reports/report.md)
- [x] **Live fan-out.** Compared Redis Pub/Sub, Redis Streams, and SQL polling
  at 100, 500, and 1,000 WebSocket watchers. For 1,000 use the corrected
  fixed-rate runs. [Fan-out results](#windows-watcher-fan-out)
- [x] **Ordinary reconnect and replay.** Disconnected viewers while bidding
  continued. Verified Stream replay, Pub/Sub snapshot recovery, and SQL
  replay in functional and smoke checks. [Validation log](#validation-log) · [HTTP and WebSocket tests](../tests/integration/test_http_websocket.py)
- [x] **Close timer and last-second bidding.** Flooded bids around the
  deadline on one hot auction and with 60 auctions due together. Checked
  winners, rejected late bids, single closure, and watcher notification delay.
  [Deadline-spike report](../results/reports/windows-deadline-spike-20261201-125200-4042c723/reports/report.md)
- [x] **Top-bids leaderboard.** Compared top-10 and top-100 reads against
  Redis sorted sets and a PostgreSQL B-tree. Verified ranking correctness
  and measured index maintenance, concurrent reads, and index size.
  [Leaderboard report](../results/reports/windows-leaderboard-paced-20261201-161129-2fa55542/report.md)
- [x] **Persistence and process recovery.** Compared Redis RDB, AOF every
  second, AOF always, and no persistence with synchronous PostgreSQL.
  Measured performance and counted retained, missing, and duplicate
  acknowledgements after process kills.
  [Persistence performance](../results/reports/windows-durability-20261130-232250-fb913e43/reports/report.md) · [Process-crash report](../results/reports/windows-durability-crashes-20261130-233739/reports/report.md)
- [x] **Archive interruption and reconciliation.** Tested crashes before SQL
  commit and after commit before Stream acknowledgement. Verified pending
  records were reclaimed, duplicate SQL rows were prevented, and conflicting
  histories were detected. [Recovery tests](../tests/reliability/test_archive_and_recovery.py)
- [x] **Sustained archive load.** Tested 400, 650, and 850 offered bids/s on
  1,000 auctions, measuring backlog growth, age, drain, and verified
  histories. [Archive capacity report](../results/reports/windows-archive-capacity-20261201-143751-37574b66/reports/report.md)
- [x] **PostgreSQL outage mirror.** Ran matched 30-second outages on both
  stacks. Measured bid and read availability, original socket survival,
  bid resumption, and final SQL reconciliation.
  [Hybrid outage](../results/reports/windows-archive-outage-20261201-151439-4b3475f8/reports/report.md) · [PostgreSQL-only outage](../results/reports/windows-postgres-outage-20261201-153800-b873a3ec/reports/report.md)
- [x] **Resources at equal history size.** Compared memory, CPU, and disk
  with the same 100,000 bids on 1,000 auctions. One full run per stack
  provides measured observations at that size.
  [Storage report](../results/reports/windows-storage-100k-20261201-141322-90fa724f/reports/report.md)
- [x] **End-to-end demo flow.** Exercised a multi-session auction in Chromium
  through the production Nginx proxy, including bidding, reconnect, and
  closure. [Browser test](../tests/e2e/test_auctionlab.py)
- [x] **Watcher recovery during a database outage.** Measured time to a
  verified price and leader, replay, and duplicate or missing frames for
  immediate and delayed reconnects across Streams, Pub/Sub, and SQL polling.
  [Reconnect report](../results/reports/windows-outage-reconnect-20261201-223744-cc604046/reports/report.md)
- [x] **Architecture and complexity audit.** Compared the two bid paths,
  operational services, and consistency work, with source counts and links
  to the measured trade-offs. [Architecture audit](ARCHITECTURE.md#bid-path-and-operational-complexity)

- [x] **Final regression and reproduction.** Passed real-database tests
  under Streams, Pub/Sub, and SQL polling and Chromium end-to-end checks
  against both stacks. Verified the run manifests, reports, raw metrics,
  and source revision for 128 trials used as report evidence.
  [Regression records](../results/reports/windows-final-regression-20261201-225212-63f605af/summary.json) · [Evidence index](../results/reports/windows-final-regression-20261201-225212-63f605af/evidence_index.csv)

### Optional extensions

- [ ] Repeat the matched 100,000-bid storage trial if the report needs
  estimates of run-to-run variation.
- [ ] Repeat the 1,000-bidder comparison or test more levels if claiming an
  exact ceiling or a stable winner near the high-load crossover. The existing
  sweep supports a comparison at its tested loads.
- [ ] Exercise the full steady/burst matrix, improve or compare SQL
  `LISTEN/NOTIFY` delivery, or expand the simultaneous-close workload if
  making claims about those specific conditions.
- [ ] Compare sessions and rate limiting if adding the optional sixth
  feature. Host or storage failure, Redis replication, and sharding are
  extensions beyond the process-failure and single-instance tests.

---

| Requirement | Implementation | Verification and limits |
| --- | --- | --- |
| Docker deployment and deterministic data | `docker-compose.yml`, `backend/Dockerfile`, `database/seed.py`, `scripts/setup.ps1` | Verified Compose startup in both engines, migration, and 500 users, 100 catalog items, and eight demo auctions. Reseeding preserves deadlines. Windows script execution requires Windows Docker Desktop. |
| Shared API, demo authentication, catalog and browsing | `backend/app/main.py`, `auth.py`, `schemas.py` | Real database HTTP tests cover authentication, validation, creation, bidding, closure, and replay. Authentication is designed for local synthetic personas. |
| Redis Lua and PostgreSQL transactional engines | `backend/app/engines/`, `backend/app/lua/`, `database/migrations/` | Both passed identical and mixed bidding tests, including 250-way contention, scoped receipts, exact deadline semantics, and a SQL bid waiting across the deadline. See `tests/integration/test_bidding_engines.py` and `tests/concurrency/`. |
| Single closure and final winner | Redis closure Lua, PostgreSQL row-locking closure, `backend/app/workers/closure_worker.py` | Verified automatic closure and rejection after the deadline. A no-bid auction closes without a winner. |
| Live events and reconnection | `backend/app/main.py`, `frontend/src/hooks/useAuctionRoom.ts` | Live API tests passed with PostgreSQL SQL delivery, Redis Streams replay, and Redis Pub/Sub snapshot synchronization. PostgreSQL events use 150 ms committed-history polling, so event-latency comparisons include the gateway implementation. |
| Asynchronous archival and reconciliation | `backend/app/workers/archive_worker.py`, `tests/reliability/test_archive_and_recovery.py` | Verified interruption before and after commit, pending-entry reclamation, and conflicting record quarantine. Stream events and request receipts are kept for the lifetime of a dataset. Use a fresh disposable project to bound experiment storage. |
| Redis durability and restart safety | `infrastructure/redis/`, `backend/app/workers/recovery_worker.py`, `benchmarks/run_reliability_tests.py` | Four Redis startup policies are implemented. Isolated AOF restart verified that active auctions fence on a changed Redis process ID while reconciled closed auctions remain queryable. Durable records alone cannot establish the completeness of externally acknowledged bids. |
| Dashboard, marketplace, room, creation, system monitor, lab, and results | `frontend/src/pages/` | The Results page reads processed data. The browser suite covers a multi-session auction flow, including closure and reconnect. Verified in Chromium against the production Nginx build. |
| Experiment design and reliability runners | `benchmarks/run_experiments.py`, `benchmarks/run_reliability_tests.py`, `docker-compose.benchmark.yml` | The repeated durability preset covers four Redis policies and synchronous PostgreSQL. The separate Windows fan-out and four-worker suites cover the comparisons listed above. The 96-trial full preset remains unexecuted. |
| Analysis, charts, reports, and CI | `benchmarks/analyse_results.py`, `benchmarks/generate_report.py`, `.github/workflows/ci.yml` | Results derive from manifests and measured data. CI defines a real-database test matrix and browser smoke. GitHub Actions execution remains to be verified on the remote. |

## Validation log

- Docker Compose configuration and pinned Redis, PostgreSQL, backend, backend-test and frontend builds exercised on Linux. Redis Insight's HTTP endpoint responded. PostgreSQL bidding stayed functional with the isolated Redis service stopped.
- The Docker test runner passed all 68 checks against PostgreSQL 16.8 and Redis 7.4.2. Five HTTP and WebSocket checks also passed separately with PostgreSQL SQL delivery and Redis Pub/Sub.
- The multi-session Playwright flow passed against the production Nginx proxy using the cloud host's Chromium. The official browser-test image could not be pulled through cloud egress. The later Windows Docker Desktop runs are listed below.
- The quick Locust run completed for both engines with zero unexpected HTTP errors. The viewer smoke replayed all five missed events in Streams and zero in Pub/Sub, with both modes restoring the correct snapshot. Both archival failpoints, backlog drain, a PostgreSQL outage, and Redis SIGKILL under all four policies completed on disposable Compose projects. The PostgreSQL outage trial retained and then archived all 10 accepted bids with zero duplicate inserts.
- Docker analysis processed 14 real smoke runs and generated 14 charts under `results/`. Production Chromium rendered the resulting web charts. Raw outputs and plots are ignored by Git and can be recreated using the research scripts.
- The Cloud Docker builds use the platform CA as a BuildKit secret for HTTPS verification. The application Dockerfiles default to ordinary container trust when the secret is absent.

The interactive Locust browser interface remains unverified. The headless Locust runner was verified in Docker.

## Windows limit-testing preparation (2026-11-30)

- Imported the handoff's 24 completed prior-laptop trials unchanged into ignored
  `results/reports/previous-laptop-handoff/`, with ZIP SHA-256 provenance. These are
  prior-machine observations, not new Windows measurements.
- Extended configurable seeding and the experiment CLI to 1,000 bidders while
  preserving the default 499-bidder demo roster. Manifests record roster size,
  verified logins, and the single generator worker.
- The PowerShell wrapper now accepts client-level sweeps, both contention workloads,
  timing and repetition controls, and automatically analyzes each invocation into
  a unique results folder with source and host metadata. See the methodology for
  smoke, screening, and sustained confirmation commands.
- Compose configuration, Python syntax, isolated roster identity/bounds checks,
  and PowerShell command previews passed. Added roster regression checks to the
  container test suite. On Windows Docker Desktop, all 72 checks passed. Both
  1,000-bidder hot-auction smoke trials verified every login and recorded 1,000
  active clients in all 24 arrival samples per trial, with zero observed HTTP
  errors. The Redis trial used about 91% of one CPU core in the load generator.

## Windows limit testing

- The 28 steady screening trials covered 10, 50, 100, 250, 499, 750, and 1,000
  bidders with one hot auction or 100 auctions. Each measured 12 seconds after
  a four-second warm-up. All trials reached their targets throughout recorded
  arrival samples and had zero bidder HTTP errors in 336,689 completions.
- At the 250 ms HTTP p95 reference, the highest passing screened count was
  250 bidders for Redis with PostgreSQL archival and 100 for PostgreSQL alone
  in both workloads. The single Locust process used roughly 90–94% of one core
  in Redis trials at 250 bidders and above. Four separate system-monitor polls
  timed out, limiting archive observations at high load.
- At 250 bidders on one hot auction, three 60-second trials per engine confirmed
  the latency gap. Redis HTTP p95 was 115.0–118.9 ms and PostgreSQL HTTP p95 was
  282.3–302.9 ms. Median accepted throughput was 31.8 and 12.0 bids/s,
  respectively. All six trials held 250 active bidders in every arrival sample
  and had zero bidder HTTP errors. Redis used 91.3–91.6% of one Locust CPU core.
- The automatically generated suite report includes run IDs, concurrency, p99,
  rejections, accepted bid throughput, and generator CPU. The threshold CSV
  records the reference and counts passing and recorded trials for each steady
  condition. Reanalysis can use a different reference without repeating load.

## Windows durability comparison

- The durability preset completed 15 isolated trials at 50 steady bidders on
  one auction, with 10 seconds of warm-up and 35 seconds measured. It used three
  matched seeds per configuration and had zero bidder HTTP errors across
  333,464 completions. All three RDB trials recorded three snapshots by teardown.
- Redis AOF `always` had a median per-trial HTTP p99 of 10.5 ms and median
  accepted-bid throughput of 173.4/s. Synchronous PostgreSQL measured 18.6 ms
  and 146.3/s. Redis led on both metrics in two of three matched trials. Redis
  AOF `everysec` measured 6.3 ms and 194.9/s at this workload.
- The crash suite completed three process kills per configuration using a paced
  bidder. Both AOF profiles and synchronous PostgreSQL each retained all 45 bids
  acknowledged before the kill commands. RDB lost 2 of 63 pre-command
  acknowledgements and 14 of 76 overall. Redis without persistence lost 6 of 57
  acknowledgements overall, all observed after a kill command was issued. Its
  PostgreSQL archive held the other 51. No duplicate bid records were observed.
- PostgreSQL resumed accepting bids on the same auction 1.26–1.27 seconds after
  kill initiation. Its recovered history, projection, and retry receipts passed
  all checks. Every restarted Redis auction fenced continued bidding. These
  timings and loss outcomes apply to process kills on a running Docker host.

## Windows watcher fan-out

- Three smoke trials and 27 comparable measured trials verified Redis Pub/Sub,
  Redis Streams, and PostgreSQL polling at 100, 500, and 1,000 watchers. The
  measured trials accepted 60 bids each at five scheduled bids per second and
  delivered all 864,000 expected events without duplicates, ordering errors,
  missed deliveries, or dropped connections.
- Median trial HTTP-independent delivery p95 at 1,000 watchers was 62.9 ms for
  Pub/Sub, 163.2 ms for Streams, and 309.6 ms for PostgreSQL polling. The
  corresponding median API CPU samples by trial were 33.2%, 78.3%, and 105.0%
  of one core. Measurements use synthetic clients on the same Docker host.
- The 100- and 500-watcher trials met the pacing target with the initial driver.
  At 1,000 watchers, PostgreSQL HTTP responses made sequential submissions fall
  behind. The final 1,000-watcher comparison repeated all modes with independent
  scheduled submissions and kept every bid start within 5.2 ms of its target.
  Original and interrupted runs remain in their own local suite folders.

## Windows deadline spike

- Both corrected smoke tests and all 12 measured trials passed. The full suite
  checked 2,880 bid attempts, 366 auction closes, and 1,440 watcher results.
  Every auction closed once with the right winner. All 1,440 post-deadline
  submissions were rejected as closed, and no accepted event had a database
  timestamp at or after its auction deadline.
- Median trial deadline-to-watcher p95 was 35.9 ms for Redis Streams and
  572.6 ms for PostgreSQL polling on one hot auction. With 60 auctions due
  together, it was 211.3 ms and 554.9 ms. PostgreSQL returned the hot-auction
  bid requests faster at p95 and p99. Redis returned bid requests faster at
  both percentiles in the 60-auction condition.
- The initial PostgreSQL smoke run saw the Docker wall clock move backward
  ahead of dispatch. The runner now checks wall time again before submission.
  The initial smoke remains saved separately from the corrected suite.

## Windows many-auction load sweep

- Both smoke trials and all 24 measured trials verified 1,000 open auctions.
  The measured runs held 100, 250, 499, or 1,000 bidders for 20 seconds after
  five seconds of warm-up, with three repetitions per engine and level. Every
  measured trial recorded bids against all 1,000 auctions. There were zero
  bidder HTTP errors across 629,053 measured request completions.
- At 250 bidders, median bid HTTP p95 was 135.5 ms for Redis and 234.6 ms for
  PostgreSQL, with 766.3 and 458.7 accepted bids per second, respectively. At
  1,000 bidders, bid p95 rose to 1,193.4 and 1,351.6 ms. The single Locust
  process used about 94–96% of one core in the Redis runs at 250 bidders and
  above, limiting capacity inference.
- All Redis trials recorded four lag readings from the archive worker's SQL
  heartbeat. Median trial p95 ranged from 7.1 to 11.1 seconds across the
  levels. Some heartbeats were stale, so these samples describe observed
  worker lag and do not measure the full per-bid archival distribution.

## Windows equal bid history storage

- Both 2,000-bid smoke tests and both full runs passed. The full runs accepted
  the same 100,000 request IDs and amounts, with 100 bids on each of 1,000
  auctions. The runner verified the live counts and the SQL history digest.
- PostgreSQL used 235.8 MiB sampled peak ingestion RAM, 236.0 MiB settled RAM,
  and 196.8 MiB of added database volume space. The Redis and PostgreSQL stack
  used 301.6 MiB peak ingestion RAM, 344.0 MiB settled RAM, and 247.2 MiB of
  added database volume space. The hybrid's AOF accounted for 45.2 MiB of the
  increase. Each database volume retained 128.0 MiB of additional WAL.
- The hybrid finished HTTP ingestion in 70.5 seconds, with 46,059 bids visible
  in the first post-ingestion SQL count. The archive reached all 100,000 bids
  with no pending records, backlog, or warnings 68.2 seconds after ingestion.
  PostgreSQL alone finished HTTP ingestion in 116.0 seconds. These storage
  observations use one full run per stack on Windows Docker Desktop.

## Windows sustained archive capacity

- The smoke trial passed. Five 180-second trials then held their target offered
  rates on 1,000 open auctions. The suite screened 400, 650, and 850 bids/s and
  repeated 650 and 850 bids/s. All 612,000 acknowledged bids matched the
  PostgreSQL history, and every run drained with zero backlog, pending entries,
  or reconciliation warnings.
- At 400 bids/s, backlog stayed bounded during the trial and drained in 2.5
  seconds. At 650 bids/s, backlog grew by 25–33 bids/s in the second half, on
  either side of the 5% screening cutoff, and drained in 15.7–22.2 seconds.
  At 850 bids/s, it grew by 185–224 bids/s, peaked at 38,201–44,384 bids, and
  drained in 50.7–57.5 seconds. At that rate the oldest pending acknowledged
  bids reached 86.1–99.3 seconds before SQL archival.

## Windows PostgreSQL outage under Redis bidding load

- The smoke test and both full trials completed. Each full trial scheduled
  48,000 bids across 1,000 auctions, with PostgreSQL confirmed stopped for
  30 seconds and approximately 400 wire attempts/s during the outage. Across
  24,002 offline attempts, 22,221 returned HTTP 503 and 1,781 succeeded after
  restart. No bids were acknowledged during the confirmed outage.
- Each trial's 20 watchers received heartbeats during the outage, with no
  offline bid events or connection failures. All 29 sampled offline auction
  reads succeeded. The first post-restart bid acknowledgement took 2.72–2.84
  seconds after restart was requested. Scheduled-to-wire p99 ranged from
  0.42 to 1.18 seconds across the full runs.
- The sampled backlog peaked at 7,045–7,655 bids. Neither trial met the
  three-sample pre-outage backlog criterion before the scheduled load ended.
  Afterward, both archives drained and all 73,541 acknowledged bids appeared
  exactly once in SQL, with all live auction states matching the stored history.

## Windows PostgreSQL-only outage mirror

- The smoke test and both full trials completed with synchronous WAL commits
  and Redis absent. The full trials matched the hybrid's offered schedule of
  400 bids/s for 120 seconds on 1,000 auctions with 20 watchers per trial.
  Across 23,966 attempts sent while PostgreSQL was confirmed stopped, 22,429
  returned HTTP 503 and 1,537 succeeded after restart. Neither stack
  acknowledged a bid while PostgreSQL was stopped.
- PostgreSQL-only served 0 of 14 sampled offline auction reads. All 40
  original watcher sockets closed by the end of the two trials, including
  31 during the confirmed outage. The hybrid served all 29 sampled offline
  reads and kept all 40 sockets connected. The test tracked the original
  sockets without reconnecting them.
- The first bid acknowledgement arrived 3.64–4.95 seconds after restart was
  requested, compared with 2.72–2.84 seconds for the hybrid. The mirror's
  scheduled-to-wire p99 was 2.14–3.01 seconds across full runs. The trials
  shared the same Docker host and ran without per-container CPU or memory
  caps, so the resumption times describe the observed stack behavior.
- SQL contained all 72,926 acknowledged mirror bids exactly once. Final
  prices, leaders, bid counts, and sequences matched the recorded history
  for all 1,000 auctions in each trial.

## Windows live leaderboard comparison

- All 18 paced trials completed with fresh projects and matched total limits
  of 5.5 CPUs and 1,792 MiB. Each seeded 10,000 bids on 250 auctions and sent
  all 4,500 scheduled new bids at 300/s. The six concurrent-read trials also
  started all 14,400 scheduled reads at 160/s. Verification matched the seeded
  rankings across engines, checked concurrent and final ranking results, and
  matched all 261,000 acknowledgements with stored SQL bids. PostgreSQL used
  the ranking B-tree in every indexed trial. Generator CPU stayed below 44%
  of one core and dispatch p99 stayed below 1.5 ms in the paced suite.
- Median top-10 HTTP p95 was 2.12 ms for Redis and 2.64 ms for PostgreSQL.
  Median top-100 p95 was 3.06 and 3.08 ms, respectively. Under concurrent
  reads, median bid HTTP p95 was 3.81 and 5.28 ms. With index maintenance
  alone, median bid p95 stayed close to the no-index baseline in both stacks.
  Both handled the fixed offered rate. The run did not establish capacity.
- At 10,000 bids, the median Redis sorted-set allocation was 1.62 MiB of RAM,
  and the median PostgreSQL B-tree occupied 0.79 MiB on disk. Docker memory
  samples are available separately at the same seeded size.
- The earlier closed-loop pilot hit one full generator core and was
  stopped. Its artifacts remain separate from the paced comparison.

## Windows four-worker bidding comparison

- Both smoke trials and all 24 measured trials completed. The sweep used
  250, 500, 750, and 1,000 bidders on one hot auction or 1,000 open auctions.
  Each stack and workload then repeated the 250-bidder point twice with
  35-second windows. Total limits were 5.5 CPUs and 1,792 MiB per stack,
  and the busiest generator process averaged at most 28.9% of one core.
  All measured concurrency samples met their targets. There were zero
  system errors across 655,139 measured HTTP completions.
- At 250 bidders, median bid HTTP p95/p99 in the 35-second repeats was
  178.8/219.1 ms for the hybrid and 532.7/567.8 ms for PostgreSQL alone on
  one hot auction. Median accepted throughput was 24.3 versus 8.5 bids/s.
  Across 1,000 auctions, median bid p95/p99 was 209.2/238.9 versus
  261.7/300.0 ms, with 640.4 versus 431.2 accepted bids/s.
- The hybrid's SQL archive backlog grew across the 250-bidder many-auction
  repeats, from approximately 2,500–2,700 bids in the first samples to
  7,000–7,400 in the last samples. The hot-auction repeats ended with
  at most three bids in the last sampled backlog interval.
- At 1,000 bidders spread across 1,000 auctions, the sweep's only paired
  observation had a lower bid p95 for PostgreSQL (1,292 vs 1,341 ms) and
  more accepted bids/s for the hybrid (399 vs 333). The 250 ms reference
  compares bid response times within the tested closed-loop workload.
  These trials did not establish a maximum capacity or a long-run
  sustainable archive rate.

## Windows watcher reconnect during a database outage

- Three smoke runs and all six measured trials completed. Each measured
  trial scheduled 48,000 bids on 1,000 open auctions, stopped PostgreSQL
  for 30 seconds, and tracked 10 immediate plus 10 delayed reconnects.
  All 120 watchers recovered a verified price and leader. The six SQL
  history checks accounted for all 222,965 acknowledged bids.
- During the outage, all 20 immediate Redis Streams watchers and all 20
  immediate Pub/Sub watchers recovered. Per-trial p95 from reconnect
  eligibility was 195–246 ms for Streams and 237–275 ms for Pub/Sub.
  All 20 immediate PostgreSQL-only watchers recovered after restart,
  with p95 of 32.6–39.0 seconds including the outage.
- For watchers kept disconnected until 12 seconds after restart was
  requested, Streams replayed 121 of 121 missed bids and SQL polling
  replayed 120 of 120. Pub/Sub restored current price and leader through
  the snapshot while skipping replay of all 123 missed events. No
  duplicate, out-of-order, invalid, or post-snapshot missed bid frames
  were observed.
- The harness used a fixed retry interval and planned disconnects.
  These timings describe recovery of the tested WebSocket client on
  the Docker host. Browser retry behavior uses increasing backoff, and
  scheduled-to-wire p99 varied across trials.

## Windows final local regression

- The real-database suite passed 72 checks in each of three API modes.
  The two-session Chromium flow passed with both Redis Streams and
  PostgreSQL polling through the Nginx proxy.
- The handoff index covers 128 completed trials across 15 suites and
  records each run's manifest, raw metrics, report, workload settings,
  Git base revision, and archived source patch. It uses the corrected
  1,000-watcher fan-out suite. The regression folder preserves the five
  JUnit reports, the current source patch, and local benchmark sources.
  These artifacts were verified in this checkout and remain local.
