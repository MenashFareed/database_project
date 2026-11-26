# Troubleshooting

Run commands from the repository root. Use [Implementation status](IMPLEMENTATION_STATUS.md) for the current verification record.

| Symptom | Diagnostic and next action |
| --- | --- |
| Docker daemon unavailable | Start Docker Desktop, select Linux containers, and run `docker info` and `docker compose version`. On Windows ensure the Docker Desktop WSL 2 backend is healthy if enabled. |
| Startup waits on a dependency | Use `docker compose ps -a` and `docker compose logs --tail=100 init api postgres redis`. The one-shot `init` service normally exits successfully after migrating and seeding. |
| A localhost port is already allocated | Edit the corresponding `APP_PORT`, `API_PORT`, or `INSIGHT_PORT` in `.env`, then rerun `docker compose up -d`. Select URLs that use the updated ports. |
| Init reports an applied migration changed | Preserve existing volumes, inspect the migration revision in Git, and restore the original applied file. Put new schema changes in a subsequent migration. |
| PostgreSQL password mismatch after edit | Existing volumes retain their initial role password. Use the original local password or change the SQL role password through a known authenticated session. Reset disposable datasets only when their contents are no longer needed. |
| Redis Insight cannot connect | Start the `tools` profile and use `redis:6379` inside the Redis Insight connection dialog. Use the configured localhost port to open the Insight UI itself. |
| The seed command leaves old auctions closed | Idempotent seeding keeps accepted history and deadlines. Create a new auction for a demonstration. Benchmark trials provision fresh isolated auctions. |
| Auction is marked `recovery_required` | Inspect `docker compose logs --tail=100 recovery archive` and the system monitor. Check the Redis run ID, Stream sequence, and SQL reconciliation. Use a separate new auction for additional bids while preserving the affected data for analysis. |
| Redis socket connects but an auction room does not update | Check the engine mode and API URL. The browser uses the Nginx common-origin WebSocket route. Check `docker compose logs --tail=100 proxy api` and browser network frames for a snapshot, events, or an interruption. |
| Bid is rejected with `bid_too_low` | Another request may have advanced the price. Refresh the current minimum and submit the new amount under a new request UUID. |
| Bid is rejected with `request_conflict` | The UUID was already used for a different amount or bidder in this auction. Reuse the old UUID for an identical retry or choose a new UUID for a new bid. |
| Archive status shows pending entries | Check Redis and SQL health and inspect worker logs and the Stream's pending group. After restoration, the worker can reclaim idle pending entries. See [Reliability](RELIABILITY.md). |
| Results dashboard is empty | Generate real raw results, run the analysis, then follow the README to expose processed summaries to the API. Inspect raw manifest status for failed trials. |
| Benchmark cannot start a disposable project | Check Docker errors and available disk and memory. The Docker research runner needs the local daemon socket. Confirm the daemon and Compose work in the Docker Desktop Linux context. |
| PowerShell blocks a local script | Run `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1` for the setup invocation, or use the documented Docker Compose commands directly. |

Useful probes for the default local stack

```text
docker compose config --quiet
docker compose exec redis redis-cli PING
docker compose exec redis redis-cli CONFIG GET appendonly appendfsync save
docker compose exec redis redis-cli INFO persistence
docker compose exec postgres pg_isready -U auctionlab -d auctionlab
```

In PowerShell, use `Invoke-RestMethod http://localhost:8000/ready` for API readiness and `Invoke-RestMethod http://localhost:8000/api/system/status` for worker and database status.
