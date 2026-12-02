"""Summarize measured runs, preserve repetitions, and render academic result figures."""

import argparse
import json
import math
from pathlib import Path
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from benchmarks.lab import RESULTS, write_json

GROUPS = ["experiment", "clients", "contention", "traffic", "engine", "persistence", "event_mode", "auction_count", "target_auctions"]


def workload_size(manifest):
    count = manifest.get("auction_count", 100)
    return {"auction_count": count, "target_auctions": manifest.get("target_auctions", 1 if manifest.get("contention") == "high" else count)}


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
        "persistence", "event_mode", "repetition", "seed", "warmup_seconds", "measurement_seconds",
        "verified_bidder_logins", "load_generator_workers",
    )}
    if manifest["experiment"] == "reliability":
        row.update({key: value for key, value in metrics.items() if isinstance(value, (int, float, str))})
        row["acknowledged_loss_rate"] = divide(metrics.get("missing_acknowledged"), metrics.get("acknowledged"))
        row["pre_kill_acknowledged_loss_rate"] = divide(metrics.get("missing_acknowledged_before_kill"), metrics.get("acknowledged_before_kill"))
        row["event_recovery_rate"] = divide(metrics.get("replayed_events"), metrics.get("missed_events"))
        return row
    if manifest["experiment"] == "fanout":
        row.update({"watchers": manifest["watchers"], "bid_rate": manifest["bid_rate"]})
        row.update({key: value for key, value in metrics.items() if isinstance(value, (int, float))})
        row["accepted_per_second"] = divide(metrics["accepted_bids"], metrics["observed_seconds"])
        for quantile in ("p50", "p95", "p99"):
            row[f"delivery_{quantile}_ms"] = metrics["delivery_latency_ms"].get(quantile)
        return row
    if manifest["experiment"] == "deadline_spike":
        row.update({key: manifest[key] for key in ("auctions", "watchers", "bids_per_phase")})
        row.update({key: value for key, value in metrics.items() if isinstance(value, (int, float))})
        for metric in ("http_latency_ms", "deadline_to_close_ms", "close_to_viewer_ms", "deadline_to_viewer_ms"):
            for quantile in ("p50", "p95", "p99", "max"):
                row[f"{metric.removesuffix('_ms')}_{quantile}_ms"] = metrics[metric].get(quantile)
        return row
    if manifest["experiment"] == "storage":
        row.update({key: manifest[key] for key in ("auctions", "bids_per_auction", "workers")})
        row.update(metrics)
        return row
    if manifest["experiment"] == "archive_capacity":
        row.update({key: manifest[key] for key in ("offered_rate", "auctions", "workers")})
        row.update(metrics)
        return row
    if manifest["experiment"] == "archive_outage":
        row.update({key: manifest[key] for key in ("offered_rate", "auctions", "watchers")})
        row["reconnect_delay_seconds"] = manifest.get("reconnect_delay_seconds")
        row.update(metrics)
        return row
    row.update(workload_size(manifest))
    row.update({"verified_open_auctions": manifest.get("verified_open_auctions")})
    row["load_generator_workers"] = manifest.get("load_generator_workers", 1)
    row["matched_budget"] = manifest.get("matched_budget", False)
    row.update({key: metrics.get(key) for key in (
        "requests_per_second", "bid_requests_per_second", "accepted_per_second", "load_generator_cpu_percent_of_one_core",
        "offered_requests_per_second", "peak_worker_cpu_percent_of_one_core",
        "observed_seconds",
        "auctions_read", "auctions_bid_on", "auctions_with_accepted_bids",
    )})
    counts = metrics["counts"]
    row.update({key: counts[key] for key in ("requests", "bid_requests", "accepted", "rejected", "system_errors")})
    row["expected_rejection_rate"] = divide(counts["rejected"], counts["bid_requests"])
    row["system_error_rate"] = divide(counts["system_errors"], counts["requests"])
    arrivals_path = directory / "arrivals.csv"
    if arrivals_path.is_file():
        arrivals = pd.read_csv(arrivals_path)
        row["peak_active_clients"] = int(arrivals.active_clients.max())
        row["concurrency_samples"] = len(arrivals)
        row["samples_at_target"] = int((arrivals.active_clients == arrivals.target_clients).sum())
    latency = metrics["latency_ms"]
    for label in ("p50", "p95", "p99", "mean", "max"):
        row[f"{label}_ms"] = latency.get("http", {}).get(label)
        for special in ("websocket", "database_ack", "accepted_http", "rejected_http", "http_post"):
            row[f"{special}_{label}_ms"] = latency.get(special, {}).get(label)
    return row


def draw_curve(frame, output, metric, label, x="clients", group_fields=("engine", "contention", "traffic"),
               x_label="Target concurrent clients"):
    frame = frame.dropna(subset=[x, metric])
    if frame.empty:
        return False
    _, axes = plt.subplots(figsize=(8, 4.7), constrained_layout=True)
    for labels, group in frame.groupby(list(group_fields)):
        trend = group.groupby(x)[metric].mean()
        line = axes.plot(trend.index, trend.values, marker="o", label=" / ".join(map(str, labels)))[0]
        axes.scatter(group[x], group[metric], color=line.get_color(), alpha=0.4)
    axes.set(xlabel=x_label, ylabel=label, title=label)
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
    pairs = ["suite", "experiment", "clients", "contention", "traffic", "repetition", "seed", "auction_count", "target_auctions"]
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
        divide(right - left, right) if pd.notna(left) and pd.notna(right) else None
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
            omitted.append({
                **{key: manifest.get(key) for key in (*GROUPS, "warmup_seconds", "measurement_seconds")},
                **workload_size(manifest),
                "id": manifest.get("id", directory.name),
                "status": manifest.get("status"),
                "error": manifest.get("error"),
                "load_generator_workers": manifest.get("load_generator_workers", 1),
            })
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
            for service, samples in resources.groupby("service"):
                row[f"{service}_mean_cpu_percent"] = samples.cpu_percent.mean()
            if row["experiment"] == "fanout":
                api = resources[resources.service == "api"]
                row["api_mean_cpu_percent"] = api.cpu_percent.mean()
                row["api_peak_memory_mib"] = api.memory_mib.max()
                row["resource_samples"] = len(api)
        if (directory / "backlog.json").exists():
            backlog_points.extend({"run_id": row["id"], **point} for point in read_json(directory / "backlog.json"))
        if (directory / "system.json").exists():
            observations = read_json(directory / "system.json")
            row["system_monitor_samples"] = sum("system" in point for point in observations)
            row["system_monitor_errors"] = sum("system_error" in point for point in observations)
            archive_samples = []
            for point in observations:
                system = point.get("system", {})
                archive = system.get("archive", {})
                if isinstance(archive, dict) and archive:
                    archive_samples.append(archive)
            if archive_samples and row["engine"] == "redis":
                samples = pd.DataFrame(archive_samples)
                if "lag_ms" in samples:
                    lag = pd.to_numeric(samples["lag_ms"], errors="coerce").dropna()
                    row["archive_lag_samples"] = len(lag)
                    lag_points.extend({"run_id": row["id"], "engine": row["engine"], "lag_ms": value} for value in lag)
                    if not lag.empty:
                        row["sampled_archive_lag_p95_ms"] = float(lag.quantile(0.95))
                if "heartbeat_age_ms" in samples:
                    row["peak_archive_heartbeat_age_ms"] = float(samples.heartbeat_age_ms.max())
                for metric in ("backlog", "pending"):
                    if metric in samples:
                        row[f"peak_archive_{metric}"] = float(pd.to_numeric(samples[metric], errors="coerce").max())
                brackets = [point for point in observations if
                            "backlog_lower" in point.get("system", {}).get("archive", {})
                            and point["sample_finished_seconds"] <= (row["observed_seconds"] or float("inf"))]
                if brackets:
                    first, last = brackets[0]["system"]["archive"], brackets[-1]["system"]["archive"]
                    row.update(archive_backlog_samples=len(brackets),
                               archive_backlog_first_lower=first["backlog_lower"],
                               archive_backlog_first_upper=first["backlog_upper"],
                               archive_backlog_last_lower=last["backlog_lower"],
                               archive_backlog_last_upper=last["backlog_upper"],
                               archive_backlog_peak_lower=max(p["system"]["archive"]["backlog_lower"] for p in brackets),
                               archive_backlog_peak_upper=max(p["system"]["archive"]["backlog_upper"] for p in brackets),
                               archive_backlog_sample_span_seconds=brackets[-1]["elapsed_seconds"] - brackets[0]["elapsed_seconds"])
        rows.append(row)
        payload = {key: (None if pd.isna(value) else value) for key, value in row.items()}
        write_json(processed / f"{row['id']}.json", payload)
    frame = pd.DataFrame(rows)
    frame.to_csv(processed / "runs.csv", index=False)
    # CSV aggregation remains separate from per-run dashboard JSON.
    performance = frame[~frame.experiment.isin(("reliability", "fanout", "deadline_spike", "storage", "archive_capacity", "archive_outage"))] if not frame.empty else frame
    reliability = frame[frame.experiment == "reliability"] if not frame.empty else frame
    fanout = frame[frame.experiment == "fanout"] if not frame.empty else frame
    spikes = frame[frame.experiment == "deadline_spike"] if not frame.empty else frame
    storage = frame[frame.experiment == "storage"] if not frame.empty else frame
    capacity = frame[frame.experiment == "archive_capacity"] if not frame.empty else frame
    outages = frame[frame.experiment == "archive_outage"] if not frame.empty else frame
    comparison = comparisons(performance)
    figures = []

    def add_figure(name, rendered):
        if rendered:
            figures.append(name)

    for row in outages.itertuples():
        samples = pd.read_csv(raw / row.id / "archive_samples.csv")
        phases = read_json(raw / row.id / "phases.json")
        _, axes = plt.subplots(figsize=(8, 4.7), constrained_layout=True)
        axes.plot(samples.elapsed_seconds, samples.acknowledged, label="Acknowledged")
        axes.plot(samples.elapsed_seconds, samples.archived, label="Verified SQL prefix" if row.engine == "redis" else "Committed SQL bids")
        axes.axvspan(phases["stopped"], phases["restart_requested"], alpha=0.15, color="tab:red", label="PostgreSQL stopped")
        axes.set(xlabel="Seconds since start of offered load", ylabel="Cumulative bids")
        axes.grid(alpha=0.25)
        axes.legend()
        name = f"archive_outage_{row.id}.png"
        plt.savefig(charts / name, dpi=150)
        plt.close()
        figures.append(name)

    if not capacity.empty:
        samples = pd.concat([pd.read_csv(raw / row.id / "archive_samples.csv").assign(
            run_id=row.id, offered_rate=row.offered_rate, repetition=row.repetition,
        ) for row in capacity.itertuples()], ignore_index=True)
        samples.to_csv(processed / "archive_capacity_samples.csv", index=False)
        for metric, label in (("acknowledged_backlog", "Acknowledged bids awaiting SQL"),
                              ("oldest_unarchived_ms", "Oldest acknowledged bid awaiting SQL (ms)")):
            _, axes = plt.subplots(figsize=(8, 4.7), constrained_layout=True)
            for (rate, repeat), observations in samples.groupby(["offered_rate", "repetition"]):
                axes.plot(observations.elapsed_seconds, observations[metric], label=f"{rate:g} bids/s, trial {repeat:g}")
            axes.set(xlabel="Seconds since first scheduled bid", ylabel=label)
            axes.legend()
            axes.grid(alpha=0.25)
            name = f"archive_capacity_{metric}.png"
            plt.savefig(charts / name, dpi=150)
            plt.close()
            figures.append(name)

    if not storage.empty:
        for field, label in (("added_total_disk_bytes", "Added database volume usage (MiB)"),
                             ("peak_ingestion_ram_bytes", "Sampled peak stack RAM (MiB)"),
                             ("added_ram_bytes", "Added settled stack RAM (MiB)")):
            plot = storage.assign(memory_mib=storage[field] / 1024**2)
            name = f"storage_{field.removesuffix('_bytes')}.png"
            add_figure(name, draw_categories(plot, charts / name, "engine", "memory_mib", label))
    if not spikes.empty:
        metrics = (
            ("http_latency_p99_ms", "Bid HTTP p99 (ms)"),
            ("deadline_to_close_p95_ms", "Deadline-to-close p95 (ms)"),
            ("close_to_viewer_p95_ms", "Close-to-watcher p95 (ms)"),
            ("deadline_to_viewer_p95_ms", "Deadline-to-watcher p95 (ms)"),
        )
        spikes.groupby(["auctions", "engine", "watchers", "bids_per_phase"])[[key for key, _ in metrics]].agg(
            ["count", "median", "min", "max"],
        ).to_csv(processed / "deadline_spike_summary.csv")
        for metric, label in metrics:
            name = f"deadline_spike_{metric}.png"
            add_figure(name, draw_curve(spikes, charts / name, metric, label, "auctions",
                                        ("engine", "event_mode"), "Auctions sharing a deadline"))

    if not fanout.empty:
        columns = ["delivery_p50_ms", "delivery_p95_ms", "delivery_p99_ms", "missed_deliveries",
                   "duplicate_deliveries", "dropped_connections", "accepted_per_second",
                   "api_mean_cpu_percent", "api_peak_memory_mib"]
        fanout.groupby(["watchers", "event_mode", "bid_rate", "measurement_seconds"])[
            [column for column in columns if column in fanout]
        ].agg(["count", "median", "min", "max"]).to_csv(processed / "fanout_summary.csv")
        for metric, label in (
            ("delivery_p95_ms", "Event-to-watcher p95 (ms)"),
            ("delivery_p99_ms", "Event-to-watcher p99 (ms)"),
            ("missed_deliveries", "Missed viewer deliveries"),
        ):
            name = f"fanout_{metric}.png"
            add_figure(name, draw_curve(fanout, charts / name, metric, label, "watchers",
                                        ("engine", "event_mode"), "Target concurrent watchers"))

    if not performance.empty:
        metrics = (
            ("requests_per_second", "Requests per second"),
            ("accepted_per_second", "New accepted bids per second"),
            ("p50_ms", "P50 HTTP latency (ms)"),
            ("p95_ms", "P95 HTTP latency (ms)"),
            ("p99_ms", "P99 HTTP latency (ms)"),
            ("http_post_p95_ms", "P95 bid HTTP latency (ms)"),
            ("http_post_p99_ms", "P99 bid HTTP latency (ms)"),
        )
        aggregate = performance.groupby(GROUPS, dropna=False)[[key for key, _ in metrics]].agg(["count", "mean", "std", "median", "min", "max"])
        aggregate.to_csv(processed / "repetition_summary.csv")
        core = performance[performance.experiment.isin(["quick", "full", "custom"])]
        for metric, label in metrics:
            name = f"{metric}_by_clients.png"
            add_figure(name, draw_curve(core, charts / name, metric, label,
                                        group_fields=("engine", "contention", "traffic", "auction_count")))
        for contention in ("high", "low"):
            name = f"{contention}_contention.png"
            subset = core[core.contention == contention]
            add_figure(name, draw_curve(subset, charts / name, "requests_per_second", f"{contention.title()} contention throughput",
                                        group_fields=("engine", "contention", "traffic", "auction_count")))
        add_figure("steady_vs_burst.png", draw_categories(core, charts / "steady_vs_burst.png", "traffic", "requests_per_second", "Throughput by traffic pattern"))
        persist = performance[performance.experiment.isin(["persistence", "durability"])]
        for metric, label in (
            ("requests_per_second", "Persistence throughput"),
            ("accepted_per_second", "Persistence accepted bids per second"),
            ("p50_ms", "Persistence P50 latency (ms)"),
            ("p95_ms", "Persistence P95 latency (ms)"),
            ("p99_ms", "Persistence P99 latency (ms)"),
            ("database_ack_p99_ms", "Persistence P99 database acknowledgement (ms)"),
        ):
            name = f"persistence_{metric}.png"
            add_figure(name, draw_categories(persist, charts / name, "persistence", metric, label))
        modes = performance[performance.experiment == "events"]
        add_figure("event_delivery.png", draw_categories(modes, charts / "event_delivery.png", "event_mode", "websocket_p95_ms", "P95 WebSocket delivery latency (ms)"))
    if not reliability.empty:
        if "missed_events" in reliability:
            viewer = reliability[reliability.scenario == "viewer"]
            add_figure("event_replay.png", draw_categories(viewer, charts / "event_replay.png", "event_mode", "event_recovery_rate", "Fraction of missed viewer events replayed"))
        crashes = reliability[reliability.scenario.isin(["redis", "postgres_crash"])]
        for metric, label in (
            ("missing_acknowledged", "Missing acknowledged bids"),
            ("pre_kill_acknowledged_loss_rate", "Fraction of pre-kill acknowledged bids missing"),
            ("database_ready_seconds", "Time until database responded (seconds)"),
            ("redis_readiness_seconds", "Time until Redis responded (seconds)"),
        ):
            name = f"{metric}.png"
            add_figure(name, draw_categories(crashes, charts / name, "persistence", metric, label))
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


def threshold_summary(rows, omitted, p95_limit_ms):
    condition_fields = [*GROUPS, "warmup_seconds", "measurement_seconds"]
    summary = []
    performance = [row for row in [*rows, *omitted] if row.get("experiment") in ("custom", "full") and row.get("traffic") == "steady"]
    if not performance:
        return pd.DataFrame()
    for _, trials in pd.DataFrame(performance).groupby(condition_fields, dropna=False):
        records = trials.to_dict("records")
        first = records[0]
        distributed = (first.get("load_generator_workers") or 1) > 1
        latency = "http_post_p95_ms" if distributed else "p95_ms"
        passed = sum(
            pd.notna(row.get(latency)) and row[latency] <= p95_limit_ms
            and row.get("system_errors") == 0
            and (row.get("concurrency_samples") or 0) > 0
            and row.get("samples_at_target") == row.get("concurrency_samples")
            for row in records
        )
        generator = trials.get("peak_worker_cpu_percent_of_one_core" if distributed else "load_generator_cpu_percent_of_one_core",
                               pd.Series(dtype=float))
        summary.append({
            **{key: first[key] for key in condition_fields},
            "p95_limit_ms": p95_limit_ms,
            "latency_metric": latency,
            "passes": passed,
            "recorded_trials": len(trials),
            "all_recorded_trials_pass": passed == len(trials),
            "peak_generator_cpu_percent_of_one_core": generator.max(),
        })
    return pd.DataFrame(summary)


def main():
    from benchmarks.generate_report import report

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=RESULTS)
    parser.add_argument("--p95-limit-ms", type=float, default=250)
    args = parser.parse_args()
    if not math.isfinite(args.p95_limit_ms) or args.p95_limit_ms <= 0:
        parser.error("p95 limit must be finite and positive")
    rows, omitted, figures, comparison = analyse(args.results)
    thresholds = threshold_summary(rows, omitted, args.p95_limit_ms)
    if not thresholds.empty:
        thresholds.to_csv(args.results / "processed" / "threshold_summary.csv", index=False)
    report(args.results / "reports", rows, omitted, figures, comparison, thresholds)
    print(f"Processed {len(rows)} completed runs and generated {len(figures)} charts")


if __name__ == "__main__":
    main()
