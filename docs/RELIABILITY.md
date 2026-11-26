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
| `full` | Run the viewer, archival, backlog, PostgreSQL outage, and Redis crash scenarios, testing each Redis persistence configuration for process failure. |

Use `--event-mode streams` or `--event-mode pubsub` to isolate viewer behavior, and `--persistence` to select a Redis configuration for a targeted run. Check the manifest and metrics in `results/raw/` and the per-attempt JSONL acknowledgement journal for each Redis crash trial.

## How to read recovery results

In the viewer trial, restoration of the snapshot proves the viewer knows the latest price and sequence. Historical recovery requires evidence that missed sequences were replayed. Pub/Sub sends ephemeral notifications, while the separate retained Stream supports both archival and, in Streams delivery mode, viewer replay.

The worker's ordering creates two crash boundaries. Before commit, PostgreSQL should have no matching accepted bid while Redis has pending work. After commit and before acknowledgement, the matching row should exist and the message should still be pending. Reclaiming the message can redeliver it. The eventual result should contain one record with matching data. Diagnose a backlog by observing both the consumer group's pending entries and unread Stream lag.

The Redis process trial classifies each acknowledgement as recovered from Redis, recovered only from SQL, or missing from both. It also counts stored bids whose acceptance was never observed and checks for duplicate archive records. A bid request can succeed in the service before a client observes its response. That distinction is why the acknowledgement journal records outcomes from the client's perspective and lives outside Redis.

Redis startup health and bidding safety are separate. The server can answer `PING` while an auction's state is missing or bound to a previous process. A SQL archive establishes evidence up to its verified sequence, and the restart can still have discarded an acknowledged tail. The conservative default is to fence affected active auctions via `recovery_required` when full reconstruction cannot be proved. Inspect the worker health, reconciliation warnings, retained Redis history, and SQL archive before deciding how to handle any dataset. Use a fresh auction for later measurements.

SIGKILL tests observe running-host process failures. Host crashes, storage loss, and power loss have different failure boundaries. A database can recover writes from the OS page cache after a process kill even when those writes had not been flushed to permanent storage.
