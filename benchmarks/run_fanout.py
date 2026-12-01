"""Measure live delivery to concurrent viewers of one isolated auction."""
# ruff: noqa: E402

import argparse
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass, field
from importlib.metadata import version
import json
from pathlib import Path
from random import Random
import time
from uuid import uuid4

# Reuse the benchmark's cooperative socket setup before importing HTTP clients.
from benchmarks.run_experiments import csv_rows, distribution

import gevent
from gevent.event import AsyncResult, Event
from gevent.lock import Semaphore
from gevent.queue import Queue
import httpx
import websocket

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, git_commit, utc_now, write_json
from benchmarks.resource_monitor import monitor


MODES = {"pubsub": "redis", "streams": "redis", "sql": "postgres"}


@dataclass
class Watcher:
    event_type: str = "bid_accepted"
    setup: AsyncResult = field(default_factory=AsyncResult)
    received: dict = field(default_factory=dict)
    duplicates: Counter = field(default_factory=Counter)
    out_of_order: Counter = field(default_factory=Counter)
    failure: str = ""
    last_event: dict | None = None

    def listen(self, client, auction_id, handshakes):
        connection = None
        highest_sequence = 0
        try:
            with handshakes:
                connection = client.websocket(auction_id, timeout=5)
                if json.loads(connection.recv())["type"] != "snapshot":
                    raise ValueError("Expected initial snapshot")
                self.setup.set(True)
            while True:
                try:
                    raw = connection.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                arrived = time.time_ns() / 1e6
                if not raw:
                    self.failure = "socket_closed"
                    return
                message = json.loads(raw)
                if message["type"] != "event" or message["event"]["type"] != self.event_type:
                    continue
                event = message["event"]
                self.last_event = event
                if event["auction_id"] != auction_id:
                    raise ValueError("Received bid for another auction")
                sequence = event["sequence"]
                if sequence in self.received:
                    self.duplicates[sequence] += 1
                else:
                    if sequence < highest_sequence:
                        self.out_of_order[sequence] += 1
                    highest_sequence = max(highest_sequence, sequence)
                    self.received[sequence] = round(arrived - event["occurred_at_ms"], 1)
        except (OSError, ValueError, KeyError, websocket.WebSocketException) as error:
            self.failure = type(error).__name__
        finally:
            if not self.setup.ready():
                self.setup.set(False)
            if connection is not None:
                connection.shutdown()


def send_bids(clients, auction, bidder, first, count, rate, phase):
    def submit(index, deadline):
        client = clients.get()
        sent = time.monotonic()
        request_id = uuid4()
        row = {"phase": phase, "index": index, "request_id": str(request_id),
               "start_delay_ms": round((sent - deadline) * 1000, 3)}
        try:
            result = client.bid(auction["id"], auction["starting_price_cents"] + index * auction["minimum_increment_cents"],
                                request_id, bidder)
            row["status"] = result.status_code
            body = result.json()
            if result.is_success and body.get("outcome") == "accepted" and not body.get("replayed"):
                row["sequence"] = body["sequence"]
            else:
                row["error"] = body.get("outcome") or "unexpected_response"
        except (httpx.HTTPError, ValueError, KeyError) as error:
            row["error"] = type(error).__name__
        finally:
            clients.put(client)
        row["http_ms"] = round((time.monotonic() - sent) * 1000, 3)
        return row

    started = time.monotonic()
    tasks = []
    try:
        for offset in range(count):
            deadline = started + offset / rate
            gevent.sleep(max(0, deadline - time.monotonic()))
            tasks.append(gevent.spawn(submit, first + offset, deadline))
        completed = gevent.joinall(tasks, timeout=20, raise_error=True)
        if len(completed) != count:
            raise TimeoutError("Bid submissions did not finish after the scheduled window")
        return [task.value for task in tasks]
    finally:
        gevent.killall(tasks)


def tabulate(watchers, measured, directory):
    sequences = {row["sequence"] for row in measured if "sequence" in row}
    histogram = Counter()
    rows = []
    for index, watcher in enumerate(watchers, 1):
        received = sequences.intersection(watcher.received)
        latency = Counter(watcher.received[sequence] for sequence in received)
        histogram.update(latency)
        rows.append({"watcher": index, "ready": bool(watcher.setup.value), "failure": watcher.failure,
                     "received": len(received), "missed": len(sequences - received),
                     "duplicate": sum(watcher.duplicates[s] for s in received),
                     "out_of_order": sum(watcher.out_of_order[s] for s in received), **distribution(latency)})
    csv_rows(directory / "watchers.csv", rows)
    csv_rows(directory / "delivery_histogram.csv", (
        {"milliseconds": elapsed, "count": count} for elapsed, count in sorted(histogram.items())
    ))
    return {"accepted_bids": len(sequences), "expected_deliveries": len(sequences) * len(watchers),
            "unique_deliveries": sum(histogram.values()), "missed_deliveries": sum(row["missed"] for row in rows),
            "duplicate_deliveries": sum(row["duplicate"] for row in rows),
            "out_of_order_deliveries": sum(row["out_of_order"] for row in rows),
            "negative_latency_samples": sum(count for elapsed, count in histogram.items() if elapsed < 0),
            "delivery_latency_ms": distribution(histogram)}


def measure(lab, client, bid_clients, auction, bidder, args, target, directory):
    watchers = [Watcher() for _ in range(target)]
    handshakes = Semaphore(50)
    resources, monitor_errors = [], []
    stop = Event()
    tasks = [gevent.spawn(watcher.listen, client, auction["id"], handshakes) for watcher in watchers]
    resource_task = None
    try:
        gevent.wait([watcher.setup for watcher in watchers], timeout=30)
        for watcher, task in zip(watchers, tasks, strict=True):
            if not watcher.setup.ready():
                watcher.failure = "setup_timeout"
                task.kill()
        warming = time.monotonic()
        warmup = send_bids(bid_clients, auction, bidder, 1, args.rate * 2, args.rate, "warmup")
        gevent.sleep(max(0, warming + 2 - time.monotonic()))
        active_start = sum(not task.ready() for task in tasks)
        cpu_start, started = time.process_time(), time.monotonic()
        resource_task = gevent.spawn(monitor, lab, stop, resources, monitor_errors, 1, False)
        measured = send_bids(bid_clients, auction, bidder, len(warmup) + 1, args.rate * args.seconds, args.rate, "measured")
        gevent.sleep(max(0, args.seconds - (time.monotonic() - started)))
        window = time.monotonic() - started
        cpu = 100 * (time.process_time() - cpu_start) / window
        stop.set()
        gevent.sleep(2)
        active_end = sum(not task.ready() for task in tasks)
    finally:
        stop.set()
        gevent.killall([*tasks, *([resource_task] if resource_task is not None else [])])
    csv_rows(directory / "bids.csv", [*warmup, *measured])
    csv_rows(directory / "resources.csv", resources)
    write_json(directory / "monitor_errors.json", monitor_errors)
    ready = sum(bool(watcher.setup.value) for watcher in watchers)
    return {**tabulate(watchers, measured, directory), "watchers_ready": ready,
            "watchers_at_start": active_start, "watchers_at_end": active_end,
            "setup_failures": target - ready, "dropped_connections": ready - active_end,
            "attempted_bids": len(measured), "bid_errors": sum("error" in row for row in measured),
            "offered_bid_span_seconds": (len(measured) - 1) / args.rate
            + (measured[-1]["start_delay_ms"] - measured[0]["start_delay_ms"]) / 1000,
            "warmup_bid_errors": sum("error" in row for row in warmup),
            "max_bid_start_delay_ms": max(row["start_delay_ms"] for row in measured),
            "observed_seconds": window, "load_generator_cpu_percent_of_one_core": cpu,
            "monitor_errors": len(monitor_errors)}


def run_trial(mode, target, repetition, args, suite):
    engine = MODES[mode]
    persistence = "aof_everysec" if engine == "redis" else "wal_sync"
    run_id = uuid4().hex[:12]
    directory = args.output / run_id
    manifest = {"id": run_id, "suite": suite, "experiment": "fanout", "engine": engine,
                "event_mode": mode, "persistence": persistence, "watchers": target, "bid_rate": args.rate,
                "measurement_seconds": args.seconds, "warmup_seconds": 2, "drain_seconds": 2,
                "repetition": repetition, "seed": args.seed, "git_commit": git_commit(),
                "created_at": utc_now(), "status": "running", "websocket_client": version("websocket-client")}
    write_json(directory / "manifest.json", manifest)
    try:
        with ComposeLab(engine, mode, persistence) as lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            auction = client.create(client.login("demo_admin"), "Live fan-out experiment")
            manifest["auction_id"] = auction["id"]
            write_json(directory / "manifest.json", manifest)
            bidder = client.login("bidder_001")
            with ExitStack() as sessions:
                bid_clients = Queue()
                for _ in range(8):
                    # Each greenlet exclusively borrows its HTTP connection pool.
                    bid_clients.put(sessions.enter_context(AuctionClient(lab.base_url)))
                results = measure(lab, client, bid_clients, auction, bidder, args, target, directory)
            results["delivery_verified"] = not any(results[key] for key in (
                "setup_failures", "dropped_connections", "missed_deliveries", "duplicate_deliveries",
                "out_of_order_deliveries", "bid_errors", "warmup_bid_errors",
            ))
            results["pacing_verified"] = results["max_bid_start_delay_ms"] < 1000 / args.rate
            write_json(directory / "metrics.json", results)
        manifest["status"] = "completed"
        return results
    except Exception as error:
        manifest.update(status="failed", error=str(error))
        raise
    except KeyboardInterrupt:
        manifest.update(status="interrupted", error="Interrupted by operator")
        raise
    finally:
        manifest["finished_at"] = utc_now()
        write_json(directory / "manifest.json", manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watchers", type=int, nargs="+", default=[100])
    parser.add_argument("--rate", type=int, default=5)
    parser.add_argument("--seconds", type=int, default=12)
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    parser.add_argument("--verify", action="store_true", help="Require full delivery and steady bid pacing")
    args = parser.parse_args()
    if any(not 1 <= count <= 1000 for count in args.watchers) or not all(
        value > 0 for value in (args.rate, args.seconds, args.repetitions)
    ):
        parser.error("watcher counts must be 1–1000 and rate, seconds, and repetitions must be positive")
    suite = uuid4().hex[:12]
    failures = 0
    for target in dict.fromkeys(args.watchers):
        for repetition in range(1, args.repetitions + 1):
            modes = list(MODES)
            Random(args.seed + target + repetition).shuffle(modes)
            for mode in modes:
                print(f"Fan-out {mode}, {target} watchers, repetition {repetition}", flush=True)
                try:
                    results = run_trial(mode, target, repetition, args, suite)
                    if args.verify and not (results["delivery_verified"] and results["pacing_verified"]):
                        raise RuntimeError("Fan-out verification did not meet the requested load or delivery criteria")
                except Exception as error:
                    failures += 1
                    print(f"Trial failed verification or execution: {error}", flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
