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
| Experiment design and reliability runners | `benchmarks/run_experiments.py`, `benchmarks/run_reliability_tests.py`, `docker-compose.benchmark.yml` | Quick, full, custom, persistence, and event presets are implemented. The 96-trial full preset and the repeated persistence- and delivery-performance presets were enumerated and remain unexecuted. Workload uses closed-loop Locust clients. |
| Analysis, charts, reports, and CI | `benchmarks/analyse_results.py`, `benchmarks/generate_report.py`, `.github/workflows/ci.yml` | Results derive from manifests and measured data. CI defines a real-database test matrix and browser smoke. GitHub Actions execution remains to be verified on the remote. |

## Validation log

- Docker Compose configuration and pinned Redis, PostgreSQL, backend, backend-test and frontend builds exercised on Linux. Redis Insight's HTTP endpoint responded. PostgreSQL bidding stayed functional with the isolated Redis service stopped.
- The Docker test runner passed all 68 checks against PostgreSQL 16.8 and Redis 7.4.2. Five HTTP and WebSocket checks also passed separately with PostgreSQL SQL delivery and Redis Pub/Sub.
- The multi-session Playwright flow passed against the production Nginx proxy using the cloud host's Chromium. The official browser-test image could not be pulled through cloud egress. Windows Docker Desktop and GitHub Actions are unverified.
- The quick Locust run completed for both engines with zero unexpected HTTP errors. The viewer smoke replayed all five missed events in Streams and zero in Pub/Sub, with both modes restoring the correct snapshot. Both archival failpoints, backlog drain, a PostgreSQL outage, and Redis SIGKILL under all four policies completed on disposable Compose projects. The PostgreSQL outage trial retained and then archived all 10 accepted bids with zero duplicate inserts.
- Docker analysis processed 14 real smoke runs and generated 14 charts under `results/`. Production Chromium rendered the resulting web charts. Raw outputs and plots are ignored by Git and can be recreated using the research scripts.
- The Cloud Docker builds use the platform CA as a BuildKit secret for HTTPS verification. The application Dockerfiles default to ordinary container trust when the secret is absent.

The interactive Locust browser interface remains unverified. The headless Locust runner was verified in Docker.
