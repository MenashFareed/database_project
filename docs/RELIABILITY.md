# Failure and recovery experiments

Run these workloads on Docker from the repository root. On Windows, use `.\scripts\reliability.ps1 -Scenario viewer` for a smoke test or `.\scripts\reliability.ps1 -Scenario full` for the full set. On Linux or macOS, use `bash scripts/research.sh reliability --scenario viewer` or replace `viewer` with `full`.

```text
docker compose build api redis
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build benchmark python -m benchmarks.run_reliability_tests --scenario viewer
```

The runner uses newly named local Compose projects with separate networks and volumes. It checks project and service labels before sending SIGKILL. The Docker socket is available to the research tool container and stays outside the browser-facing services.

| Scenario | Observations |
| --- | --- |
| `viewer` | Establish a cursor, disconnect, accept new bids, reconnect, and record missed, replayed, duplicate, and gapped sequences and current-state correctness. |
| `archive` | Force a worker exit before commit and after commit but before acknowledgement. Compare the pending list and archived rows, restart normal consumption, and wait for the pending entries to drain. |
| `backlog` | Stop archival, accept a fixed set of bids, restart archival, and sample pending, unarchived, and archived counts over time. |
| `postgres` | Stop PostgreSQL, observe the retained Redis archive backlog, start PostgreSQL again, and verify the archive drains. |
| `redis` | Journal externally acknowledged IDs, kill a Redis process while attempts continue, restart with the same isolated persistence volume, and compare Redis history against PostgreSQL. |
| `postgres_crash` | Kill PostgreSQL in a PostgreSQL-only stack during the same journaled bid workload. Verify the recovered bid and event history, projection, and receipt replay, then confirm a new bid is accepted on that auction. |
| `crashes` | Compare the four Redis profiles and synchronous PostgreSQL on fresh projects. Shuffle the five profiles within each repetition. |
| `full` | Run the viewer, archival, backlog, PostgreSQL outage, and database process-crash scenarios. |

Use `--event-mode streams` or `--event-mode pubsub` to isolate viewer behavior, and `--persistence` to select a Redis configuration for a targeted run. Check the manifest, metrics, and per-attempt JSONL acknowledgement journal for each database crash trial.

The Windows commands below run separate performance and crash suites. The
performance suite runs the four Redis policies and PostgreSQL synchronous WAL
for each matched workload seed. The crash suite uses a paced single bidder and
the same attempt sequence across policies. It holds the first ten bids before
the tail starts and verifies a completed Redis snapshot at that point for RDB.
Use a new crash results directory for each invocation.

```powershell
.\scripts\benchmark.ps1 -Preset durability -Clients 50 -Contention high -Repetitions 3 -Warmup 10 -Duration 35 -Label windows-durability
.\scripts\reliability.ps1 -Scenario crashes -Repetitions 3 -Output results/reports/durability-crashes/raw
.\scripts\analyse.ps1 -Results results/reports/durability-crashes
```

`crash.json` records the kill interval, the database readiness probe, the first
accepted bid submitted to the same auction after termination if observed, and
RDB snapshot evidence. Times start before the Docker kill command, so they
include Docker startup and polling. A Redis auction fenced after restart has no
same-auction bid resumption time. The PostgreSQL trial also records the recovered
history before a receipt retry and a new acceptance probe. Viewers and other
failure scenarios use their original workloads.

The loss table reports the acknowledgements observed before the kill command
separately from all acknowledgements. A PostgreSQL auction can accept new bids
after restart, so the overall denominator includes bids that were not exposed
to the crash.

## How to read recovery results

In the viewer trial, restoration of the snapshot proves the viewer knows the latest price and sequence. Historical recovery requires evidence that missed sequences were replayed. Pub/Sub sends ephemeral notifications, while the separate retained Stream supports both archival and, in Streams delivery mode, viewer replay.

The worker's ordering creates two crash boundaries. Before commit, PostgreSQL should have no matching accepted bid while Redis has pending work. After commit and before acknowledgement, the matching row should exist and the message should still be pending. Reclaiming the message can redeliver it. The eventual result should contain one record with matching data. Diagnose a backlog by observing both the consumer group's pending entries and unread Stream lag.

The Redis process trial classifies each acknowledgement as recovered from Redis, recovered only from SQL, or missing from both. It also counts stored bids whose acceptance was never observed and checks for duplicate archive records. A bid request can succeed in the service before a client observes its response. That distinction is why the acknowledgement journal records outcomes from the client's perspective and lives outside Redis.

Redis startup health and bidding safety are separate. The server can answer `PING` while an auction's state is missing or bound to a previous process. A SQL archive establishes evidence up to its verified sequence, and the restart can still have discarded an acknowledged tail. The conservative default is to fence affected active auctions via `recovery_required` when full reconstruction cannot be proved. Inspect the worker health, reconciliation warnings, retained Redis history, and SQL archive before deciding how to handle any dataset. Use a fresh auction for later measurements.

SIGKILL tests observe running-host process failures. Host crashes, storage loss, and power loss have different failure boundaries. A database can recover writes from the OS page cache after a process kill even when those writes had not been flushed to permanent storage.
