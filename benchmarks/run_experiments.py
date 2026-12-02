"""Provision and measure isolated Locust trials without sharing active auction state."""
# ruff: noqa: E402
# Patch socket and subprocess operations before Locust starts its greenlets.

import os

from gevent import monkey

os.environ.setdefault("LOCUST_SKIP_MONKEY_PATCH", "1")
monkey.patch_all(thread=False)

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import asdict, dataclass
from importlib.metadata import version
from itertools import product
import json
from pathlib import Path
from random import Random
import time
from uuid import uuid4

from locust.env import Environment
import gevent
from gevent.event import Event
import websocket

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, git_commit, utc_now, wait_until, write_json
from benchmarks.locustfile import Bidder, BUSINESS_REJECTIONS, Workload
from benchmarks.resource_monitor import monitor
from benchmarks.workload_shapes import Traffic

ENGINES = ("redis", "postgres")
EVENT_MODES = ("streams", "pubsub")
PERSISTENCE = ("none", "rdb", "aof_everysec", "aof_always")


@dataclass(frozen=True)
class Trial:
    engine: str
    clients: int
    contention: str
    traffic: str
    repetition: int
    seed: int
    warmup_seconds: float
    measurement_seconds: float
    event_mode: str
    persistence: str
    experiment: str
    auction_count: int = 100
    workers: int = 1
    matched_budget: bool = False


def trials(args):
    engines = [args.engine] if args.engine else ENGINES
    if args.preset == "full":
        clients, contention, patterns, repetitions, warmup, measured = (10, 50, 100, 250), ("high", "low"), ("steady", "burst"), 3, 30, 120
    elif args.preset == "quick":
        clients, contention, patterns, repetitions, warmup, measured = (10,), ("high",), ("steady",), 1, 2, 6
    else:
        clients, contention, patterns, repetitions, warmup, measured = (50,), ("high",), ("steady",), 3, 30, 120
    settings = product(
        args.client_levels or ([args.clients] if args.clients else clients),
        [args.contention] if args.contention else (("low",) if args.auctions is not None else contention),
        [args.traffic] if args.traffic else patterns,
        range(1, (args.repetitions or repetitions) + 1),
    )
    result = []
    for index, (client_count, target, pattern, repeat) in enumerate(settings):
        mode = args.event_mode or "streams"
        persistence = args.persistence or "aof_everysec"
        variants = [(engine, mode, persistence) if engine == "redis" else
                    (engine, "sql", "wal_sync" if args.matched_budget else "none") for engine in engines]
        if args.preset in ("persistence", "durability"):
            variants = [("redis", mode, option) for option in PERSISTENCE]
            if args.preset == "durability":
                variants.append(("postgres", "sql", "wal_sync"))
        elif args.preset == "events":
            variants = [("redis", option, persistence) for option in EVENT_MODES]
        Random(args.seed + index).shuffle(variants)
        for engine, mode, persistence in variants:
            result.append(Trial(
                engine, client_count, target, pattern, repeat, args.seed + index,
                args.warmup if args.warmup is not None else warmup,
                args.duration if args.duration is not None else measured,
                mode, persistence, args.preset, args.auctions or 100, args.workers, args.matched_budget,
            ))
    return result


class Samples:
    def __init__(self):
        self.measuring = False
        self.wall_start = None
        self.stop_at = None
        self.counts = Counter()
        self.histograms = defaultdict(Counter)
        self.auction_activity = defaultdict(Counter)

    def point(self, label, milliseconds):
        self.histograms[label][round(milliseconds, 1)] += 1

    def request_started(self, method):
        if self.measuring and (self.stop_at is None or time.monotonic() < self.stop_at):
            self.counts[f"offered_{method}"] += 1

    def request(self, request_type, response_time, exception, start_time, context=None, **_unused):
        if not self.measuring or start_time < self.wall_start or (self.stop_at is not None and time.monotonic() >= self.stop_at):
            return
        self.counts["requests"] += 1
        context = context or {}
        auction_id = context.get("auction_id")
        if auction_id:
            self.auction_activity[auction_id][request_type.lower()] += 1
        self.point("http", response_time)
        self.point(f"http_{request_type.lower()}", response_time)
        if exception:
            self.counts["system_errors"] += 1
        if request_type != "POST":
            return
        self.counts["bid_requests"] += 1
        outcome = context.get("outcome")
        if outcome == "accepted" and not context.get("replayed"):
            self.counts["accepted"] += 1
            if auction_id:
                self.auction_activity[auction_id]["accepted"] += 1
            self.point("accepted_http", response_time)
            ack = context.get("database_ack_ms")
            if isinstance(ack, (int, float)):
                self.point("database_ack", ack)
        elif outcome in BUSINESS_REJECTIONS:
            self.counts["rejected"] += 1
            self.point("rejected_http", response_time)
        elif context.get("replayed"):
            self.counts["replayed"] += 1


def observe_events(client, auction_id, samples, stop, ready):
    connection = client.websocket(auction_id)
    try:
        while not stop.is_set():
            try:
                message = json.loads(connection.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if message["type"] == "snapshot":
                ready.set()
            if message["type"] != "event" or not samples.measuring:
                continue
            event = message["event"]
            if event["type"] == "bid_accepted" and event["occurred_at_ms"] >= samples.wall_start * 1000:
                delay = time.time_ns() / 1e6 - event["occurred_at_ms"]
                samples.point("websocket", delay)
    finally:
        connection.close()


def distribution(histogram):
    count = sum(histogram.values())
    if not count:
        return {"samples": 0, "p50": None, "p95": None, "p99": None, "mean": None, "max": None}
    quantiles = {"p50": 0.5, "p95": 0.95, "p99": 0.99}
    running = 0
    total = 0
    values = {}
    for value, occurrences in sorted(histogram.items()):
        total += value * occurrences
        running += occurrences
        for percentile, fraction in quantiles.items():
            if running >= fraction * count:
                values.setdefault(percentile, value)
    return {"samples": count, **values, "mean": total / count, "max": max(histogram)}


def csv_rows(path, rows):
    rows = list(rows)
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(key for row in rows for key in row)))
        writer.writeheader()
        writer.writerows(rows)


def local_measurement(lab, client, trial, target_ids, tokens, samples):
    environment = Environment(user_classes=[Bidder], host=lab.base_url)
    environment.auction_workload = Workload(trial.seed, target_ids, tokens)
    environment.experiment_samples = samples
    environment.events.request.add_listener(samples.request)
    runner = environment.create_local_runner()
    stop = Event()
    viewer_ready = Event()
    events = gevent.spawn(observe_events, client, target_ids[0], samples, stop, viewer_ready)
    resources, system, arrival = [], [], []
    resource_task = None
    traffic = Traffic(trial.clients, trial.traffic, min(12, max(2, trial.measurement_seconds / 2)))
    try:
        if not viewer_ready.wait(timeout=8):
            events.get(timeout=0.1)
            raise TimeoutError("Instrumented WebSocket did not receive a snapshot")
        runner.start(trial.clients, spawn_rate=traffic.spawn_rate)
        wait_until(lambda: runner.user_count == trial.clients, timeout=30)
        gevent.sleep(trial.warmup_seconds)
        environment.stats.reset_all()
        before_cpu = time.process_time()
        start = time.monotonic()
        samples.wall_start = time.time()
        samples.measuring = True
        resource_task = gevent.spawn(monitor, lab, stop, resources, system, archive_heartbeat_only=trial.auction_count > 100)
        previous = None
        while (elapsed := time.monotonic() - start) < trial.measurement_seconds:
            if events.ready():
                events.get()
                raise RuntimeError("Instrumented WebSocket exited before measurement completed")
            goal = traffic.users_at(elapsed)
            if previous != goal:
                runner.start(goal, spawn_rate=traffic.spawn_rate)
                previous = goal
            arrival.append({
                "elapsed_seconds": round(elapsed, 4), "target_clients": goal,
                "active_clients": runner.user_count, **samples.counts,
            })
            gevent.sleep(max(0, min(0.5, trial.measurement_seconds - elapsed)))
        measured = time.monotonic() - start
        cpu = time.process_time() - before_cpu
    finally:
        samples.measuring = False
        stop.set()
        runner.quit()
        gevent.killall([task for task in (events, resource_task) if task is not None], block=True)
    return measured, resources, system, arrival, [100 * cpu / measured]


def measurement(lab, client, trial, target_ids, tokens, directory):
    samples = Samples()
    if trial.workers > 1:
        from benchmarks.locust_workers import distributed

        resources, system, arrival, worker_rows = distributed(lab, client, trial, target_ids, tokens, directory, samples)
        cpu = [row["cpu_percent"] for row in worker_rows]
        measured = trial.measurement_seconds
    else:
        measured, resources, system, arrival, cpu = local_measurement(lab, client, trial, target_ids, tokens, samples)
    csv_rows(directory / "arrivals.csv", arrival)
    csv_rows(directory / "resources.csv", resources)
    csv_rows(directory / "auction_coverage.csv", (
        {"auction_id": auction_id, "read_completions": samples.auction_activity[auction_id]["get"],
         "bid_completions": samples.auction_activity[auction_id]["post"],
         "accepted_bids": samples.auction_activity[auction_id]["accepted"]}
        for auction_id in target_ids
    ))
    write_json(directory / "system.json", system)
    csv_rows(directory / "latency_histograms.csv", (
        {"metric": label, "milliseconds": value, "count": count}
        for label, values in samples.histograms.items() for value, count in sorted(values.items())
    ))
    counts = {label: samples.counts[label] for label in (
        "requests", "bid_requests", "accepted", "rejected", "replayed", "system_errors", "offered_get", "offered_post",
    )}
    return {
        "observed_seconds": measured,
        "workload": "closed loop with read + bid and bounded wait",
        "websocket_observation": "one dedicated viewer on first workload auction, latency since database event timestamp",
        "counts": counts,
        "offered_requests_per_second": (counts["offered_get"] + counts["offered_post"]) / measured,
        "requests_per_second": counts["requests"] / measured,
        "bid_requests_per_second": counts["bid_requests"] / measured,
        "accepted_per_second": counts["accepted"] / measured,
        "load_generator_cpu_percent_of_one_core": sum(cpu),
        "peak_worker_cpu_percent_of_one_core": max(cpu),
        "auctions_read": sum(activity["get"] > 0 for activity in samples.auction_activity.values()),
        "auctions_bid_on": sum(activity["post"] > 0 for activity in samples.auction_activity.values()),
        "auctions_with_accepted_bids": sum(activity["accepted"] > 0 for activity in samples.auction_activity.values()),
        "latency_ms": {name: distribution(values) for name, values in samples.histograms.items()},
    }


def run_trial(trial, root, suite):
    run_id = uuid4().hex[:12]
    directory = root / run_id
    directory.mkdir(parents=True)
    manifest = {
        "id": run_id, "suite": suite, "created_at": utc_now(), **asdict(trial),
        "git_commit": git_commit(),
        "seeded_bidder_count": max(499, trial.clients),
        "load_generator_workers": trial.workers,
        "target_auctions": 1 if trial.contention == "high" else trial.auction_count,
        "packages": {name: version(name) for name in ("locust", "httpx", "websocket-client")},
        "status": "running",
    }
    write_json(directory / "manifest.json", manifest)
    try:
        overrides = ("leaderboard.yml",) if trial.matched_budget else ()
        lab = ComposeLab(trial.engine, trial.event_mode, trial.persistence, bidder_count=max(499, trial.clients), overrides=overrides)
        if trial.matched_budget:
            lab.env.update(LEADERBOARD_POSTGRES_CPUS="1" if trial.engine == "redis" else "3",
                           LEADERBOARD_POSTGRES_MEMORY="512m" if trial.engine == "redis" else "1280m",
                           BENCHMARK_LEADERBOARD="0")
        with lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            if trial.matched_budget:
                services = manifest["environment"]["containers"].values()
                if (sum(c["nano_cpus"] for c in services) != 5_500_000_000
                        or sum(c["memory_bytes"] for c in services) != 1792 * 1024**2):
                    raise RuntimeError("Expected matching stack limits of 5.5 CPUs and 1,792 MiB")
            if (trial.matched_budget or trial.persistence == "wal_sync") and manifest["environment"]["postgres_settings"][:2] != ["on", "on"]:
                raise RuntimeError("Expected PostgreSQL fsync and synchronous_commit to be on")
            manifest["environment"]["application_config"] = client.http.get("/api/config").raise_for_status().json()
            admin = client.login("demo_admin")
            tokens = [client.login(f"bidder_{index:03}") for index in range(1, trial.clients + 1)]
            manifest["verified_bidder_logins"] = len(tokens)
            write_json(directory / "manifest.json", manifest)
            random = Random(trial.seed)
            auctions = [
                client.create(admin, f"Experiment lot {index:03}", 500 + random.randrange(100) * 25)["id"]
                for index in range(1, trial.auction_count + 1)
            ]
            if trial.auction_count != 100:
                visible = client.http.get("/api/auctions", params={"status": "open"}).raise_for_status().json()
                if {auction["id"] for auction in visible} != set(auctions) or len(visible) != trial.auction_count:
                    raise RuntimeError("The open auction catalog did not match the fixture")
                manifest["verified_open_auctions"] = len(visible)
                write_json(directory / "manifest.json", manifest)
            results = measurement(lab, client, trial, auctions[:1] if trial.contention == "high" else auctions, tokens, directory)
            if trial.engine == "redis":
                manifest["environment"]["redis_persistence_final"] = lab.redis_persistence_status()
            write_json(directory / "metrics.json", results)
            manifest["status"] = "completed"
    except Exception as error:
        manifest["status"] = "failed"
        manifest["error"] = str(error)
        raise
    finally:
        manifest["finished_at"] = utc_now()
        write_json(directory / "manifest.json", manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=("quick", "full", "custom", "persistence", "events", "durability"), default="quick")
    parser.add_argument("--engine", choices=ENGINES)
    client_options = parser.add_mutually_exclusive_group()
    client_options.add_argument("--clients", type=int)
    client_options.add_argument("--client-levels", type=int, nargs="+")
    parser.add_argument("--contention", choices=("high", "low"))
    parser.add_argument("--auctions", type=int, help="Number of active auctions; defaults to 100")
    parser.add_argument("--traffic", choices=("steady", "burst"))
    parser.add_argument("--event-mode", choices=EVENT_MODES)
    parser.add_argument("--persistence", choices=PERSISTENCE)
    parser.add_argument("--seed", type=int, default=35127)
    parser.add_argument("--repetitions", type=int)
    parser.add_argument("--warmup", type=float)
    parser.add_argument("--duration", type=float)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--matched-budget", action="store_true")
    parser.add_argument("--list", action="store_true", help="Print runs without starting Docker")
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    if args.preset == "durability" and (args.engine or args.persistence or args.event_mode):
        parser.error("durability compares all four Redis policies and the synchronous PostgreSQL baseline")
    client_counts = args.client_levels or ([] if args.clients is None else [args.clients])
    if any(not 1 <= count <= 1000 for count in client_counts):
        parser.error("clients must be between 1 and 1000")
    if args.auctions is not None and not 1 <= args.auctions <= 1000:
        parser.error("auctions must be between 1 and 1000")
    if (args.warmup is not None and args.warmup < 0) or (args.duration is not None and args.duration <= 0) or (args.repetitions is not None and args.repetitions <= 0):
        parser.error("warmup must be nonnegative, duration and repetitions must be positive")
    planned = trials(args)
    if not 1 <= args.workers <= 16 or any(t.clients < args.workers or (args.workers > 1 and t.traffic != "steady") for t in planned):
        parser.error("Use 1–16 workers, at most one per client. Multiple workers require steady traffic.")
    failures = 0
    suite = uuid4().hex[:12]
    for index, trial in enumerate(planned, 1):
        print(f"[{index}/{len(planned)}] {trial}", flush=True)
        if not args.list:
            try:
                run_trial(trial, args.output, suite)
            except Exception as error:
                print(f"Trial failed: {error}", flush=True)
                failures += 1
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
