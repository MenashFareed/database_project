"""Regenerate report evidence from exactly the trials listed in a handoff ZIP."""

import argparse
from collections import defaultdict
import csv
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from benchmarks.analyse_results import analyse, plt, threshold_summary
from benchmarks.generate_report import report
from benchmarks.report_leaderboard import report as leaderboard_report


def make_suite(suite, destination, sources):
    # Link raw evidence inside the container's temporary filesystem so the mounted
    # bundle stays intact and the output need not duplicate the raw run folders.
    with TemporaryDirectory() as temporary:
        stage = Path(temporary)
        raw = stage / "raw"
        raw.mkdir()
        for run, source in sources.items():
            (raw / run).symlink_to(source, target_is_directory=True)
        if suite.startswith("windows-leaderboard-paced-"):
            leaderboard_report(raw)
            text = (stage / "report.md").read_text(encoding="utf-8")
            for run, source in sources.items():
                relative = Path(os.path.relpath(source, destination)).as_posix()
                text = text.replace(f"](raw/{run}/manifest.json)", f"]({relative}/manifest.json)")
            (destination / "report.md").write_text(text, encoding="utf-8")
            shutil.copy2(stage / "runs.csv", destination / "runs.csv")
            return destination / "report.md", destination / "runs.csv", 0
        rows, omitted, figures, comparison = analyse(stage)
        if omitted or len(rows) != len(sources):
            raise RuntimeError(f"{suite}: expected {len(sources)} usable runs, found {len(rows)}")
        thresholds = threshold_summary(rows, omitted, 250)
        if not thresholds.empty:
            thresholds.to_csv(stage / "processed" / "threshold_summary.csv", index=False)
        report(stage / "reports", rows, omitted, figures, comparison, thresholds)
        for name in ("charts", "processed", "reports"):
            shutil.copytree(stage / name, destination / name)
        return destination / "reports/report.md", destination / "processed/runs.csv", len(figures)


def observations_plot(destination, filename, items, metric, ylabel, order, *, log=False, zero=None):
    figure, axes = plt.subplots(figsize=(7.5, 4), constrained_layout=True)
    for index, label in enumerate(order):
        values = items[label]
        offsets = [0] if len(values) == 1 else [0.18 * (i / (len(values) - 1) - .5) for i in range(len(values))]
        axes.scatter([index + offset for offset in offsets], [select[metric] for select in values], color=f"C{index}")
    axes.set_xticks(range(len(order)), order)
    axes.set_ylabel(ylabel)
    if log:
        axes.set_yscale("log")
    if zero is not None:
        axes.set_ylim(bottom=zero)
    axes.grid(axis="y", alpha=.25)
    figure.savefig(destination / filename, dpi=180)
    plt.close(figure)


def cross_suite_figures(output, groups):
    charts = output / "figures"
    charts.mkdir()
    fanout, reconnect, leaderboard = defaultdict(list), defaultdict(list), defaultdict(list)
    modes = {"streams": "Redis Streams", "pubsub": "Redis Pub/Sub", "sql": "PostgreSQL polling"}
    for suite, paths in groups.items():
        for raw in paths.values():
            manifest = json.loads((raw / "manifest.json").read_text(encoding="utf-8"))
            metrics = json.loads((raw / "metrics.json").read_text(encoding="utf-8"))
            if suite.startswith("windows-fanout-"):
                fanout[modes[manifest["event_mode"]]].append((manifest["watchers"], metrics["delivery_latency_ms"]["p95"]))
            elif suite.startswith("windows-outage-reconnect-"):
                reconnect[modes[manifest["event_mode"]]].append({
                    "seconds": metrics["reconnect_immediate_since_eligible_ms_p95"] / 1000})
            elif suite.startswith("windows-leaderboard-paced-") and manifest["condition"] == "with_readers":
                leaderboard["Redis hybrid" if manifest["engine"] == "redis" else "PostgreSQL only"].append({
                    str(k): metrics[f"top_{k}"]["http_ms"]["p95"] for k in (10, 100)})
    if fanout:
        from statistics import median

        figure, axes = plt.subplots(figsize=(7.5, 4), constrained_layout=True)
        for mode, points in sorted(fanout.items()):
            levels = sorted({count for count, _ in points})
            center = [median(value for count, value in points if count == level) for level in levels]
            line, = axes.plot(levels, center, marker="o", label=mode)
            axes.scatter(*zip(*points), color=line.get_color(), alpha=.35)
        axes.set(xlabel="Concurrent watchers", ylabel="Event-to-watcher p95 (ms)", xticks=levels)
        axes.grid(alpha=.25)
        axes.legend()
        figure.savefig(charts / "selected_fanout_p95.png", dpi=180)
        plt.close(figure)
    if reconnect:
        observations_plot(charts, "immediate_reconnect_p95.png", reconnect, "seconds",
                          "P95 time to verified snapshot (s, log scale)", tuple(modes.values()), log=True)
    if leaderboard:
        for k in ("10", "100"):
            observations_plot(charts, f"leaderboard_top_{k}_p95.png", leaderboard, k,
                              f"Top-{k} HTTP p95 (ms)", ("Redis hybrid", "PostgreSQL only"), zero=0)


def rebuild(bundle, index, output):
    groups = defaultdict(dict)
    with index.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            suite, run = row["suite"], row["run"]
            if Path(suite).name != suite or Path(run).name != run or suite in ("", ".", "..") or run in ("", ".", ".."):
                raise ValueError(f"Invalid suite or run: {suite}/{run}")
            source = (bundle / "results" / "reports" / suite / "raw" / run).resolve()
            if (run in groups[suite] or not source.is_relative_to(bundle)
                    or source / "manifest.json" != (bundle / row["manifest"]).resolve()
                    or not (source / "metrics.json").is_file()):
                raise ValueError(f"Invalid or duplicate evidence row: {suite}/{run}")
            groups[suite][run] = source
    if not groups:
        raise ValueError("The evidence index is empty")
    output.mkdir(parents=True, exist_ok=False)
    lines = ["# Regenerated AuctionLab evidence", "",
             f"{sum(map(len, groups.values()))} indexed trials across {len(groups)} suites.", "",
             "Start with the [report-writing guide](../docs/REPORT_ANALYSIS.md) if this folder is at the bundle root.", "",
             "| Suite | Trials | Reports and tables | Charts |", "| --- | ---: | --- | ---: |"]
    for suite, sources in groups.items():
        directory = output / suite
        directory.mkdir()
        narrative, data, figures = make_suite(suite, directory, sources)
        lines.append(f"| {suite} | {len(sources)} | [Report]({narrative.relative_to(output).as_posix()}) · "
                     f"[CSV]({data.relative_to(output).as_posix()}) | {figures} |")
        print(f"{suite}: {len(sources)} trials, {figures} charts")
    cross_suite_figures(output, groups)
    lines += ["", "## Figures for the report", ""]
    lines += [f"- [{figure.stem.replace('_', ' ')}](figures/{figure.name})" for figure in sorted((output / "figures").glob("*.png"))]
    (output / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=Path("/handoff"))
    parser.add_argument("--index", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    index = args.index or bundle / "evidence_index.csv"
    try:
        rebuild(bundle, index, args.output or bundle / "analysis-output")
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
