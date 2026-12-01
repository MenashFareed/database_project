# Implementation status

Quick measurements verify the research pipeline. The full matrix needs a dedicated run on a consistent machine before drawing conclusions.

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
| Experiment design and reliability runners | `benchmarks/run_experiments.py`, `benchmarks/run_reliability_tests.py`, `docker-compose.benchmark.yml` | The repeated durability preset covers four Redis policies and synchronous PostgreSQL. The 96-trial full preset and repeated delivery-performance preset remain unexecuted. Workload uses closed-loop Locust clients. |
| Analysis, charts, reports, and CI | `benchmarks/analyse_results.py`, `benchmarks/generate_report.py`, `.github/workflows/ci.yml` | Results derive from manifests and measured data. CI defines a real-database test matrix and browser smoke. GitHub Actions execution remains to be verified on the remote. |

## Validation log

- Docker Compose configuration and pinned Redis, PostgreSQL, backend, backend-test and frontend builds exercised on Linux. Redis Insight's HTTP endpoint responded. PostgreSQL bidding stayed functional with the isolated Redis service stopped.
- The Docker test runner passed all 68 checks against PostgreSQL 16.8 and Redis 7.4.2. Five HTTP and WebSocket checks also passed separately with PostgreSQL SQL delivery and Redis Pub/Sub.
- The multi-session Playwright flow passed against the production Nginx proxy using the cloud host's Chromium. The official browser-test image could not be pulled through cloud egress. Windows Docker Desktop and GitHub Actions are unverified.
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
