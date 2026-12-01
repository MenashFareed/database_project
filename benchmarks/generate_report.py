"""Generate a readable report with findings tied to completed measured trials."""

from pathlib import Path


def report(directory, rows, omitted, figures, comparisons, thresholds=None):
    text = [
        "# AuctionLab experimental results", "",
        f"Completed runs: {len(rows)}. Failed or incomplete runs: {len(omitted)}.", "",
    ]
    performance = [row for row in rows if row["experiment"] not in ("fanout", "reliability", "deadline_spike")]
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
    if thresholds is not None and not thresholds.empty:
        limit = thresholds.iloc[0].p95_limit_ms
        text.extend([
            "## Steady-load latency threshold", "",
            f"A trial passes at HTTP p95 ≤ {limit:g} ms, zero observed system errors, and target concurrency in every recorded arrival sample. "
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
