"""Generate a readable report with findings tied to completed measured trials."""

from pathlib import Path


def report(directory, rows, omitted, figures, comparisons):
    text = [
        "# AuctionLab experimental results", "",
        f"Completed runs: {len(rows)}. Failed or incomplete runs: {len(omitted)}.", "",
        "Quick-preset runs validate the measurement pipeline. Full repeated runs on reserved hardware are needed for research conclusions.", "",
    ]
    if rows:
        text.extend(["## Completed runs", "", "| Run | Engine | Experiment | Clients | RPS | HTTP P95 (ms) |", "|---|---|---|---:|---:|---:|"])
        for row in rows:
            values = [row.get(name) for name in ("id", "engine", "scenario", "clients", "requests_per_second", "p95_ms")]
            values[2] = values[2] or row["experiment"]
            text.append("| " + " | ".join(f"{value:.2f}" if isinstance(value, float) else str(value) if value is not None else "—" for value in values) + " |")
        text.append("")
    else:
        text.extend(["Run the benchmark suite or a reliability scenario to collect measurements.", ""])
    if not comparisons.empty:
        measured = comparisons[comparisons.experiment != "quick"]
        text.extend(["## Paired engine comparisons", ""])
        if not measured.empty:
            ratio = measured["requests_per_second_redis_to_postgres"].median()
            text.extend([f"{len(measured)} matched measured pairs yielded a median Redis/PostgreSQL throughput ratio of {ratio:.3f}×.", ""])
        if (comparisons.experiment == "quick").any():
            text.extend([
                "The paired CSV contains short quick-preset runs for pipeline verification. "
                "Their ratios are too sensitive to startup, scheduling and transient load to support engine conclusions.", "",
            ])
    reliability = [row for row in rows if row["experiment"] == "reliability"]
    if reliability:
        text.extend([
            "## Reliability observations", "",
            "| Run | Scenario | Policy | Replayed / missed | Missing / acknowledged | Duplicate archive rows |",
            "|---|---|---|---:|---:|---:|",
        ])
        for row in reliability:
            def fraction(numerator, denominator):
                return f"{row[numerator]} / {row[denominator]}" if numerator in row and denominator in row else "—"

            text.append(
                f"| {row['id']} | {row['scenario']} | {row['persistence']} | "
                f"{fraction('replayed_events', 'missed_events')} | "
                f"{fraction('missing_acknowledged', 'acknowledged')} | "
                f"{row.get('duplicate_archive_records', '—')} |"
            )
        text.append("")
    if figures:
        text.extend(["## Figures", "", *(f"- [{Path(name).stem.replace('_', ' ')}](../charts/{name})" for name in figures), ""])
    if omitted:
        text.extend(["## Runs excluded from analysis", "", *(f"- `{record['id']}` ({record['status']})" for record in omitted), ""])
    text.extend([
        "## Interpretation limits", "",
        "- Read-and-bid clients are closed loop. Throughput is the number of completions divided by elapsed measured seconds.",
        "- Individual dots represent observations. Curves and horizontal marks show group means. Use the repetition CSV to inspect variation.",
        "- Redis acknowledgement and durable SQL commit provide different guarantees. Archive resource usage is part of the Redis system cost.",
        "- WebSocket timing starts at the event timestamp from the database, on the same Docker host. It includes commit or persistence, event delivery and network transit.",
        "- The SIGKILL observations apply to Redis process failures on the tested host.",
        "- Fixed seeds reproduce input distributions. Concurrent request scheduling varies.",
        "",
    ])
    (directory / "report.md").write_text("\n".join(text), encoding="utf-8")
