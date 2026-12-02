# AuctionLab benchmark handoff

## Current Windows evidence

Start with the [testing checklist](IMPLEMENTATION_STATUS.md#testing-checklist)
for the measured suites, their raw results, and their reports. The
[methodology](EXPERIMENT_METHODOLOGY.md) and [reliability guide](RELIABILITY.md)
give the commands. Each measured run's manifest records its Git base
revision, delivery and persistence modes, workload settings, and database
versions. Where the checkout included local edits, the corresponding results
folder preserves its source patch and any standalone runner files captured
for that suite. Use the source archived with the specific suite when
reproducing a historical run.

For fan-out, cite the 100- and 500-watcher cases from the
[original Windows suite](../results/reports/windows-fanout-20261130-235147-59fbfc45/reports/report.md)
and the 1,000-watcher cases from the
[corrected fixed-rate suite](../results/reports/windows-fanout-fixed-rate-20261201-000948-d66d94bb/reports/report.md).
Generated result folders are local. Copy the selected folders separately
when transferring the handoff, including their `raw`, processed tables,
plots, and source files. Keep earlier laptop results under their own
machine label.

The [final evidence index](../results/reports/windows-final-regression-20261201-225212-63f605af/evidence_index.csv)
lists the 128 selected Windows trials. The
[regression records](../results/reports/windows-final-regression-20261201-225212-63f605af/summary.json)
identify the final source snapshot and the five local JUnit reports.

## Resume on the other laptop

Run Docker Desktop in Linux container mode. Use one laptop at a time and run the Redis + PostgreSQL and PostgreSQL-only stacks sequentially. The benchmark runner creates fresh Compose projects, starts one engine per trial, and removes the trial volumes afterward. Stop any demo stack before taking measurements.

The source base is `811de4b9266f75531a8cbaa0cf4050954a33bba2` in `https://github.com/MenashFareed/database_project.git`. On the other laptop, clone the repo if needed and check out that revision in a clean checkout. The transfer ZIP includes `runner.patch` for the three local changes to the benchmark CLI, macOS wrapper, and methodology. From the checkout root, run `git apply --check /path/to/runner.patch` and then `git apply /path/to/runner.patch`. If the checkout already has those changes, skip the patch. The benchmark commands use local Compose defaults. If you want to run the demo too, create its local `.env` from `.env.example`.

## Results to carry forward

The transfer ZIP contains the previous laptop’s 24 completed stress trials. Each raw run has a manifest, measurements, and samples. Keep these results under a separate machine label. Use `stress-summary.csv` for the per-level comparison and `processed/runs.csv` for individual results.

| Prior laptop workload | Redis plus PostgreSQL | PostgreSQL only |
| --- | ---: | ---: |
| Highest tested hot-auction level under 250 ms HTTP p95 in both short trials, with zero unexpected errors | 100 bidders | 50 bidders |
| Accepted bids/s at 499 bidders on one hot auction, median of two trials | 3.2 | 2.2 |
| Accepted bids/s at 499 bidders across 100 auctions, one trial each | 251.8 | 165.0 |

The 250 ms threshold was a working reference. At high load the single Locust process used about 93% of one core in the hybrid hot-auction runs. These are short, end-to-end measurements from the previous laptop.

## First runs on the new laptop

Use a fresh output directory. The following run both engines with two matched repetitions per level. Start here to check whether the previous results transfer to the new machine.

```bash
bash scripts/research.sh custom --client-levels 100 250 499 --contention high --repetitions 2 --warmup 4 --duration 12 --output results/reports/laptop2-baseline/raw
bash scripts/research.sh custom --client-levels 250 499 --contention low --repetitions 2 --warmup 4 --duration 12 --output results/reports/laptop2-baseline/raw
bash scripts/research.sh analyse --results results/reports/laptop2-baseline
```

On Windows PowerShell, use the direct Compose entry point. Repeat the benchmark line with `--client-levels 250 499 --contention low` for the spread workload.

```powershell
docker compose build api redis
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build -e "AUCTIONLAB_GIT_COMMIT=$(git rev-parse HEAD)" benchmark python -m benchmarks.run_experiments --preset custom --client-levels 100 250 499 --contention high --repetitions 2 --warmup 4 --duration 12 --output results/reports/laptop2-baseline/raw
docker compose -f docker-compose.yml -f docker-compose.benchmark.yml run --rm --no-deps --build analysis python -m benchmarks.analyse_results --results results/reports/laptop2-baseline
```

For a sustained hot-auction comparison, test 50, 75, 100, 125, 150, and 200 bidders with three repetitions, 30 seconds of warm-up, and 120 seconds measured. Repeat the spread tests at 250 and 499 with the same timing. Record CPU model, OS, Docker Desktop CPU/RAM allocation, power mode, and Locust worker count. Compare engines within this laptop before comparing across machines.

## Original plan to raise the harness to 1000 bidders

This was the rollout plan when the handoff was written. The Windows procedure
and current status are in [the methodology](EXPERIMENT_METHODOLOGY.md) and
[implementation status](IMPLEMENTATION_STATUS.md).

1. Let `database/seed.py` read a validated bidder count, defaulting to 499 for the demo. Seed through `bidder_1000` when requested.
2. Pass the count from the trial through `benchmarks/lab.py` and `docker-compose.yml` to the `init` container before it seeds a fresh database. Seed the same roster for both engines.
3. Raise the validated bound for `--clients` and `--client-levels` in `benchmarks/run_experiments.py`. Record the roster size and verify all logins before the measurement window.
4. Run a matched 1,000-bidder smoke test. Verify the active-client samples reach 1,000, then inspect HTTP p95/p99, completed requests/s, accepted bids/s, and errors. If the single Locust process is near one core, add same-laptop workers with distinct bidder assignments and record their count before quoting capacity.
