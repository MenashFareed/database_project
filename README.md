# AuctionLab

AuctionLab is a local real-time auction platform and graduate database experiment. The same FastAPI contract runs against a Redis Lua engine or a PostgreSQL row-locking engine. React displays live bids and the recorded experiment outputs. Redis and PostgreSQL use independent auction datasets.

```mermaid
flowchart LR
  UI["React browser"] <--> Proxy["Nginx · HTTP and WebSockets"]
  Proxy <--> API["FastAPI"]
  API --> SQL["PostgreSQL · catalog and transactional baseline"]
  API --> Redis["Redis · auction hashes and Streams"]
  Redis --> Archive["Archival worker"]
  Archive --> SQL
```

## Start on Windows

Install Git and Docker Desktop with its WSL 2 backend and Linux containers. Start Docker Desktop, then in PowerShell:

```powershell
git clone -b feature/auctionlab https://github.com/MenashFareed/database_project.git
Set-Location database_project
Copy-Item .env.example .env   # First run only
docker compose up --build -d --wait
```

The branch must be available on the remote to clone it there. With an existing checkout containing the implementation, start from the repository root. Alternatively, run `powershell -ExecutionPolicy Bypass -File scripts/setup.ps1`. On macOS and Linux, run `bash scripts/start.sh`.

| Service | Default URL |
| --- | --- |
| AuctionLab | http://localhost:8080 |
| FastAPI Swagger | http://localhost:8000/docs |
| API readiness | http://localhost:8000/ready |
| Redis Insight (optional) | http://localhost:5540 |

Select `demo_admin` to create auctions. Use `bidder_001` and `bidder_002` in two browser sessions to bid. Local demo login selects a synthetic identity by username and issues a signed bearer token. Any local user with access to the app can select any persona. The token and role checks exercise authenticated request handling in the course project.

The init container applies migrations and inserts 500 synthetic users, 100 catalog items and 8 demo auctions for the current engine. The seed is idempotent and preserves auction state and deadlines on subsequent starts. Create a new auction once the seeded deadlines have passed, or reset the local Compose project using `scripts/reset.ps1` if you intend to discard its data.

## Database and event modes

Set `BIDDING_ENGINE` in `.env` to `redis` or `postgres` and run `docker compose up -d --wait`. New and seeded auctions belong to the selected engine. Existing auctions retain their original engine. Keep an engine running through closure and archival when studying its lifecycle. The PostgreSQL engine always delivers committed SQL events.

For Redis, set `EVENT_MODE` to `streams` for reconnect replay or `pubsub` for current-state synchronization on reconnect. Set `REDIS_PERSISTENCE` to `none`, `rdb`, `aof_everysec` or `aof_always`. Use fresh Compose project volumes between persistence experiments. The database data directories are retained on an ordinary `docker compose down`.

Verify the actual Redis settings with:

```text
docker compose exec redis redis-cli CONFIG GET save appendonly appendfsync
docker compose exec redis redis-cli INFO persistence
```

Start Redis Insight using `docker compose --profile tools up -d redis-insight`. In Redis Insight add a database with host `redis`, port `6379` and no credentials, then inspect `auctions:deadlines`, `auction:<id>`, and its `:events` stream. Database ports stay inside the Compose project.

## Tests

```text
bash scripts/test.sh
bash scripts/test.sh --browser
```

Use `scripts/test.ps1` or `scripts/test.ps1 -Browser` on Windows. The scripts create and remove a fresh test project. If invoking Compose directly, use a separate project name and set `APP_MODE=testing`, `APP_PORT=0`, and `API_PORT=0`. Run the `test` or `browser-test` service with the base and test Compose files. Check [implementation status](docs/IMPLEMENTATION_STATUS.md) for observed test results and known limits.

## Research workflow

Use the [testing checklist](docs/IMPLEMENTATION_STATUS.md#testing-checklist) to find completed runs, remaining tests, and evidence for the report.
The [group testing handoff](docs/GROUP_TESTING_HANDOFF.md) summarizes the results, gives the reproduction commands, and explains how to rebuild the evidence ZIP.
The [report analysis guide](docs/REPORT_ANALYSIS.md) maps each test to its evidence and shows how to regenerate figures from the analysis-ready ZIP.

On Windows, run these commands from the repository root:

```powershell
.\scripts\benchmark.ps1 -Preset quick
.\scripts\benchmark.ps1 -Preset full
.\scripts\reliability.ps1 -Scenario viewer
.\scripts\reliability.ps1 -Scenario full
.\scripts\analyse.ps1
```

The full comparison runs 96 trials. Use the quick preset to validate the pipeline. On macOS and Linux, use `scripts/research.sh quick`, `scripts/research.sh full`, `scripts/research.sh reliability --scenario full`, and `scripts/research.sh analyse`. The runners provision isolated Compose projects for their workloads. Keep the demo stack and unrelated workloads stopped for measured research runs.

See the [experiment methodology](docs/EXPERIMENT_METHODOLOGY.md) for isolated run setup, quick and full benchmark commands, failure scenarios, and plotting. Raw and processed results stay in `results/` on the host. The UI shows an empty research dashboard until processed data is available.

## Read the project

- [Proposal](docs/project-proposal.pdf)
- [Architecture](docs/ARCHITECTURE.md) and [database design](docs/DATABASE_DESIGN.md)
- [Implementation guide](docs/IMPLEMENTATION_GUIDE.md) and [API reference](docs/API_REFERENCE.md)
- [Reliability](docs/RELIABILITY.md), [demonstration walkthrough](docs/DEMO_GUIDE.md), and [troubleshooting](docs/TROUBLESHOOTING.md)

`backend/` contains the API, engines, Lua and workers. `database/` contains schema migrations and seed tools. `frontend/` contains the React app. `infrastructure/` contains Nginx and Redis configs. `tests/`, `benchmarks/`, `results/`, `scripts/` and `docs/` cover verification, experiments, automation and teaching.

To open the optional Locust UI for manual load on the local demo stack, run:

```text
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml --profile load-ui up --build -d locust
```

Open http://localhost:8089. This mode places bids on the demo auctions. Use the isolated benchmark runner for reported measurements. Generated plots and the Markdown report live under `results/charts/` and `results/reports/`.
