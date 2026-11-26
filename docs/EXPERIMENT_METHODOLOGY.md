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
.\scripts\analyse.ps1
```

On Linux or macOS, use `bash scripts/research.sh quick`, `bash scripts/research.sh full`, or `bash scripts/research.sh analyse`. The scripts wrap Docker Compose. The equivalent direct invocation for a quick run is:

```text
docker compose build api redis
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build benchmark python -m benchmarks.run_experiments --preset quick
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build analysis
docker compose cp results/processed/. api:/app/results/processed
```

The last command copies finished summaries into a running API for the Results page. The copied summaries persist in the local Compose results volume. The analysis scripts handle the copy when the API is running. Open the exported report and charts on the host for the full plot collection.

The runner accepts `--preset quick`, `full`, `custom`, `persistence`, or `events`. Set `--engine`, `--clients`, `--contention`, `--traffic`, `--event-mode`, `--persistence`, `--repetitions`, `--seed`, `--warmup`, and `--duration` as needed. Use `--list` to inspect trial definitions before starting workloads. The persistence preset covers all four policies at the custom preset defaults of 50 clients, high contention, steady traffic, and three repetitions. The events preset compares Pub/Sub and Streams with the same archival path.

Each trial writes a manifest and measured artifacts under `results/raw/<id>/`. Inspect runtime settings, environment details, status, and errors in the manifest. The analysis service reads completed runs to produce summaries in `results/processed/`, plots in `results/charts/`, and a report in `results/reports/`. Keep quick runs separate from data used for research conclusions. Use an empty raw output directory or filter by manifest when assembling evidence.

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

Use fresh volumes when switching policies to prevent previous RDB or AOF files from influencing results. Verify actual settings with `CONFIG GET` and use Redis `INFO persistence` to inspect snapshot and rewrite state. Running on one host can introduce shared scheduling and caching, especially with Docker Desktop virtualization. HTTP end-to-end latency includes API and authentication costs. SQL event polling and Redis event push use different delivery strategies and affect the interpretation of WebSocket samples. Event timestamps cross process boundaries and assume a common host time base. The lab runs single-instance services and its SIGKILL behavior captures process failure under live host conditions.
