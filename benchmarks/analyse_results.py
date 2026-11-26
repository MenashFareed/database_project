"""Summarize measured runs, preserve repetitions, and render academic result figures."""

import argparse
import json
from pathlib import Path
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from benchmarks.lab import RESULTS, write_json

GROUPS = ["experiment", "clients", "contention", "traffic", "engine", "persistence", "event_mode"]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def divide(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator and np.isfinite([numerator, denominator]).all() else None


def bytes_from_label(label):
    match = re.match(r"([\d.]+)\s*(B|kB|MB|GB|KiB|MiB|GiB|TiB)\s*(?:/|$)", str(label))
    if not match:
        return None
    factors = {"B": 1, "kB": 1000, "MB": 1000**2, "GB": 1000**3, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}
    return round(float(match[1]) * factors[match[2]])


def resource_usage(directory):
    path = directory / "resources.csv"
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_csv(path)
    frame["cpu_percent"] = pd.to_numeric(frame["CPUPerc"].str.rstrip("%"), errors="coerce")
    frame["memory_mib"] = pd.to_numeric(frame["MemUsage"].map(bytes_from_label), errors="coerce") / 1024**2
    return frame


def run_row(directory, manifest, metrics):
    row = {key: manifest.get(key) for key in (
        "id", "suite", "experiment", "scenario", "engine", "clients", "contention", "traffic",
        "persistence", "event_mode", "repetition", "seed",
    )}
    if manifest["experiment"] == "reliability":
        row.update({key: value for key, value in metrics.items() if isinstance(value, (int, float, str))})
        row["acknowledged_loss_rate"] = divide(metrics.get("missing_acknowledged"), metrics.get("acknowledged"))
        row["event_recovery_rate"] = divide(metrics.get("replayed_events"), metrics.get("missed_events"))
        return row
    row.update({key: metrics.get(key) for key in (
        "requests_per_second", "bid_requests_per_second", "accepted_per_second", "load_generator_cpu_percent_of_one_core",
        "offered_requests_per_second",
        "observed_seconds",
    )})
    counts = metrics["counts"]
    row.update({key: counts[key] for key in ("requests", "bid_requests", "accepted", "rejected", "system_errors")})
    row["expected_rejection_rate"] = divide(counts["rejected"], counts["bid_requests"])
    row["system_error_rate"] = divide(counts["system_errors"], counts["requests"])
    latency = metrics["latency_ms"]
    for label in ("p50", "p95", "p99", "mean", "max"):
        row[f"{label}_ms"] = latency.get("http", {}).get(label)
        for special in ("websocket", "database_ack", "accepted_http", "rejected_http"):
            row[f"{special}_{label}_ms"] = latency.get(special, {}).get(label)
    return row


def draw_curve(frame, output, metric, label):
    frame = frame.dropna(subset=["clients", metric])
    if frame.empty:
        return False
    _, axes = plt.subplots(figsize=(8, 4.7), constrained_layout=True)
    for labels, group in frame.groupby(["engine", "contention", "traffic"]):
        trend = group.groupby("clients")[metric].mean()
        line = axes.plot(trend.index, trend.values, marker="o", label=" / ".join(labels))[0]
        axes.scatter(group["clients"], group[metric], color=line.get_color(), alpha=0.4)
    axes.set(xlabel="Target concurrent clients", ylabel=label, title=label)
    axes.legend()
    axes.grid(alpha=0.25)
    plt.savefig(output, dpi=150)
    plt.close()
    return True


def draw_categories(frame, output, category, metric, label):
    if metric not in frame or category not in frame:
        return False
    frame = frame.dropna(subset=[category, metric])
    if frame.empty:
        return False
    _, axes = plt.subplots(figsize=(8, 4.7), constrained_layout=True)
    for index, (value, group) in enumerate(frame.groupby(category)):
        observations = group[metric]
        axes.scatter([index] * len(group), observations, alpha=0.5)
        axes.scatter(index, observations.mean(), marker="_", color="black", s=220)
    axes.set(xticks=range(frame[category].nunique()), xticklabels=sorted(frame[category].unique()), ylabel=label, title=label)
    axes.grid(axis="y", alpha=0.25)
    plt.savefig(output, dpi=150)
    plt.close()
    return True


def comparisons(frame):
    pairs = ["suite", "experiment", "clients", "contention", "traffic", "repetition", "seed"]
    if frame.empty:
        return pd.DataFrame()
    eligible = frame[frame["experiment"].isin(["quick", "full", "custom"])]
    metrics = ["requests_per_second", "accepted_per_second", "p95_ms"]
    redis = eligible[eligible.engine == "redis"][pairs + metrics]
    postgres = eligible[eligible.engine == "postgres"][pairs + metrics]
    matched = redis.merge(postgres, on=pairs, suffixes=("_redis", "_postgres"), validate="one_to_one")
    if matched.empty:
        return matched
    for metric in metrics[:2]:
        matched[f"{metric}_redis_to_postgres"] = [
            divide(left, right)
            for left, right in zip(matched[f"{metric}_redis"], matched[f"{metric}_postgres"], strict=True)
        ]
    matched["p95_latency_reduction"] = [
        divide(right - left, right)
        for left, right in zip(matched.p95_ms_redis, matched.p95_ms_postgres, strict=True)
    ]
    return matched


def analyse(root):
    raw = root / "raw"
    processed = root / "processed"
    charts = root / "charts"
    reports = root / "reports"
    for directory in (processed, charts, reports):
        directory.mkdir(parents=True, exist_ok=True)
    rows, omitted, resource_frames, backlog_points, lag_points = [], [], [], [], []
    for directory in sorted(raw.iterdir() if raw.exists() else []):
        manifest_path = directory / "manifest.json"
        if not manifest_path.is_file():
            continue
        manifest = read_json(manifest_path)
        metrics_path = directory / "metrics.json"
        if manifest.get("status") != "completed" or not metrics_path.is_file():
            omitted.append({"id": directory.name, "status": manifest.get("status"), "error": manifest.get("error")})
            continue
        metrics = read_json(metrics_path)
        row = run_row(directory, manifest, metrics)
        resources = resource_usage(directory)
        if not resources.empty:
            resources["run_id"], resources["engine"] = row["id"], row["engine"]
            resource_frames.append(resources)
            cpu_by_sample = resources[resources.service != "load_generator"].groupby("timestamp").cpu_percent.sum()
            memory_by_sample = resources[resources.service != "load_generator"].groupby("timestamp").memory_mib.sum()
            row["mean_system_cpu_percent"] = cpu_by_sample.mean()
            row["mean_system_memory_mib"] = memory_by_sample.mean()
        if (directory / "backlog.json").exists():
            backlog_points.extend({"run_id": row["id"], **point} for point in read_json(directory / "backlog.json"))
        if (directory / "system.json").exists():
            archive_samples = []
            for point in read_json(directory / "system.json"):
                system = point.get("system", {})
                archive = system.get("archive", {})
                if isinstance(archive, dict) and archive:
                    archive_samples.append(archive)
            if archive_samples and row["engine"] == "redis":
                samples = pd.DataFrame(archive_samples)
                if "lag_ms" in samples:
                    lag = pd.to_numeric(samples["lag_ms"], errors="coerce").dropna()
                    lag_points.extend({"run_id": row["id"], "engine": row["engine"], "lag_ms": value} for value in lag)
                    if not lag.empty:
                        row["sampled_archive_lag_p95_ms"] = float(lag.quantile(0.95))
                for metric in ("backlog", "pending"):
                    if metric in samples:
                        row[f"peak_archive_{metric}"] = float(pd.to_numeric(samples[metric], errors="coerce").max())
        rows.append(row)
        payload = {key: (None if pd.isna(value) else value) for key, value in row.items()}
        write_json(processed / f"{row['id']}.json", payload)
    frame = pd.DataFrame(rows)
    frame.to_csv(processed / "runs.csv", index=False)
    # CSV aggregation remains separate from per-run dashboard JSON.
    performance = frame[frame.experiment != "reliability"] if not frame.empty else frame
    reliability = frame[frame.experiment == "reliability"] if not frame.empty else frame
    comparison = comparisons(performance)
    figures = []

    def add_figure(name, rendered):
        if rendered:
            figures.append(name)

    if not performance.empty:
        metrics = (
            ("requests_per_second", "Requests per second"),
            ("accepted_per_second", "New accepted bids per second"),
            ("p50_ms", "P50 HTTP latency (ms)"),
            ("p95_ms", "P95 HTTP latency (ms)"),
            ("p99_ms", "P99 HTTP latency (ms)"),
        )
        aggregate = performance.groupby(GROUPS, dropna=False)[[key for key, _ in metrics]].agg(["count", "mean", "std", "median", "min", "max"])
        aggregate.to_csv(processed / "repetition_summary.csv")
        core = performance[performance.experiment.isin(["quick", "full", "custom"])]
        for metric, label in metrics:
            name = f"{metric}_by_clients.png"
            add_figure(name, draw_curve(core, charts / name, metric, label))
        for contention in ("high", "low"):
            name = f"{contention}_contention.png"
            subset = core[core.contention == contention]
            add_figure(name, draw_curve(subset, charts / name, "requests_per_second", f"{contention.title()} contention throughput"))
        add_figure("steady_vs_burst.png", draw_categories(core, charts / "steady_vs_burst.png", "traffic", "requests_per_second", "Throughput by traffic pattern"))
        persist = performance[performance.experiment == "persistence"]
        for metric, label in (
            ("requests_per_second", "Persistence throughput"),
            ("p50_ms", "Persistence P50 latency (ms)"),
            ("p95_ms", "Persistence P95 latency (ms)"),
            ("p99_ms", "Persistence P99 latency (ms)"),
        ):
            name = f"persistence_{metric}.png"
            add_figure(name, draw_categories(persist, charts / name, "persistence", metric, label))
        modes = performance[performance.experiment == "events"]
        add_figure("event_delivery.png", draw_categories(modes, charts / "event_delivery.png", "event_mode", "websocket_p95_ms", "P95 WebSocket delivery latency (ms)"))
    if not reliability.empty:
        if "missed_events" in reliability:
            viewer = reliability[reliability.scenario == "viewer"]
            add_figure("event_replay.png", draw_categories(viewer, charts / "event_replay.png", "event_mode", "event_recovery_rate", "Fraction of missed viewer events replayed"))
        redis = reliability[reliability.scenario == "redis"]
        for metric, label in (("missing_acknowledged", "Missing acknowledged bids"), ("redis_readiness_seconds", "Time until Redis responded (seconds)")):
            name = f"{metric}.png"
            add_figure(name, draw_categories(redis, charts / name, "persistence", metric, label))
    if resource_frames:
        resources = pd.concat(resource_frames, ignore_index=True)
        resources.to_csv(processed / "resources.csv", index=False)
        for metric, label in (("cpu_percent", "Docker CPU utilization (%)"), ("memory_mib", "Docker memory usage (MiB)")):
            name = f"{metric}.png"
            add_figure(name, draw_categories(resources, charts / name, "service", metric, label))
    if backlog_points:
        backlog = pd.DataFrame(backlog_points)
        backlog.to_csv(processed / "backlog.csv", index=False)
        _, axes = plt.subplots(figsize=(8, 4.7), constrained_layout=True)
        for run_id, group in backlog.groupby("run_id"):
            axes.step(group.elapsed_seconds, group.unarchived, label=run_id, where="post")
        axes.set(xlabel="Seconds after archive worker restart", ylabel="Unarchived accepted bids")
        axes.legend()
        plt.savefig(charts / "archive_backlog.png", dpi=150)
        plt.close()
        figures.append("archive_backlog.png")
    if lag_points:
        lag = pd.DataFrame(lag_points)
        lag.to_csv(processed / "archive_lag.csv", index=False)
        add_figure("archive_lag.png", draw_categories(lag, charts / "archive_lag.png", "engine", "lag_ms", "Observed archive lag (ms)"))
    if not comparison.empty:
        comparison.to_csv(processed / "paired_engine_comparison.csv", index=False)
    return rows, omitted, figures, comparison


def main():
    from benchmarks.generate_report import report

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=RESULTS)
    args = parser.parse_args()
    rows, omitted, figures, comparison = analyse(args.results)
    report(args.results / "reports", rows, omitted, figures, comparison)
    print(f"Processed {len(rows)} completed runs and generated {len(figures)} charts")


if __name__ == "__main__":
    main()
