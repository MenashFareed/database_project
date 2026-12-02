"""Summarize leaderboard runs using medians of per-trial measurements."""

from collections import defaultdict
import csv
import json
from statistics import median


def report(output):
    root = output.parent
    runs, incomplete = [], []
    for path in sorted(output.glob("*/manifest.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        if run["status"] != "completed":
            incomplete.append(path.parent.name)
            continue
        run.update(json.loads(path.with_name("metrics.json").read_text(encoding="utf-8")))
        run["raw_directory"] = path.parent.relative_to(root).as_posix()
        runs.append(run)

    def flatten(run):
        result = {key: value for key, value in run.items() if not isinstance(value, dict)}
        for kind in ("http", "database"):
            for p, value in run[f"bid_{kind}_ms"].items():
                result[f"bid_{kind}_{p}_ms"] = value
        for limit in (10, 100):
            cohort = run[f"top_{limit}"]
            result[f"top_{limit}_reads"] = cohort["reads"]
            for kind in ("http", "database"):
                for p, value in cohort[f"{kind}_ms"].items():
                    result[f"top_{limit}_{kind}_{p}_ms"] = value
        return result

    rows = [flatten(run) for run in runs]
    if rows:
        with (root / "runs.csv").open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    groups = defaultdict(list)
    for row in rows:
        groups[row["engine"], row["condition"]].append(row)
    lines = ["# Live top-bids leaderboard", "",
             f"{len(rows)} completed trials. {len(incomplete)} failed or incomplete trials.", ""]
    if rows:
        first = rows[0]
        read_runs = [row for row in rows if row["condition"] == "with_readers"]
        lines += [f"Each trial seeded {first['fixture_bids']:,} bids on {first['auctions']:,} auctions. "
                  f"The measured window lasted {first['seconds']} seconds at "
                  f"{first['target_bids_per_second']:,} scheduled bids/s."
                  + (f" Concurrent read trials scheduled {read_runs[0]['target_reads_per_second']:,} reads/s "
                     "evenly across top 10 and top 100." if read_runs else ""), "",
                  "Both stacks used 5.5 CPUs and 1,792 MiB in total. The hybrid used Redis Streams and AOF everysec, "
                  "with PostgreSQL archival. PostgreSQL alone used synchronous WAL commits.", ""]
    lines += ["Each seed starts with the same acknowledged bid history on both stacks. "
              "Ranking uses amount in cents, request ID and auction ID, all descending. "
              "Table values are medians of per-trial measurements.", "",
              "| Engine | Condition | Trials | Accepted bids/s | Bid HTTP p95 ms | Bid HTTP p99 ms | Generator CPU (% of one core) |",
              "|---|---|---:|---:|---:|---:|---:|"]

    def center(group, key):
        values = [row[key] for row in group if row[key] is not None]
        return median(values) if values else float("nan")

    for (engine, condition), group in sorted(groups.items()):
        lines.append(f"| {engine} | {condition} | {len(group)} | {center(group, 'accepted_per_second'):.1f} | "
                     f"{center(group, 'bid_http_p95_ms'):.2f} | {center(group, 'bid_http_p99_ms'):.2f} | "
                     f"{center(group, 'generator_cpu_percent_of_one_core'):.1f} |")
    lines += ["", "| Engine | Top K | Reads | HTTP p95 ms | HTTP p99 ms | Database-side call p95 ms | Actual reads/s across both K |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for (engine, condition), group in sorted(groups.items()):
        if condition == "with_readers":
            for limit in (10, 100):
                prefix = f"top_{limit}"
                lines.append(f"| {engine} | {limit} | {sum(row[f'{prefix}_reads'] for row in group):,} | "
                             f"{center(group, f'{prefix}_http_p95_ms'):.2f} | "
                             f"{center(group, f'{prefix}_http_p99_ms'):.2f} | "
                             f"{center(group, f'{prefix}_database_p95_ms'):.2f} | "
                             f"{center(group, 'read_starts_per_second'):.1f} |")
    lines += ["", "| Engine | Ranking index at seeded bid count | Size measurement |",
              "|---|---:|---|"]
    for engine in ("postgres", "redis"):
        enabled = [row for row in rows if row["engine"] == engine and row["seeded_index_bytes"]]
        if enabled:
            unit = "B-tree relation disk bytes" if engine == "postgres" else "Sorted-set allocated memory bytes"
            lines.append(f"| {engine} | {center(enabled, 'seeded_index_bytes'):,.0f} B | {unit} |")
    lines += ["", "Bid throughput counts acknowledgements completed inside the measured window. "
              "Bid latency includes in-flight requests submitted before the window ended. "
              "The database-side read timer includes the client and connection pool call. "
              "Concurrent validation allows bids in flight when a read runs. Seeded and final rankings are checked "
              "against the complete acknowledged histories. The test measures a fixed offered load. "
              "Redis memory bytes and PostgreSQL relation bytes describe two different resources.", ""]
    if rows:
        lines += ["[Per-run CSV](runs.csv)", "", "## Completed trials", ""]
        lines += [f"- [{row['engine']} {row['condition']} repetition {row['repetition']}]"
                  f"({row['raw_directory']}/manifest.json)" for row in rows]
    if incomplete:
        lines += ["", "## Failed or incomplete trials", "",
                  *[f"- [{name}](raw/{name}/manifest.json)" for name in incomplete]]
    (root / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
