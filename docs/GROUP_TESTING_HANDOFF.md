# AuctionLab test results and reproduction

This handoff covers the Windows measurements from November 30 and December 1,
2026. The report evidence contains **128 measured trials across 15 suites**.
The final functional regression passed 72 checks in each of the three API
delivery modes. Chromium passed the two-session flow on both stacks. The
[implementation log](IMPLEMENTATION_STATUS.md) records the full checklist,
including development runs and optional follow-ups.

## Open the original results

To write the report from the saved evidence, start with the
[report analysis guide](REPORT_ANALYSIS.md). The analysis-ready ZIP includes
the image build files, the indexed raw data, and the guide. You can generate
the figures from the extracted ZIP without a repository checkout.

1. Pull the group repository with the completed test code. Commit
   `2d52ff5` contains the final test implementation and evidence pointers.
2. Open the shared `auctionlab-group-handoff.zip` and read its
   `START-HERE.txt`. From the ZIP, copy `results/reports/` into the same
   relative location in your checkout. That restores the local links in the
   documentation. The result files are Git-ignored and travel with the ZIP.
3. Start with
   `results/reports/windows-final-regression-20261201-225212-63f605af/evidence_index.csv`.
   Each row identifies a selected trial, its source revision, raw manifest,
   metrics, and report. Open `reports/report.md` in each suite. The leaderboard
   has `report.md` at the suite root. Filenames and run IDs are stable inside
   the supplied ZIP.

The original ZIP includes a patch relative to base commit
`66942af74819594723024389325fdf0831630069` and separate
`untracked-source/` files. Use those only if reviewing the pre-commit snapshot
on a fresh checkout of that base. Apply the patch with `git apply --check`
followed by `git apply`, then copy the untracked files into their corresponding
paths. For a historical trial, the run's own manifest and archived source
identify the code and settings used at the time.

## What we measured

| Test | Result to use in the report |
| --- | --- |
| Correctness under concurrency | Real-container tests checked simultaneous offers, increasing accepted prices, one acceptance per retry, winner correctness, and bids racing a close. PostgreSQL rechecks database time after waiting on an auction row lock. |
| One hot auction | In the 250-bidder repeats, the hybrid measured 179 ms bid p95 and 24.3 accepted bids/s. PostgreSQL measured 533 ms and 8.5 accepted bids/s. |
| 1,000 auctions | At 250 bidders, the hybrid measured 209 ms bid p95 and 640 accepted bids/s. PostgreSQL measured 262 ms and 431 accepted bids/s. The hybrid's late SQL backlog was roughly 7,000–7,400 bids. At 1,000 bidders, PostgreSQL had lower p95 in the single paired screen and the hybrid accepted more bids/s. |
| Watcher fan-out | At 1,000 watchers, median trial delivery p95 was 62.9 ms for Pub/Sub, 163.2 ms for Streams, and 309.6 ms for PostgreSQL polling. Use the original 100- and 500-watcher cases and the corrected fixed-rate 1,000-watcher cases. |
| Ordinary reconnect | Streams and SQL can replay contiguous missed events. Pub/Sub restores current state with a snapshot. The application tests also check that new live events arrive after reconnect. |
| Close spike | All 366 tested auctions closed exactly once with the right winner. All 1,440 post-deadline attempts were rejected. Median deadline-to-watcher p95 for one hot auction was 35.9 ms for Streams and 572.6 ms for SQL polling. |
| Leaderboard | At 300 scheduled bids/s and 160 reads/s, Redis top-10 p95 was 2.12 ms versus 2.64 ms for PostgreSQL. Top-100 p95 was 3.06 versus 3.08 ms. The sorted set took 1.62 MiB of RAM, and the B-tree took 0.79 MiB on disk at 10,000 bids. |
| Persistence performance | Compared all four Redis policies with synchronous PostgreSQL. For example, Redis AOF always had median trial HTTP p99 of 10.5 ms versus 18.6 ms for synchronous PostgreSQL on the tested hot auction. |
| Database process crashes | Both AOF profiles and synchronous PostgreSQL retained all 45 pre-kill acknowledgements in their respective configurations. RDB lost 2 of 63 before the kill command. Redis without persistence lost six acknowledgements overall, all observed after kill was initiated. No duplicate bid records were observed. |
| Archive interruption and sustained capacity | Worker tests verify SQL commit before Stream acknowledgement and safe reclaim on retry. The hybrid archive backlog stayed bounded at 400 offered bids/s and grew at 850 bids/s. All 612,000 acknowledged bids in the sustained suite were verified in SQL. |
| Equal 100,000-bid histories | Settled RAM was 344.0 MiB hybrid versus 236.0 MiB PostgreSQL. Added database volume space was 247.2 versus 196.8 MiB. These resource results come from one full run per stack. |
| PostgreSQL outage with original watcher sockets | Neither stack acknowledged bids during the confirmed outage. The hybrid returned 29 of 29 sampled auction reads and kept all 40 original watcher sockets connected. PostgreSQL returned 0 of 14 reads, and 31 of 40 sockets closed during the outage. Both stacks preserved all acknowledged bids after recovery. |
| Watcher reconnect during the outage | All 120 watchers eventually recovered verified state. Immediate p95 was 195–246 ms for Streams, 237–275 ms for Pub/Sub, and 32.6–39.0 s for SQL polling including the 30-second outage. Delayed Streams and SQL watchers replayed all 121 and 120 missed events respectively. Pub/Sub snapshots covered all 123 missed events without replay. |

Use the four-worker sweep for the main bidding comparison. The early
single-worker tests approached a full generator core. Closed-loop tests
match active bidder counts, and their observed request rates can differ.
Separate bid HTTP p95, accepted bids/s, business rejections, and system
errors. For the outage, compare the verified WebSocket snapshot with the
SQL history and read timing relative to both reconnect eligibility and the
restart request. Browser backoff differs from the benchmark's fixed retry.
Treat process kills as live-host process failures and the tested bidder
levels as comparisons under load. The suite does not establish a hard
capacity ceiling or durability under power loss.

## Recreate the selected benchmark suites

Run from the repository root in **PowerShell with Docker Desktop running
Linux containers**. Start with a clean test checkout of the completed source
and keep the demo and unrelated load tests stopped. Run the commands in
sequence on the same host. Default scripts start disposable Compose
projects with fresh volumes. New filenames, run IDs, and measured timing
will vary. Use a checkout without earlier `results/reports/` folders if you
want the packaging command to select the new runs automatically.

### Bidding under contention and across many auctions

```powershell
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 250,500,750,1000 -Auctions 1 -Contention high -Traffic steady -Workers 4 -MatchedBudget -Warmup 4 -Duration 16 -Repetitions 1 -Seed 2026 -Label windows-distributed-hot
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 250,500,750,1000 -Auctions 1000 -Contention low -Traffic steady -Workers 4 -MatchedBudget -Warmup 4 -Duration 16 -Repetitions 1 -Seed 2026 -Label windows-distributed-many
.\scripts\benchmark.ps1 -Preset custom -Clients 250 -Auctions 1 -Contention high -Traffic steady -Workers 4 -MatchedBudget -Warmup 5 -Duration 35 -Repetitions 2 -Seed 2046 -Label windows-distributed-confirm-hot
.\scripts\benchmark.ps1 -Preset custom -Clients 250 -Auctions 1000 -Contention low -Traffic steady -Workers 4 -MatchedBudget -Warmup 5 -Duration 35 -Repetitions 2 -Seed 2046 -Label windows-distributed-confirm-many
```

### Fan-out, close spike, and leaderboard

```powershell
.\scripts\fanout.ps1 -Watchers 100,500 -Rate 5 -Seconds 12 -Repetitions 3 -Label windows-fanout
.\scripts\fanout.ps1 -Watchers 1000 -Rate 5 -Seconds 12 -Repetitions 3 -Label windows-fanout-fixed-rate
.\scripts\deadline-spike.ps1 -Auctions 1,60 -Watchers 120 -BidsPerPhase 120 -Repetitions 3 -Label windows-deadline-spike
.\scripts\leaderboard.ps1 -Auctions 250 -History 40 -Writers 16 -WriteRate 300 -Seconds 15 -Readers 16 -ReadRate 160 -Repetitions 3 -Seed 2026 -Label windows-leaderboard-paced
```

The historical original fan-out invocation also included 1,000 watchers.
The first command above recreates just the 100- and 500-watcher evidence
selected in the index. The current runner includes the corrected pacing
logic for both commands.

### Persistence, process kills, storage, and archive capacity

```powershell
.\scripts\benchmark.ps1 -Preset durability -Clients 50 -Contention high -Repetitions 3 -Warmup 10 -Duration 35 -Seed 2026 -Label windows-durability
$crash = "results/reports/windows-durability-crashes-$(Get-Date -Format yyyyMMdd-HHmmss)"
New-Item -ItemType Directory -Path $crash -ErrorAction Stop | Out-Null
git diff HEAD --binary "--output=$crash/source.patch"
.\scripts\reliability.ps1 -Scenario crashes -Repetitions 3 -Output "$crash/raw"
.\scripts\analyse.ps1 -Results $crash
.\scripts\storage.ps1 -Auctions 1000 -BidsPerAuction 100 -Workers 32 -Label windows-storage-100k
.\scripts\archive-capacity.ps1 -Rates 400,650,850 -Seconds 180 -Auctions 1000 -Workers 64 -RepeatBoundary -Label windows-archive-capacity
```

`-RepeatBoundary` chooses two rates from the screen based on measured archive
growth. The original selection was 650 and 850 bids/s. Check
`boundary_selection.json` on your host before comparing the repeats.

### PostgreSQL outage and watcher recovery

```powershell
.\scripts\archive-outage.ps1 -Engine redis -Rate 400 -Seconds 120 -StopAt 30 -Outage 30 -Auctions 1000 -Watchers 20 -Repetitions 2 -Label windows-archive-outage
.\scripts\archive-outage.ps1 -Engine postgres -Rate 400 -Seconds 120 -StopAt 30 -Outage 30 -Auctions 1000 -Watchers 20 -Repetitions 2 -Label windows-postgres-outage
.\scripts\archive-outage.ps1 -Reconnect -Rate 400 -Seconds 120 -StopAt 30 -Outage 30 -ReconnectDelay 12 -Auctions 1000 -Watchers 20 -Repetitions 2 -Label windows-outage-reconnect
```

The first two commands observe the original sockets. The third runs all
three delivery modes and closes any original sockets still open at the
confirmed outage. Immediate watchers begin retrying then. Delayed watchers
begin 12 seconds after restart is requested to allow a bid gap to form.

## Recreate correctness, browser, and small recovery checks

The regression commands exercise unit, API, concurrency and recovery tests
with real databases. The two browser cases run Chromium through Nginx.
The copy step keeps the per-mode XML before the next invocation replaces it.

```powershell
$ErrorActionPreference = 'Stop'
$regression = "results/reports/windows-final-regression-$(Get-Date -Format yyyyMMdd-HHmmss)"
New-Item -ItemType Directory -Path $regression -ErrorAction Stop | Out-Null
git diff HEAD --binary "--output=$regression/source.patch"
$previousEngine = $env:BIDDING_ENGINE
$previousEvents = $env:EVENT_MODE
try {
    foreach ($config in @('redis:streams', 'redis:pubsub', 'postgres:streams')) {
        $engine, $events = $config.Split(':')
        $env:BIDDING_ENGINE = $engine
        $env:EVENT_MODE = $events
        .\scripts\test.ps1
        Copy-Item -LiteralPath 'test-results/pytest.xml' -Destination "$regression/$engine-$events-pytest.xml"
    }
    foreach ($engine in @('redis', 'postgres')) {
        $env:BIDDING_ENGINE = $engine
        $env:EVENT_MODE = 'streams'
        .\scripts\test.ps1 -Browser
        Copy-Item -LiteralPath 'test-results/browser.xml' -Destination "$regression/$engine-streams-browser.xml"
    }
} finally {
    $env:BIDDING_ENGINE = $previousEngine
    $env:EVENT_MODE = $previousEvents
}
```

The `streams` environment setting is ignored by the PostgreSQL polling
gateway. For lightweight versions of the earlier recovery demonstrations,
run the four standalone scenarios below. These supplement the final
regression and measured outage trials.

```powershell
$recoverySmoke = "results/reports/recovery-smoke-$(Get-Date -Format yyyyMMdd-HHmmss)"
foreach ($scenario in @('viewer','archive','backlog','postgres')) {
    .\scripts\reliability.ps1 -Scenario $scenario -Output "$recoverySmoke/raw"
}
.\scripts\analyse.ps1 -Results $recoverySmoke
```

## Other recorded runs

These commands reproduce the earlier single-worker comparisons and the
smoke configurations. Use their outputs for setup validation and context.
The prior-laptop import is a separate machine's evidence, with commands and
provenance in the [laptop handoff](LAPTOP_HANDOFF.md). The uncompleted
leaderboard pilot, clock-sensitive first close smoke, and interrupted
fan-out run are historical diagnostics. Reproduce those conditions with
their archived source if investigating the harness itself. The commands
below use the corrected checkout.

```powershell
.\scripts\benchmark.ps1 -Preset quick -Label quick-check
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 1000 -Contention high -Repetitions 1 -Warmup 4 -Duration 12 -Label smoke1000
.\scripts\benchmark.ps1 -Preset custom -ClientLevels 10,50,100,250,499,750,1000 -Contention high,low -Repetitions 1 -Warmup 4 -Duration 12 -Label windows-screening
.\scripts\benchmark.ps1 -Preset custom -Clients 250 -Contention high -Repetitions 3 -Warmup 15 -Duration 60 -Label windows-hot-confirmation
.\scripts\benchmark.ps1 -Preset custom -Auctions 1000 -Clients 100 -Warmup 3 -Duration 6 -Repetitions 1 -Label windows-many-auctions-smoke
.\scripts\benchmark.ps1 -Preset custom -Auctions 1000 -ClientLevels 100,250,499,1000 -Warmup 5 -Duration 20 -Repetitions 3 -Label windows-many-auctions
.\scripts\benchmark.ps1 -Preset custom -Clients 60 -Auctions 40 -Contention low -Traffic steady -Workers 4 -MatchedBudget -Warmup 2 -Duration 6 -Repetitions 1 -Label windows-distributed-smoke
.\scripts\fanout.ps1 -Watchers 100 -Rate 5 -Seconds 6 -Label windows-fanout-smoke -Verify
.\scripts\deadline-spike.ps1 -Auctions 1 -Watchers 12 -BidsPerPhase 12 -Repetitions 1 -Label windows-deadline-smoke
.\scripts\storage.ps1 -Auctions 100 -BidsPerAuction 20 -Workers 16 -Label windows-storage-smoke
.\scripts\archive-capacity.ps1 -Rates 100 -Seconds 16 -Auctions 100 -Workers 16 -Label windows-archive-smoke
.\scripts\archive-outage.ps1 -Engine redis -Rate 50 -Seconds 27 -StopAt 6 -Outage 8 -Auctions 100 -Watchers 4 -Repetitions 1 -Label windows-outage-smoke
.\scripts\archive-outage.ps1 -Engine postgres -Rate 50 -Seconds 27 -StopAt 6 -Outage 8 -Auctions 100 -Watchers 4 -Repetitions 1 -Label windows-postgres-outage-smoke
.\scripts\archive-outage.ps1 -Reconnect -Rate 60 -Seconds 27 -StopAt 6 -Outage 7 -ReconnectDelay 5 -Auctions 24 -Watchers 6 -Repetitions 1 -Label windows-outage-reconnect-smoke
.\scripts\leaderboard.ps1 -Auctions 12 -History 10 -Writers 4 -Seconds 3 -Readers 4 -ReadRate 20 -Repetitions 1 -Label windows-leaderboard-smoke
.\scripts\leaderboard.ps1 -Condition with_readers -Repetitions 1 -Label windows-leaderboard-paced-pilot
```

## Interpret the files or rebuild the ZIP

- Start with the suite report and per-run CSV. Follow a run ID to
  `raw/<id>/manifest.json` for engine, persistence, seed, settings, and
  completion status, then to `metrics.json` and that trial's raw samples.
- For bidding, check `arrivals.csv`, `workers.csv`, and
  `latency_histograms.csv`. For a close or outage, check the bid and watcher
  journals. For crash retention, use the acknowledgements observed before the
  kill command as the crash-exposed denominator. For reconnect, read
  `reconnect_watchers.csv`, `reconnect_attempts.json`, and
  `reconnect_sql_history.csv`.
- Rebuild charts and report tables from raw logs with
  `.\scripts\analyse.ps1 -Results results/reports/<suite-folder>`. The
  leaderboard uses its own report generator. Run the command below with your
  leaderboard folder if you need to rebuild that report.

```powershell
$leaderboard = 'results/reports/windows-leaderboard-paced-20261201-161129-2fa55542'
python -c "from pathlib import Path; from benchmarks.report_leaderboard import report; import sys; report(Path(sys.argv[1]) / 'raw')" $leaderboard
```

To assemble an equivalent ZIP after rerunning the tests, use Python 3.10 or
newer from the repository root. The packager validates the measured trial
counts, manifest and metrics paths, five passing XML reports, and ZIP
integrity. Keep the labels shown above. `$regression` is the folder created
by the regression block.

```powershell
python .\scripts\package-handoff.py --regression "$regression" --output results/reports/auctionlab-group-handoff-rebuilt.zip
```

To repackage the **original evidence** after extracting the shared ZIP, use
its exact index. This chooses the historical evidence even when smoke tests
or reruns share similar labels.

```powershell
$original = 'results/reports/windows-final-regression-20261201-225212-63f605af'
python .\scripts\package-handoff.py --regression $original --evidence-index "$original/evidence_index.csv" --output results/reports/auctionlab-group-handoff-repacked.zip
```

Each newly built ZIP includes the analysis image build files, the selected
suite folders, raw and processed results, an evidence index, the JUnit XML,
and a source snapshot. Repacking preserves
the selected measurements. Rerunning produces new measurements on your
host. Both ZIPs belong with the shared evidence alongside GitHub, with the
Markdown and source scripts committed to the repository.
