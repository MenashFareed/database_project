"""Measure how quickly PostgreSQL archival catches up with scheduled Redis bids."""
# ruff: noqa: E402

import argparse
from collections import Counter
from contextlib import ExitStack
import csv
import gzip
import json
from pathlib import Path
import time
from uuid import uuid4

from benchmarks.run_experiments import distribution

import gevent
from gevent.event import Event
from gevent.queue import Queue

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, git_commit, utc_now, write_json
from benchmarks.run_storage import drain, request_id, sql, verify


PREFIXES = """
SELECT json_build_object(
    'now_ms', floor(extract(epoch FROM statement_timestamp()) * 1000),
    'prefixes', COALESCE(json_object_agg(auction_id, verified_sequence), '{}'::json),
    'warnings', count(warning))
FROM archive_reconciliation
"""


def sample_backlog(lab, auctions, clock, state, accepted, stop, path):
    columns = ("phase", "elapsed_seconds", "offered", "acknowledged", "archived_prefix", "acknowledged_backlog", "oldest_unarchived_ms")
    samples = []
    next_log = 0
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        while not stop.is_set():
            elapsed = time.monotonic() - clock
            counts = [len(timestamps) for timestamps in accepted]
            phase, offered = state["phase"], state["offered"]
            observed = json.loads(sql(lab, PREFIXES))
            if observed["warnings"]:
                raise RuntimeError("Archive worker recorded an integrity warning")
            prefixes = [observed["prefixes"].get(auction, 0) for auction in auctions]
            outstanding = [(index, prefix) for index, prefix in enumerate(prefixes) if prefix < counts[index]]
            oldest = min((accepted[index][prefix] for index, prefix in outstanding), default=None)
            row = {"phase": phase, "elapsed_seconds": round(elapsed, 3), "offered": offered,
                   "acknowledged": sum(counts), "archived_prefix": sum(prefixes),
                   "acknowledged_backlog": sum(counts[index] - prefix for index, prefix in outstanding),
                   "oldest_unarchived_ms": max(0, observed["now_ms"] - oldest) if oldest is not None else 0}
            writer.writerow(row)
            output.flush()
            samples.append(row)
            if elapsed >= next_log:
                print(f"  {phase} {elapsed:.0f}s: {row['acknowledged']:,} acknowledged, {row['acknowledged_backlog']:,} awaiting SQL", flush=True)
                next_log = elapsed + 30
            stop.wait(timeout=2)
    return samples


def offer(base_url, auctions, tokens, args, rate, clock, state, accepted, path):
    arrivals = Counter()
    queues = [Queue() for _ in tokens]
    with ExitStack() as sessions, gzip.open(path, "wt", newline="", encoding="utf-8") as journal:
        writer = csv.writer(journal)
        writer.writerow(("auction_index", "sequence", "request_id", "scheduled_seconds", "sent_seconds", "ack_seconds", "event_ms", "status"))
        clients = [sessions.enter_context(AuctionClient(base_url)) for _ in tokens]

        def bid_lane(lane):
            while (ordinal := queues[lane].get()) is not None:
                sequence, index = divmod(ordinal, len(auctions))
                sequence += 1
                bid_id = request_id(args.seed, index, sequence)
                amount = 1000 + sequence * 25
                sent = time.monotonic() - clock
                state["sent_in_window"] += sent < args.seconds
                arrivals[round(max(0, sent - ordinal / rate) * 1000, 1)] += 1
                status = event_ms = None
                try:
                    response = clients[lane].bid(auctions[index], amount, bid_id, tokens[lane])
                    status = response.status_code
                    body = response.json()
                    if status != 200 or body.get("outcome") != "accepted" or body.get("replayed") or body.get("sequence") != sequence:
                        raise RuntimeError(f"Auction {index}, sequence {sequence}: HTTP {status} {body.get('outcome')}")
                    event_ms = body["occurred_at_ms"]
                    accepted[index].append(event_ms)
                    state["accepted_in_window"] += time.monotonic() - clock < args.seconds
                finally:
                    writer.writerow((index, sequence, str(bid_id), round(ordinal / rate, 6), round(sent, 6),
                                     round(time.monotonic() - clock, 6), event_ms, status))

        workers = [gevent.spawn(bid_lane, lane) for lane in range(len(tokens))]
        failure = Event()
        for worker in workers:
            worker.link_exception(lambda _: failure.set())
        try:
            for ordinal in range(rate * args.seconds):
                if failure.wait(timeout=max(0, clock + ordinal / rate - time.monotonic())):
                    next(worker for worker in workers if worker.exception is not None).get()
                state["offered"] += 1
                queues[(ordinal % len(auctions)) % len(tokens)].put(ordinal)
            for queue in queues:
                queue.put(None)
            if len(gevent.joinall(workers, timeout=30, raise_error=True)) != len(workers):
                raise TimeoutError("Scheduled bid lanes did not finish")
        finally:
            gevent.killall(workers)
    return distribution(arrivals)


def summarize(samples, seconds, rate):
    measured = [row for row in samples if 0 <= row["elapsed_seconds"] <= seconds]
    tail = [row for row in measured if row["elapsed_seconds"] >= seconds / 2]
    if len(tail) < 2:
        raise RuntimeError("Too few backlog samples in the second half of the offered-load window")
    times = [r["elapsed_seconds"] for r in tail]
    queue_depths = [r["acknowledged_backlog"] for r in tail]
    mean_time, mean_depth = sum(times) / len(times), sum(queue_depths) / len(queue_depths)
    slope = sum((t - mean_time) * (q - mean_depth) for t, q in zip(times, queue_depths, strict=True)) / sum(
        (t - mean_time) ** 2 for t in times)
    return {"backlog_slope_bids_per_second": slope, "growing_backlog": slope > rate * 0.05,
            "tail_archive_bids_per_second": (tail[-1]["archived_prefix"] - tail[0]["archived_prefix"]) / (times[-1] - times[0]),
            "peak_backlog": max(r["acknowledged_backlog"] for r in samples),
            "peak_oldest_unarchived_ms": max(r["oldest_unarchived_ms"] for r in samples),
            "backlog_samples": len(samples), "second_half_samples": len(tail)}


def run_trial(args, rate, repetition):
    run_id = uuid4().hex[:12]
    directory = args.output / run_id
    expected = rate * args.seconds
    manifest = {"id": run_id, "experiment": "archive_capacity", "engine": "redis", "event_mode": "streams",
                "persistence": "aof_everysec", "auctions": args.auctions, "workers": args.workers, "seed": args.seed,
                "offered_rate": rate, "measurement_seconds": args.seconds, "repetition": repetition, "expected_bids": expected,
                "created_at": utc_now(), "git_commit": git_commit(), "status": "running"}
    write_json(directory / "manifest.json", manifest)
    try:
        with ComposeLab("redis", "streams", "aof_everysec") as lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            admin = client.login("demo_admin")
            tokens = [client.login(f"bidder_{index:03}") for index in range(1, args.workers + 1)]
            auctions = [client.create(admin, f"Archive capacity lot {index:04}")["id"] for index in range(args.auctions)]
            visible = client.http.get("/api/auctions", params={"status": "open"}).raise_for_status().json()
            if {a["id"] for a in visible} != set(auctions) or any(a["bid_count"] for a in visible):
                raise RuntimeError("Expected the complete empty auction fixture")
            manifest["verified_open_auctions"] = len(visible)
            write_json(directory / "manifest.json", manifest)
            clock = time.monotonic() + 4
            state, stop = {"phase": "offered", "offered": 0, "sent_in_window": 0, "accepted_in_window": 0}, Event()
            accepted = [[] for _ in auctions]
            monitor = gevent.spawn(sample_backlog, lab, auctions, clock, state, accepted, stop, directory / "archive_samples.csv")
            try:
                pacing = offer(lab.base_url, auctions, tokens, args, rate, clock, state, accepted, directory / "bid_journal.csv.gz")
                elapsed = time.monotonic() - clock
                if sum(map(len, accepted)) != expected:
                    raise RuntimeError("Accepted count did not match scheduled bids")
                state["phase"] = "drain"
                print(f"  {expected:,} acknowledged; waiting for PostgreSQL and Redis consumer group", flush=True)
                drain_seconds = drain(lab, client, expected, args.drain_timeout, directory, time.monotonic())
            finally:
                stop.set()
                samples = monitor.get(timeout=30)
            verified = verify(lab, client, auctions, args, directory, expected_counts=[len(values) for values in accepted])
            results = {**summarize(samples, args.seconds, rate), "accepted": verified,
                       "accepted_per_second": state["accepted_in_window"] / args.seconds,
                       "actual_offered_per_second": state["sent_in_window"] / args.seconds, "archive_drain_seconds": drain_seconds,
                       "pacing_p99_ms": pacing["p99"], "pacing_max_ms": pacing["max"],
                       "pacing_verified": pacing["p99"] <= 100 and pacing["max"] <= 500 and elapsed <= args.seconds + 1}
            write_json(directory / "metrics.json", results)
        manifest["status"] = "completed"
        return results
    except Exception as error:
        manifest.update(status="failed", error=str(error))
        raise
    finally:
        manifest["finished_at"] = utc_now()
        write_json(directory / "manifest.json", manifest)


def boundary_rates(results):
    eligible = sorted(rate for rate, result in results.items() if result["pacing_verified"])
    if len(eligible) < 2:
        return []
    growing = next((index for index, rate in enumerate(eligible) if results[rate]["growing_backlog"]), len(eligible) - 1)
    start = max(0, growing - 1)
    return eligible[start:start + 2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rates", type=int, nargs="+", default=[400, 650, 850])
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--auctions", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=64)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--drain-timeout", type=int, default=900)
    parser.add_argument("--repeat-boundary", action="store_true")
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    if not 1 <= args.workers <= min(100, args.auctions) or not 1 <= args.auctions <= 1000 or args.seconds < 12 or any(rate <= 0 for rate in args.rates) or args.drain_timeout <= 0:
        parser.error("Use positive rates and drain time, at least 12 seconds, and 1–100 workers for up to 1,000 auctions")
    results, failures = {}, 0
    planned = [(rate, 1) for rate in sorted(set(args.rates))]
    for rate, repetition in planned:
        print(f"Archive capacity: {rate} bids/s for {args.seconds}s, repetition {repetition}", flush=True)
        try:
            result = run_trial(args, rate, repetition)
            if repetition == 1:
                results[rate] = result
            failures += not result["pacing_verified"]
        except Exception as error:
            failures += 1
            print(f"Trial failed: {error}", flush=True)
        if args.repeat_boundary and repetition == 1 and rate == max(args.rates):
            boundary = boundary_rates(results)
            write_json(args.output.parent / "boundary_selection.json", {"selected_rates": boundary, "screening": results})
            print(f"Repeating rates near the observed transition: {boundary}", flush=True)
            planned.extend((selected, 2) for selected in boundary)
            failures += not boundary
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
