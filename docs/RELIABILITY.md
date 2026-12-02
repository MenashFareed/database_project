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

## PostgreSQL outage under continuous bidding

```powershell
.\scripts\archive-outage.ps1 -Rate 50 -Seconds 27 -StopAt 6 -Outage 8 -Auctions 100 -Watchers 4 -Repetitions 1 -Label windows-outage-smoke
.\scripts\archive-outage.ps1 -Label windows-archive-outage
.\scripts\archive-outage.ps1 -Engine postgres -Label windows-postgres-outage
```

The full experiment repeats a 120-second stream of 400 scheduled HTTP bids/s
over 1,000 active auctions. It stops only the isolated PostgreSQL container
about 30 seconds into the run, holds it stopped for 30 seconds, then restarts
it while the bid schedule continues. Redis, the API, and the connected
WebSocket watchers stay in the same Compose project throughout.

`-Engine postgres` runs the same schedule against the PostgreSQL-only stack
with synchronous WAL and the SQL polling gateway. The watcher harness reports
whether the original sockets survive. PostgreSQL-only verification reads
committed bid history directly.

The compressed request journal records dispatch, HTTP header-send, and
response times. Offline attempts are counted from the confirmed stop until
restart is requested. Attempts lacking a wire timestamp use the dispatch time
and are separately identifiable. The suite also records whether responses were
acknowledged during this window, since some requests sent offline can finish
after restart. Watchers cover 20 evenly distributed auctions in the full runs.
The results retain their heartbeats, events, missed acknowledgements, and socket
failures. An unauthenticated live auction snapshot is probed separately.

The archive monitor leaves SQL measurements blank while PostgreSQL is
unavailable. Recovery catch-up is the third consecutive post-restart sample at
or below the pre-stop peak backlog while bids are still offered. After bidding
ends, the runner verifies that acknowledged IDs, prices, and sequences appear
exactly once in SQL and that each live auction projection matches its stored
history. The report includes any committed bids whose client acknowledgement
was unobserved.

## Watcher reconnect during a PostgreSQL outage

```powershell
.\scripts\archive-outage.ps1 -Reconnect -Label windows-outage-reconnect
```

The matrix covers Redis Streams, Redis Pub/Sub, and PostgreSQL polling.
Each repetition uses the same 120-second schedule at 400 bids/s across
1,000 auctions, a 30-second PostgreSQL outage, and 20 watchers. If original
sockets are still open at the confirmed outage, the harness closes them to
apply a common disconnect condition. Ten watchers try to reconnect immediately.
The other ten begin 12 seconds after restart is requested so the test can
observe missed events and replay while bidding continues. The retry interval
is fixed at 500 ms after an unsuccessful attempt. The browser uses an
increasing retry interval, so measured times describe the benchmark client.

The first recovered snapshot must match the price and leader at its sequence
in verified SQL history and cover bids acknowledged before the reconnect
attempt. The runner records elapsed time from reconnect eligibility, replayed
gap events, valid snapshots that cover events skipped by replay, duplicate or
out-of-order frames, and missed live frames through the end of observation.
Per-watcher cursors, attempt timings and frames, and sampled SQL bid history
are saved with the standard outage data. The PostgreSQL fault is limited to
the disposable Compose trial.

## How to read recovery results

In the viewer trial, restoration of the snapshot proves the viewer knows the latest price and sequence. Historical recovery requires evidence that missed sequences were replayed. Pub/Sub sends ephemeral notifications, while the separate retained Stream supports both archival and, in Streams delivery mode, viewer replay.

The worker's ordering creates two crash boundaries. Before commit, PostgreSQL should have no matching accepted bid while Redis has pending work. After commit and before acknowledgement, the matching row should exist and the message should still be pending. Reclaiming the message can redeliver it. The eventual result should contain one record with matching data. Diagnose a backlog by observing both the consumer group's pending entries and unread Stream lag.

The Redis process trial classifies each acknowledgement as recovered from Redis, recovered only from SQL, or missing from both. It also counts stored bids whose acceptance was never observed and checks for duplicate archive records. A bid request can succeed in the service before a client observes its response. That distinction is why the acknowledgement journal records outcomes from the client's perspective and lives outside Redis.

Redis startup health and bidding safety are separate. The server can answer `PING` while an auction's state is missing or bound to a previous process. A SQL archive establishes evidence up to its verified sequence, and the restart can still have discarded an acknowledged tail. The conservative default is to fence affected active auctions via `recovery_required` when full reconstruction cannot be proved. Inspect the worker health, reconciliation warnings, retained Redis history, and SQL archive before deciding how to handle any dataset. Use a fresh auction for later measurements.

SIGKILL tests observe running-host process failures. Host crashes, storage loss, and power loss have different failure boundaries. A database can recover writes from the OS page cache after a process kill even when those writes had not been flushed to permanent storage.
