"""Generate a readable report with findings tied to completed measured trials."""

from pathlib import Path
from statistics import median


def report(directory, rows, omitted, figures, comparisons, thresholds=None):
    text = [
        "# AuctionLab experimental results", "",
        f"Completed runs: {len(rows)}. Failed or incomplete runs: {len(omitted)}.", "",
    ]
    performance = [row for row in rows if row["experiment"] not in ("fanout", "reliability", "deadline_spike", "storage", "archive_capacity", "archive_outage")]
    if performance:
        text.extend([
            "## Completed runs", "",
            "| Run | Engine | Policy | Workload | Target clients | Peak active | Requests/s | Accepted bids/s | HTTP p95 (ms) | HTTP p99 (ms) | Rejected bids | Errors | Generator CPU (%) |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in performance:
            workload = " / ".join(filter(None, (row.get("contention"), row.get("traffic"))))
            values = [row["id"], row["engine"], row.get("persistence"), workload or row.get("scenario") or row["experiment"]]
            values.extend(row.get(name) for name in (
                "clients", "peak_active_clients", "requests_per_second", "accepted_per_second", "p95_ms", "p99_ms",
                "rejected", "system_errors", "load_generator_cpu_percent_of_one_core",
            ))
            text.append("| " + " | ".join(f"{value:.2f}" if isinstance(value, float) else str(value) if value is not None else "—" for value in values) + " |")
        text.append("")
    elif not rows:
        text.extend(["Run the benchmark suite or a reliability scenario to collect measurements.", ""])
    distributed = [row for row in performance if row.get("load_generator_workers", 1) > 1]
    if distributed:
        text.extend(["## Matched steady bidding with independent Locust workers", "",
                     "Medians summarize completed repetitions. Bid p95 and p99 include accepted bids and expected business rejections. "
                     "The archive bounds bracket cumulative API acceptances with a SQL row count during the measurement window.", "",
                     "| Workload | Bidders | Engine | Runs | Bid p95 ms | Bid p99 ms | Bid attempts/s | Accepted/s | Rejected % | Errors | Hottest worker % | Late archive backlog |",
                     "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
        groups = {}
        for row in distributed:
            groups.setdefault((row["contention"], row["clients"], row["engine"]), []).append(row)
        for (workload, clients, engine), group in sorted(groups.items()):
            fields = ("http_post_p95_ms", "http_post_p99_ms", "bid_requests_per_second", "accepted_per_second", "expected_rejection_rate")
            samples = [[row[field] for row in group if row.get(field) is not None] for field in fields]
            values = [f"{median(points) * (100 if field == 'expected_rejection_rate' else 1):.2f}" if points else "—"
                      for field, points in zip(fields, samples, strict=True)]
            peak_worker = max(row["peak_worker_cpu_percent_of_one_core"] for row in group)
            observations = [row for row in group if row.get("archive_backlog_samples")]
            late = (f"{min(row['archive_backlog_last_lower'] for row in observations):,}–"
                    f"{max(row['archive_backlog_last_upper'] for row in observations):,}" if observations else "—")
            text.append(f"| {workload} | {clients} | {engine} | {len(group)} | "
                        + " | ".join(values)
                        + f" | {sum(row['system_errors'] for row in group)} | {peak_worker:.1f} | {late} |")
        text.extend(["", "[Per-run CSV](../processed/runs.csv)", ""])
    large_catalog = [row for row in performance if row.get("auction_count", 0) > 100]
    if large_catalog:
        text.extend([
            "## Many-auction workload", "",
            "Coverage counts distinct auctions with measured bid responses. Archive lag is sampled from the Redis archival worker's PostgreSQL heartbeat.", "",
            "| Run | Engine | Bidders | Open / targeted | Auctions bid on | Bid p95 (ms) | Bid p99 (ms) | Accepted bids/s | API CPU (%) | PostgreSQL CPU (%) | Redis CPU (%) | Archive CPU (%) | Archive lag p95 (ms) | Lag samples |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in sorted(large_catalog, key=lambda row: (row["clients"], row["engine"], row["repetition"])):
            values = [row["id"], row["engine"], row["clients"], f"{row['verified_open_auctions']} / {row['target_auctions']}"]
            values.extend(row.get(key) for key in ("auctions_bid_on", "http_post_p95_ms", "http_post_p99_ms", "accepted_per_second",
                          "api_mean_cpu_percent", "postgres_mean_cpu_percent", "redis_mean_cpu_percent", "archive_mean_cpu_percent",
                          "sampled_archive_lag_p95_ms", "archive_lag_samples"))
            text.append("| " + " | ".join(f"{value:.2f}" if isinstance(value, float) else str(value) if value is not None else "—" for value in values) + " |")
        text.extend(["", "[Per-run CSV](../processed/runs.csv)", ""])
    fanout = [row for row in rows if row["experiment"] == "fanout"]
    if fanout:
        text.extend([
            "## Live watcher fan-out", "",
            "Delivery latency is measured from the database event timestamp to the viewer's receipt. "
            "Misses are counted against all requested watchers through the two-second drain. "
            "Latency percentiles describe received events.", "",
            "| Run | Mode | Target | Start | End | Accepted bids/s | Max bid start delay (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Missed / expected | Duplicates | Drops | API CPU (%) | API peak MiB |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in sorted(fanout, key=lambda row: (row["watchers"], row["event_mode"], row["repetition"])):
            values = [row.get(key) for key in ("id", "event_mode", "watchers", "watchers_at_start", "watchers_at_end",
                      "accepted_per_second", "max_bid_start_delay_ms", "delivery_p50_ms", "delivery_p95_ms", "delivery_p99_ms")]
            values += [f"{row['missed_deliveries']} / {row['expected_deliveries']}"]
            values += [row.get(key) for key in ("duplicate_deliveries", "dropped_connections", "api_mean_cpu_percent",
                                               "api_peak_memory_mib")]
            text.append("| " + " | ".join(f"{value:.2f}" if isinstance(value, float) else str(value) if value is not None else "—" for value in values) + " |")
        text.extend(["", "[Per-run CSV](../processed/runs.csv) · [Repetition summary](../processed/fanout_summary.csv)", ""])
    spikes = [row for row in rows if row["experiment"] == "deadline_spike"]
    if spikes:
        text.extend([
            "## Last-second bidding and auction close", "",
            "Deadline-to-close uses the database close-event timestamp. Close-to-watcher includes event delivery. "
            "The deadline-to-watcher percentile measures the full wait per watcher.", "",
            "| Run | Engine | Auctions | Watchers | Accepted | Too low | Closed | Errors | HTTP p95 (ms) | HTTP p99 (ms) | Deadline-to-close p95 (ms) | Close-to-watcher p95 (ms) | Deadline-to-watcher p95 (ms) | Verified |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ])
        for row in sorted(spikes, key=lambda row: (row["auctions"], row["engine"], row["repetition"])):
            values = [row.get(key) for key in ("id", "engine", "auctions", "watchers", "accepted", "bid_too_low",
                      "rejected_closed", "system_errors", "http_latency_p95_ms", "http_latency_p99_ms",
                      "deadline_to_close_p95_ms", "close_to_viewer_p95_ms", "deadline_to_viewer_p95_ms", "verified")]
            text.append("| " + " | ".join(f"{value:.2f}" if isinstance(value, float) else str(value) if value is not None else "—" for value in values) + " |")
        text.extend(["", "[Per-run CSV](../processed/runs.csv) · [Repetition summary](../processed/deadline_spike_summary.csv)", ""])
    storage = [row for row in rows if row["experiment"] == "storage"]
    if storage:
        text.extend([
            "## Equal bid history storage", "",
            "RAM is the sum of sampled Docker memory across the services of each stack. Disk is allocated space in the database volumes. "
            "Baseline and settled measurements follow PostgreSQL checkpoints. The archive drain time includes polling delay.", "",
            "| Engine | Auctions | Verified bids | Ingest (s) | Archive drain (s) | Baseline RAM (MiB) | Peak ingestion RAM (MiB) | Settled RAM (MiB) | Added RAM (MiB) | Added disk (MiB) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in storage:
            drain = row.get("archive_drain_seconds")
            seconds = f"{drain:.2f}" if drain is not None else "—"
            text.append(f"| {row['engine']} | {row['auctions']:,} | {row['accepted']:,} | {row['ingestion_seconds']:.2f} | {seconds} | "
                        + " | ".join(f"{row[key] / 1024**2:.2f}" for key in ("baseline_ram_bytes", "peak_ingestion_ram_bytes",
                                     "settled_ram_bytes", "added_ram_bytes", "added_total_disk_bytes")) + " |")
        text.extend(["", "| Engine | Added PostgreSQL data (MiB) | Added retained WAL (MiB) | Added Redis AOF (MiB) | WAL generated (MiB) |",
                     "|---|---:|---:|---:|---:|"])
        for row in storage:
            text.append("| " + row["engine"] + " | " + " | ".join(f"{row[key] / 1024**2:.2f}" for key in (
                "added_postgres_data_bytes", "added_postgres_wal_bytes", "added_redis_aof_bytes", "postgres_wal_generated_bytes",
            )) + " |")
        text.extend(["", "[Per-run CSV](../processed/runs.csv)", ""])
    capacity = [row for row in rows if row["experiment"] == "archive_capacity"]
    if capacity:
        text.extend([
            "## Sustained archive capacity", "",
            "Backlog counts acknowledged bids beyond each auction's verified SQL prefix. Growth is flagged if the second-half fitted slope exceeds 5% of the target offered rate.", "",
            "| Target bids/s | Run | Offered/s | Accepted/s | Tail SQL bids/s | Backlog growth bids/s | Peak backlog | Oldest unarchived (s) | Drain (s) | Verified bids | Pace met | Growing |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
        ])
        for row in sorted(capacity, key=lambda row: (row["offered_rate"], row["repetition"])):
            text.append(f"| {row['offered_rate']} | {row['id']} | {row['actual_offered_per_second']:.1f} | {row['accepted_per_second']:.1f} | "
                        f"{row['tail_archive_bids_per_second']:.1f} | {row['backlog_slope_bids_per_second']:.1f} | {row['peak_backlog']:,} | "
                        f"{row['peak_oldest_unarchived_ms'] / 1000:.2f} | {row['archive_drain_seconds']:.2f} | {row['accepted']:,} | "
                        f"{row['pacing_verified']} | {row['growing_backlog']} |")
        text.extend(["", "[Per-run CSV](../processed/runs.csv) · [Backlog samples](../processed/archive_capacity_samples.csv)", ""])
    outages = [row for row in rows if row["experiment"] == "archive_outage"]
    if outages:
        text.extend([
            "## PostgreSQL outage under bidding load", "",
            "The offline cohort starts after Docker confirms PostgreSQL stopped and ends when restart is requested. SQL is unobservable during that interval. "
            "Redis archive catch-up requires three consecutive samples at or below the pre-outage peak backlog while offers continue.", "",
            "| Run | Attempts while offline | HTTP 503 | Timeouts | Other failures | Acknowledged while offline | Bid resumption (s) | Peak sampled backlog | Catch-up under load (s) | Verified acknowledgements |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in outages:
            values = [row.get(key) for key in ("id", "offline_attempts", "offline_http_503", "offline_timeouts", "offline_other_failures",
                      "acknowledged_during_offline", "bid_resumed_seconds", "peak_sampled_backlog", "caught_up_while_live_seconds", "acknowledgements_verified")]
            text.append("| " + " | ".join(f"{value:.2f}" if isinstance(value, float) else str(value) if value is not None else "—" for value in values) + " |")
        text.extend(["", "| Run | Offline attempts accepted later | Watchers with offline heartbeats | Offline socket closures | Offline bid frames | Successful offline reads | Watcher misses / duplicates | Scheduled-to-wire p99 (ms) |",
                     "|---|---:|---:|---:|---:|---:|---:|---:|"])
        for row in outages:
            read_count = row.get("offline_snapshot_attempts")
            reads = str(row["offline_snapshot_successes"]) + (f" / {read_count}" if read_count is not None else "")
            text.append(f"| {row['id']} | {row['offline_sent_accepted']} | {row['watchers_with_offline_heartbeat']} | "
                        f"{row.get('watcher_failures_during_offline', '—')} | {row['watcher_offline_bid_events']} | {reads} | "
                        f"{row['watcher_missed_acknowledgements']} / {row['watcher_duplicate_events']} | {row['wire_p99_delay_ms']:.1f} |")
        text.extend(["", "The per-run CSV also records socket failures, unacknowledged SQL rows, and final drain after bidding stops.",
                     "", "[Per-run CSV](../processed/runs.csv)", ""])
        reconnect = [row for row in outages if row.get("reconnect_immediate_watchers")]
        if reconnect:
            text.extend(["## Watcher reconnect after a database outage", "",
                         "Both cohorts disconnect at the confirmed outage if their original sockets are still open. "
                         "Immediate watchers begin retrying then. Delayed watchers first try after their configured restart delay. "
                         "The first verified snapshot must match the SQL price and leader for its sequence and cover bids already "
                         "acknowledged before the reconnect attempt. The gap ends at that snapshot's sequence.", "",
                         "| Mode | Run | Cohort | Verified / watchers | Verified before restart | Snapshot p50 / p95 since eligible (ms) | Gap bids | Replayed | Covered by snapshot only | Duplicate frames | Live misses |",
                         "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"])
            for row in sorted(reconnect, key=lambda r: (r["event_mode"], r["repetition"])):
                for cohort in ("immediate", "delayed"):
                    prefix = f"reconnect_{cohort}_"
                    def value(field):
                        result = row.get(prefix + field)
                        return "—" if result is None else f"{result:.2f}" if isinstance(result, float) else str(result)

                    cells = [row["event_mode"], row["id"], cohort,
                             f"{value('verified')} / {value('watchers')}", value("offline_verified"),
                             f"{value('since_eligible_ms_p50')} / {value('since_eligible_ms_p95')}"]
                    cells.extend(value(field) for field in ("missed_while_disconnected", "replayed", "snapshot_only",
                                                           "duplicates", "live_missed"))
                    text.append("| " + " | ".join(cells) + " |")
            text.extend(["", "Original-socket counters above stop at the planned disconnect. Reconnect metrics, "
                         "failed attempts, invalid frame counts, and snapshot timing relative to restart are in the per-run CSV. "
                         "The raw run folders record attempts, frames, watcher summaries, and the corresponding SQL history.",
                         "", "[Per-run CSV](../processed/runs.csv)", ""])
    if thresholds is not None and not thresholds.empty:
        limit = thresholds.iloc[0].p95_limit_ms
        text.extend([
            "## Steady-load latency threshold", "",
            f"A trial passes at p95 ≤ {limit:g} ms, zero observed system errors, and target concurrency in every recorded arrival sample. "
            "Multi-process trials use bid HTTP p95 and show the busiest worker's average CPU. Other trials use overall HTTP p95. "
            "Counts include failed and incomplete trials with manifests. Generator CPU is reported as a percentage of one core.", "",
            "| Engine | Contention | Target clients | Warm-up (s) | Requested measurement (s) | Trials passed / recorded |",
            "|---|---|---:|---:|---:|---:|",
        ])
        for row in thresholds.sort_values(["contention", "engine", "clients"]).itertuples():
            text.append(
                f"| {row.engine} | {row.contention} | {row.clients} | {row.warmup_seconds:g} | "
                f"{row.measurement_seconds:g} | {row.passes} / {row.recorded_trials} |"
            )
        text.extend(["", "[Threshold summary CSV](../processed/threshold_summary.csv)", ""])
    if not comparisons.empty:
        measured = comparisons[comparisons.experiment != "quick"]
        text.extend(["## Paired engine comparisons", ""])
        if not measured.empty:
            text.extend([
                f"{len(measured)} measured pairs match by suite, workload, client count, repetition, and seed. "
                "The CSV reports the throughput ratios and p95 latency difference for each pair.", "",
            ])
        if (comparisons.experiment == "quick").any():
            text.extend([
                "The paired CSV contains short quick-preset runs for pipeline verification. "
                "Their ratios are too sensitive to startup, scheduling and transient load to support engine conclusions.", "",
            ])
        text.extend(["[Paired engine comparison CSV](../processed/paired_engine_comparison.csv)", ""])
    reliability = [row for row in rows if row["experiment"] == "reliability"]
    if reliability:
        text.extend([
            "## Reliability observations", "",
            "| Run | Scenario | Policy | Replayed / missed | Missing / acknowledged before kill | Missing / acknowledged overall | Duplicate bid records | Duplicate archive rows | Database ready (s) | Same auction accepted again (s) |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ])
        for row in reliability:
            def fraction(numerator, denominator):
                return f"{row[numerator]} / {row[denominator]}" if numerator in row and denominator in row else "—"

            def seconds(field):
                return f"{row[field]:.3f}" if field in row else "—"

            text.append(
                f"| {row['id']} | {row['scenario']} | {row['persistence']} | "
                f"{fraction('replayed_events', 'missed_events')} | "
                f"{fraction('missing_acknowledged_before_kill', 'acknowledged_before_kill')} | "
                f"{fraction('missing_acknowledged', 'acknowledged')} | "
                f"{row.get('duplicate_bid_records', '—')} | {row.get('duplicate_archive_records', '—')} | "
                f"{seconds('database_ready_seconds')} | {seconds('bidding_resumed_seconds')} |"
            )
        text.append("")
    if figures:
        text.extend(["## Figures", "", *(f"- [{Path(name).stem.replace('_', ' ')}](../charts/{name})" for name in figures), ""])
    if omitted:
        text.extend(["## Runs excluded from performance summaries", ""])
        for record in omitted:
            error = " ".join((record.get("error") or "").split())
            text.append(f"- `{record['id']}` ({record['status']})" + (f" — {error}" if error else ""))
        text.append("")
    monitor_errors = sum(row.get("system_monitor_errors", 0) for row in rows)
    if monitor_errors:
        text.extend([
            f"The separate system monitor recorded {monitor_errors} failed polls. See `system_monitor_errors` "
            "and `system_monitor_samples` in [the per-run CSV](../processed/runs.csv). "
            "These polls are outside the bidder HTTP error count.", "",
        ])
    text.extend([
        "## Interpretation limits", "",
        "- Read-and-bid clients are closed loop. Throughput is the number of completions divided by elapsed measured seconds.",
        "- Individual dots represent observations. Curves and horizontal marks show group means. Use the repetition CSV to inspect variation.",
        "- Redis acknowledgement and durable SQL commit provide different guarantees. Archive resource usage is part of the Redis system cost.",
        "- WebSocket timing starts at the event timestamp from the database, on the same Docker host. It includes commit or persistence, event delivery and network transit.",
        "- The SIGKILL observations apply to database process failures while the Docker host stays running.",
        "- Fixed seeds reproduce input distributions. Concurrent request scheduling varies.",
        "",
    ])
    (directory / "report.md").write_text("\n".join(text), encoding="utf-8")
