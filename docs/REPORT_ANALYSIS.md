# Write the AuctionLab report from the handoff ZIP

The analysis-ready ZIP contains the recorded evidence for 128 trials in 15
suites, five regression XML reports, and the analysis image build files. You
can read the existing reports immediately. Building the image lets you
regenerate charts and tables from the indexed raw files without running the
auction app or accessing either database.

## Regenerate the analysis

Extract the analysis-ready ZIP into a new folder and open a terminal in that
folder, where you can see `START-HERE.txt`, `evidence_index.csv`,
`analysis-bundle/`, and `results/`. Start Docker Desktop in Linux container
mode. The first build downloads the pinned Python image and locked Python
packages. The analysis container runs without network access.

```powershell
docker build -t auctionlab-handoff-analysis ./analysis-bundle
docker run --rm --network none --mount "type=bind,source=$((Get-Location).Path),target=/handoff" auctionlab-handoff-analysis
```

On macOS or Linux, use the same build command and replace the run command with
`docker run --rm --network none --mount "type=bind,source=$PWD,target=/handoff" auctionlab-handoff-analysis`.

Open `analysis-output/README.md` for the regenerated reports and CSVs.
`analysis-output/figures/` has the combined fan-out comparison, the
outage-reconnect timing plot, and both leaderboard read plots. Individual
suite plots are in each suite's `charts/` folder. To keep a second analysis
without replacing the first, append
`--output /handoff/analysis-output-second` to the run command.

The analysis uses the exact run IDs in `evidence_index.csv`. The original
fan-out folder includes superseded 1,000-watcher runs for provenance. The
regenerated original fan-out report selects only the 100- and 500-watcher
runs, and the combined plot uses the corrected 1,000-watcher runs. The
original reports and raw artifacts stay in `results/reports/`. See the
[reproduction guide](GROUP_TESTING_HANDOFF.md#recreate-the-selected-benchmark-suites)
if you need new measurements.

## Evidence and reporting conventions

- The index gives the original suite, run ID, revision, manifest, metrics,
  and report path. Use the raw manifest for workload settings, actual
  persistence mode, and environment. Use the processed CSV to locate a
  statistic, then trace it to the indexed raw run.
- Report **accepted bids/s**, **bid attempts/s**, expected business
  rejections, and unexpected system errors separately. The denominator for
  a business rejection rate is completed bid attempts. A lower acceptance
  rate on a hot auction can reflect bids overtaken by other offers.
- Use each trial's percentile as one observation. If summarizing repeated
  trials, name the statistic, for example “median of the two trial p95s.”
  The regular plots draw group means and individual dots. The combined
  fan-out figure draws medians and shows individual dots. The reconnect
  figure uses a logarithmic y-axis and shows one dot per trial.
- Match engines on workload, concurrency or offered rate, measurement
  duration, and relevant persistence settings. The capped bidding and
  leaderboard stacks used 5.5 CPUs and 1,792 MiB each. The hybrid splits
  its data-tier budgets across additional services. The other suites have
  their own observed settings in the manifests.
- A Redis bid acknowledgement and a synchronous PostgreSQL commit have
  different durability boundaries. For the hybrid, distinguish live Redis
  state, SQL archive completion, and what the client observed.

## What to write for each test

### Bid correctness, browser behavior, and ordinary reconnect

**Design.** Real-container pytest coverage sends identical and varying
concurrent offers, including retries and a bid blocked by a SQL row lock
near the deadline. It checks there is one new acceptance for identical
offers, accepted prices increase in serialization order, request IDs are
scoped to auctions, and a late bid cannot change the winner. The
two-session Chromium test creates an auction, observes accepted and rejected
bids, disconnects and reconnects a viewer, and checks the winning price
through Nginx. The normal reconnect path tests replay when supported and
current-state snapshots in all modes.

**Evidence.** The regression directory contains the three 72-test XML
reports and two one-test browser XML reports. Open the XML and search
for `test_identical_concurrent_offers_have_one_new_acceptance`,
`test_varying_prices_are_monotonic_in_real_serialization_order`,
`test_postgres_bid_blocked_by_row_lock_uses_fresh_database_time`, and
`test_two_browser_sessions_create_bid_reconnect_and_close`. Cite a short
correctness table with the exercised invariants and passing configurations.
These functional checks establish observed behavior under their cases.

### Hot auction and 1,000 auctions

**Design.** Four independent Locust processes run a read-then-bid cycle.
Compare one shared auction and a spread of 1,000 auctions at 250, 500, 750
and 1,000 bidders. Each screen point has one 16-second run per stack.
Each workload also has two 35-second repeats per stack at 250 bidders.
The data measures client concurrency. The closed-loop request rate changes
with response time.

**Evidence and figure.** Use `http_post_p95_ms`,
`http_post_p99_ms`, `accepted_per_second`, `expected_rejection_rate`,
and `system_errors` in `processed/runs.csv`. Confirm target concurrency
with `arrivals.csv` and generator headroom with `workers.csv`. For the
hybrid, use the early and late archive backlog bounds in the same processed
CSV. Show p95 and accepted bids/s versus bidder count with separate hot and
spread panels. Put the 250-bidder repeats in a table separate from the
screen. The hybrid's largest advantage appears on the single hot auction.
Across 1,000 auctions, faster acceptance comes with growing SQL archive
backlog. The 1,000-bidder crossover is one paired observation.

### Watcher fan-out

**Design.** Compare Redis Pub/Sub, Redis Streams, and PostgreSQL polling at
100, 500, and 1,000 simultaneous WebSockets. The bidder schedules five bids
per second for 12 seconds, with three comparable repetitions per mode and
watcher level. Expected deliveries equal accepted bids multiplied by viewers
ready for the window.

**Evidence and figure.** Use `selected_fanout_p95.png` and
`processed/fanout_summary.csv`. Audit pacing with `bids.csv`, volume
with `expected_deliveries` and `unique_deliveries`, and loss or ordering
with the corresponding metrics and `watchers.csv`. Time runs from the
database event timestamp to receipt. PostgreSQL uses this prototype's
150 ms polling gateway. Keep that gateway choice in the figure caption.

### Last-second bids and auction close

**Design.** Compare Redis Streams and PostgreSQL polling with one auction or
60 auctions due together. Offers are scheduled just before and just after
the deadline. Checks use the authoritative database clock, verify the
accepted history, and require exactly one close with the correct winner.

**Evidence and figure.** Use `bids.csv`, `auctions.csv`, `history.json`,
and `watchers.csv`. Counts in `metrics.json` include
`post_deadline_sent_rejected_closed`, `late_accepted`,
`bad_close_count` and `wrong_winners`. The
`deadline_spike_deadline_to_viewer_p95_ms.png` plot shows the user-facing
wait. `deadline_to_close` isolates finalization and `close_to_viewer`
isolates the remaining delivery interval. This test exercised up to
60 simultaneous closes.

### Leaderboard reads and index maintenance

**Design.** Compare Redis's sorted-set ranking with PostgreSQL's B-tree over
the same 10,000-bid fixture. Each engine and seed runs with no index, with
index maintenance only, and with concurrent top-10 and top-100 reads. The
timed window uses 300 scheduled bids/s, with 160 scheduled reads/s in the read
condition. The test checks rankings against the acknowledged history.

**Evidence and figure.** Use the leaderboard `runs.csv` and
`leaderboard_top_10_p95.png` / `leaderboard_top_100_p95.png`. Compare
bid p95 across the three conditions to discuss write cost. The raw
`fixture.jsonl.gz`, `bids.jsonl.gz` and `reads.jsonl.gz` preserve data
for auditing. PostgreSQL indexed runs preserve the query plan. Report
sorted-set RAM and B-tree disk bytes with their separate units. The results
support a modest top-10 advantage and similar top-100 latency at this load.

### Persistence performance and crash recovery

**Design.** The latency suite compares Redis with no persistence, RDB, AOF
every second, and AOF always against synchronous PostgreSQL at the same
50-bidder workload. The separate crash suite kills one isolated database
process per run and journals client responses before, during, and after
the kill. Each configuration has three runs in each suite.

**Evidence and figure.** For cost, use `persistence_p99_ms.png` and the
accepted-throughput table. For safety, use
`pre_kill_acknowledged_loss_rate.png` and pair lost counts with the
`acknowledged_before_kill` denominator from `metrics.json`. Inspect
`acknowledgements.jsonl` and `crash.json` for ambiguous attempts and the
kill boundary. Separate bids recovered from Redis, archive-only recoveries,
duplicates, and lost bids. The process kills leave the host running.
PostgreSQL resumed same-auction bidding in the test. Redis fenced active
auctions when restart changed the run identity.

### Equal history size and resource usage

**Design.** Each stack accepts the same 100,000-bid fixture. The test
checks the stored history, lets the hybrid archive drain, then measures
settled memory and volume growth. It separately samples peak ingestion
memory, WAL and AOF space.

**Evidence and figure.** Use `ram.csv`, `ram_summary.json`,
`baseline_disk.json` and `settled_disk.json`. Build a two-panel figure
or table using `settled_ram_bytes` and `added_total_disk_bytes` from
`processed/runs.csv`. Convert bytes by dividing by 1,048,576 for MiB.
The autogenerated added-settled-RAM plot shows the change from baseline.
The total settled RAM row is a different measure. There is one full
observation per stack at this size.

### Archive interruption and sustained archive load

**Design.** The functional tests interrupt the archive worker before SQL
commit and after commit before Stream acknowledgement. They verify reclaim
and duplicate rejection. The separate paced suite sends 400, 650 and
850 bids/s to 1,000 auctions. It samples how many acknowledged bids lie
beyond the verified SQL prefix, then waits for drain and checks the final
bid history. It repeats the boundary rates selected by backlog growth.

**Evidence and figure.** Cite the archive-worker cases in the regression
XML, then use `archive_capacity_acknowledged_backlog.png` for the load
comparison. Check `pacing_verified`, `backlog_slope_bids_per_second`,
`peak_oldest_unarchived_ms` and `archive_drain_seconds`. Confirm the rate
selection in `boundary_selection.json`. Queue growth at high load
describes lag between live acceptance and SQL archival at that offered load.

### PostgreSQL outage and watcher recovery

**Design.** Two trials per stack stop the isolated PostgreSQL service for
30 seconds during a 120-second schedule of 400 bids/s over 1,000 auctions.
The outage mirror measures bid acknowledgements, snapshot probes, original
sockets, and final SQL reconciliation. The separate reconnect matrix runs
two trials for each delivery mode and follows 20 watcher clients per trial.
Half retry as soon as eligible during the outage. Half wait 12 seconds
after restart is requested to let missed events accumulate.

**Evidence and figure.** For the mirror, use `archive_outage_<run-id>.png`
and `phases.json` to compare acknowledgement and SQL trajectories.
`offline_outcomes.json` and the bid journal distinguish requests sent
offline from acceptances observed offline. Use the sampled auction reads
and original socket counts in an availability table. For the reconnect
matrix, use `immediate_reconnect_p95.png` and
`reconnect_watchers.csv`. The SQL snapshot comparison is backed by
`reconnect_sql_history.csv`; individual attempts and received frames are
in `reconnect_attempts.json`. In the recovery table give p95 with its
starting point, and include replayed events over missed events by mode.
Pub/Sub can restore current price and leader without replaying a missed
event. The browser uses a different retry schedule.

## Assemble the comparison

Use the [architecture audit](ARCHITECTURE.md#bid-path-and-operational-complexity)
to explain the graphs. Organize the results around correctness and
contention, live delivery, closure and ranking, durability and recovery,
then resources. Connect Lua and SQL row locking to the hot-auction
measurements, and connect synchronous WAL and asynchronous archiving to
the recovery and backlog measurements. Close with the tested trade-off:
Redis improves live bidding and spectator access under the observed
conditions, while the archive adds lag, resource use, and recovery work.
Include engine, workload, persistence, repetitions, metric units, and
source run IDs in figure captions or their adjacent evidence tables.
