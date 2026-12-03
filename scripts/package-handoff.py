"""Package the selected AuctionLab benchmark evidence and local regression XML."""

import argparse
import csv
import io
import json
from pathlib import Path
import re
import subprocess
from uuid import uuid4
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
RESULTS = Path("results/reports")
SUITES = (
    ("Hot auction sweep", "windows-distributed-hot", 8),
    ("Hot auction repeat", "windows-distributed-confirm-hot", 4),
    ("Many auctions sweep", "windows-distributed-many", 8),
    ("Many auctions repeat", "windows-distributed-confirm-many", 4),
    ("Fan-out 100 and 500 watchers", "windows-fanout", 18),
    ("Fan-out 1,000 watchers", "windows-fanout-fixed-rate", 9),
    ("Close spike", "windows-deadline-spike", 12),
    ("Leaderboard", "windows-leaderboard-paced", 18),
    ("Persistence throughput", "windows-durability", 15),
    ("Process crash recovery", "windows-durability-crashes", 15),
    ("Equal-size resources", "windows-storage-100k", 2),
    ("Archive capacity", "windows-archive-capacity", 5),
    ("Hybrid database outage", "windows-archive-outage", 2),
    ("PostgreSQL-only database outage", "windows-postgres-outage", 2),
    ("Watcher recovery from outage", "windows-outage-reconnect", 6),
)
REGRESSION = {
    "redis-streams-pytest": 72, "redis-pubsub-pytest": 72, "postgres-streams-pytest": 72,
    "redis-streams-browser": 1, "postgres-streams-browser": 1,
}
DOCS = ("README.md", "docs/GROUP_TESTING_HANDOFF.md", "docs/REPORT_ANALYSIS.md", "docs/IMPLEMENTATION_STATUS.md",
        "docs/EXPERIMENT_METHODOLOGY.md", "docs/RELIABILITY.md", "docs/ARCHITECTURE.md", "docs/LAPTOP_HANDOFF.md")
ANALYSIS = ("__init__.py", "analyse_handoff.py", "analyse_results.py", "generate_report.py",
            "lab.py", "report_leaderboard.py", "requirements.lock")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def under_results(path):
    relative = (ROOT / path).resolve().relative_to(ROOT)
    if not relative.is_relative_to(RESULTS):
        raise ValueError(f"Expected a path under {RESULTS}: {path}")
    return relative


def evidence_rows():
    for comparison, label, expected in SUITES:
        pattern = re.compile(rf"{re.escape(label)}-\d{{8}}-\d{{6}}(?:-[a-z0-9]+)?")
        candidates = []
        for suite in sorted((ROOT / RESULTS).iterdir()):
            if not pattern.fullmatch(suite.name):
                continue
            runs = []
            for path in sorted((suite / "raw").glob("*/manifest.json")):
                manifest = load(path)
                if label == "windows-fanout" and manifest.get("watchers") not in (100, 500):
                    continue
                runs.append((path, manifest))
            if len(runs) == expected and all(row["status"] == "completed" for _, row in runs):
                candidates.append((suite, runs))
        if len(candidates) != 1:
            raise ValueError(f"{label}: expected one complete suite, found {len(candidates)}. Use --evidence-index to select exact runs.")
        suite, runs = candidates[0]
        report = suite / ("report.md" if label == "windows-leaderboard-paced" else "reports/report.md")
        for path, manifest in runs:
            yield {"comparison": comparison, "suite": suite.name, "run": path.parent.name,
                   "git_commit": manifest["git_commit"],
                   **{key: manifest.get(key) for key in ("engine", "event_mode", "persistence", "repetition", "seed")},
                   "manifest": path.relative_to(ROOT).as_posix(),
                   "metrics": path.with_name("metrics.json").relative_to(ROOT).as_posix(),
                   "report": report.relative_to(ROOT).as_posix(),
                   "archived_patch": (suite / "source.patch").relative_to(ROOT).as_posix()}


def package(regression, output, index):
    regression = under_results(regression)
    output = under_results(output)
    if (ROOT / output).exists():
        raise FileExistsError(output)
    if index:
        with (ROOT / index).open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
    else:
        rows = list(evidence_rows())
    if len(rows) != sum(count for _, _, count in SUITES):
        raise ValueError("Expected 128 selected benchmark trials")

    suites = {regression}
    for row in rows:
        suite = under_results(RESULTS / row["suite"])
        suites.add(suite)
        for field in ("manifest", "metrics", "report", "archived_patch"):
            path = under_results(Path(row[field]))
            if not path.is_relative_to(suite) or not (ROOT / path).is_file():
                raise ValueError(f"Missing or misplaced {field}: {path}")
        manifest = load(ROOT / row["manifest"])
        if manifest["status"] != "completed" or manifest["git_commit"] != row["git_commit"]:
            raise ValueError(f"Unexpected run manifest: {row['manifest']}")

    for name, count in REGRESSION.items():
        root = ET.parse(ROOT / regression / f"{name}.xml").getroot()
        suites_xml = list(root.iter("testsuite"))
        totals = tuple(sum(int(s.attrib.get(key, 0)) for s in suites_xml) for key in ("tests", "errors", "failures", "skipped"))
        if totals != (count, 0, 0, 0):
            raise ValueError(f"{name}: expected {count} passing tests, got {totals}")

    revision = git("rev-parse", "HEAD").decode().strip()
    patch = git("diff", "HEAD", "--binary", "--")
    index_path = (regression / "evidence_index.csv").as_posix()
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    destination = ROOT / output
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
    try:
        with ZipFile(staged, "x", ZIP_DEFLATED) as archive:
            archive.writestr("START-HERE.txt",
                             f"Source base: {revision}\nRead docs/REPORT_ANALYSIS.md to regenerate figures "
                             "and write the report using this ZIP alone.\n"
                             "Read docs/GROUP_TESTING_HANDOFF.md to rerun the benchmarks.\n"
                             f"Evidence index: {index_path}\n")
            archive.writestr("source.patch", patch)
            archive.write(ROOT / "benchmarks/Dockerfile.handoff", "analysis-bundle/Dockerfile")
            for name in ANALYSIS:
                archive.write(ROOT / "benchmarks" / name, f"analysis-bundle/benchmarks/{name}")
            for entry in git("ls-files", "--others", "--exclude-standard", "-z", "--", "benchmarks", "scripts", "docs").split(b"\0"):
                if entry:
                    path = Path(entry.decode())
                    if path.suffix in {".py", ".ps1", ".yml", ".md"} and not (ROOT / path).is_symlink():
                        archive.write(ROOT / path, (Path("untracked-source") / path).as_posix())
            for doc in DOCS:
                archive.write(ROOT / doc, doc)
            for suite in sorted(suites):
                for path in sorted((ROOT / suite).rglob("*")):
                    relative = path.relative_to(ROOT).as_posix()
                    if (path.is_file() and not path.is_symlink() and not path.name.startswith(".env")
                            and not path.name.endswith(".zip") and relative != index_path):
                        archive.write(path, relative)
            archive.writestr(index_path, buffer.getvalue())
            archive.writestr("evidence_index.csv", buffer.getvalue())
        with ZipFile(staged) as archive:
            if archive.testzip() is not None:
                raise RuntimeError("ZIP validation failed")
        staged.rename(destination)
    finally:
        staged.unlink(missing_ok=True)
    print(f"{destination} ({destination.stat().st_size / 1024**2:.1f} MiB, {len(rows)} trials)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--regression", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--evidence-index", type=Path, help="Select the exact original suites and runs")
    args = parser.parse_args()
    try:
        package(args.regression, args.output, args.evidence_index)
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
