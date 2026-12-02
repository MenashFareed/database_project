"""Test deadline enforcement, winner selection, and close delivery during a bid burst."""
# ruff: noqa: E402

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
import json
from pathlib import Path
from random import Random
import time
from uuid import uuid4

from benchmarks.run_fanout import Watcher
from benchmarks.run_experiments import csv_rows, distribution

import gevent
from gevent.lock import Semaphore
import httpx

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, git_commit, utc_now, write_json


# The public API calculates each deadline separately. Create isolated fixtures
# through the same engines so every auction has exactly the same deadline.
CREATE_FIXTURES = """
import asyncio, json, sys
from app.main import app, sql_rows
from app.engines.postgres_engine import DB_TIME_MS

async def main():
    async with app.router.lifespan_context(app):
        state = app.state
        if state.redis is None:
            now = (await sql_rows(state, f'SELECT {DB_TIME_MS} AS now'))[0]['now']
        else:
            seconds, microseconds = await state.redis.time()
            now = seconds * 1000 + microseconds // 1000
        deadline = now + 6500
        auctions = []
        for index in range(int(sys.argv[1])):
            auctions.append(await state.engine.create(dict(
                name=f'Deadline spike {index + 1}', description='Synthetic benchmark auction',
                category='Experiment', starting_price_cents=1000, minimum_increment_cents=25,
                deadline_ms=deadline,
            )))
        print(json.dumps({'deadline_ms': deadline, 'auction_ids': [a['id'] for a in auctions]}))

asyncio.run(main())
"""


def submit(client, auction_id, token, phase, deadline_ms, offset_ms, amount):
    request_id = str(uuid4())
    sent = time.time_ns() / 1e6
    started = time.monotonic()
    actual_offset = sent - deadline_ms
    row = {"auction_id": auction_id, "request_id": request_id, "phase": phase,
           "amount_cents": amount, "scheduled_offset_ms": offset_ms,
           "actual_offset_ms": round(actual_offset, 3), "start_delay_ms": round(actual_offset - offset_ms, 3)}
    try:
        response = client.bid(auction_id, amount, request_id, token)
        row["status"] = response.status_code
        payload = response.json()
        outcome = payload.get("outcome")
        if response.status_code == 200 and outcome == "accepted" and not payload.get("replayed"):
            row.update(outcome=outcome, sequence=payload["sequence"], occurred_at_ms=payload["occurred_at_ms"])
        elif response.status_code == 409 and outcome in ("auction_closed", "bid_too_low"):
            row["outcome"] = outcome
        else:
            row.update(outcome="system_error", error=outcome or "unexpected_http_response")
    except (httpx.HTTPError, ValueError, KeyError) as error:
        row.update(outcome="system_error", error=type(error).__name__)
    row["http_ms"] = round((time.monotonic() - started) * 1000, 3)
    return row


def spike(auction_ids, deadline_ms, clients, tokens, seed):
    count = len(tokens)
    random = Random(seed)
    tasks = []
    try:
        with gevent.Timeout(40, TimeoutError("Clock did not reach the scheduled bid window")):
            for phase_index, phase in enumerate(("before", "after")):
                amounts = list(range(1 + phase_index * count, 1 + (phase_index + 1) * count))
                random.shuffle(amounts)
                for index, (token, amount) in enumerate(zip(tokens, amounts, strict=True)):
                    fraction = index / max(1, count - 1)
                    offset = (-400 + 385 * fraction) if phase == "before" else (15 + 385 * fraction)
                    # Recheck wall time after sleep. Docker Desktop can adjust its clock.
                    while (remaining := (deadline_ms + offset - time.time_ns() / 1e6) / 1000) > 0:
                        gevent.sleep(min(remaining, 0.1))
                    tasks.append(gevent.spawn(submit, clients[phase_index * count + index],
                        auction_ids[index % len(auction_ids)], token, phase, deadline_ms, round(offset, 3),
                        1000 + amount * 25))
        if len(gevent.joinall(tasks, timeout=20, raise_error=True)) != len(tasks):
            raise TimeoutError("Deadline spike bids did not finish")
        return [task.value for task in tasks]
    finally:
        gevent.killall(tasks)


def inspect_auction(auction_id, deadline, view, events, attempts):
    bids = [event for event in events if event["type"] == "bid_accepted"]
    closes = [event for event in events if event["type"] == "auction_closed"]
    close = closes[0] if closes else None
    ordered = [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    increasing = all(event["amount_cents"] >= previous + 25 for event, previous in zip(
        bids, [1000, *(event["amount_cents"] for event in bids)], strict=False,
    ))
    winner = max(bids, key=lambda event: event["amount_cents"], default=None)
    leader = winner["bidder_id"] if winner else None
    price = winner["amount_cents"] if winner else 1000
    snapshot_ok = view["status"] == "closed" and view["deadline_ms"] == deadline and view["bid_count"] == len(bids)
    winner_ok = bool(snapshot_ok and close and close == events[-1] and view["leader_id"] == leader
                     and view["current_price_cents"] == price and close["bidder_id"] == leader
                     and close["amount_cents"] == (price if winner else None)
                     and close["sequence"] == view["sequence"] and close["occurred_at_ms"] == view["closed_at_ms"])
    history = {event["request_id"]: (event["amount_cents"], event["sequence"], event["occurred_at_ms"]) for event in bids}
    receipts = {row["request_id"]: (row["amount_cents"], row["sequence"], row["occurred_at_ms"])
                for row in attempts if row["outcome"] == "accepted"}
    return {"auction_id": auction_id, "close_events": len(closes), "accepted_bids": len(bids),
            "late_accepted": sum(event["occurred_at_ms"] >= deadline for event in bids),
            "history_matches_receipts": len(history) == len(bids) and history == receipts,
            "ordered_history": ordered and increasing, "winner_matches": winner_ok, "winner_id": leader,
            "deadline_to_close_ms": close["occurred_at_ms"] - deadline if close else None}, close


def measure(client, auction_ids, deadline, clients, tokens, target_watchers, seed, directory):
    watchers = [(auction_ids[index % len(auction_ids)], Watcher(event_type="auction_closed"))
                for index in range(target_watchers)]
    handshakes = Semaphore(50)
    tasks = [gevent.spawn(watcher.listen, client, auction, handshakes) for auction, watcher in watchers]
    try:
        readiness_seconds = max(0, (deadline - time.time_ns() / 1e6 - 900) / 1000)
        gevent.wait([watcher.setup for _, watcher in watchers], timeout=readiness_seconds)
        if not all(watcher.setup.value for _, watcher in watchers) or time.time_ns() / 1e6 >= deadline - 400:
            raise RuntimeError("Watchers did not receive snapshots before the bid window")
        bids = spike(auction_ids, deadline, clients, tokens, seed)
        csv_rows(directory / "bids.csv", bids)
        gevent.sleep(2)
    finally:
        gevent.killall(tasks)

    by_auction = defaultdict(list)
    for bid in bids:
        by_auction[bid["auction_id"]].append(bid)
    results, histories, winner_events = [], {}, {}
    for auction in auction_ids:
        view = client.snapshot(auction)
        events = client.http.get(f"/api/auctions/{auction}/events", params={"limit": 500}).raise_for_status().json()
        result, close = inspect_auction(auction, deadline, view, events, by_auction[auction])
        results.append(result)
        histories[auction] = {"snapshot": view, "events": events}
        winner_events[auction] = close
    write_json(directory / "history.json", histories)
    csv_rows(directory / "auctions.csv", results)

    viewers = []
    for index, (auction, watcher) in enumerate(watchers, 1):
        close = winner_events[auction]
        matches = close is not None and watcher.last_event == close
        lag = watcher.received[close["sequence"]] if matches else None
        viewers.append({"watcher": index, "auction_id": auction, "matches_close": matches,
                        "close_to_viewer_ms": lag, "deadline_to_viewer_ms": round(lag + close["occurred_at_ms"] - deadline, 1)
                        if lag is not None else None, "extra_close_frames": sum(watcher.duplicates.values())
                        + max(0, len(watcher.received) - 1), "failure": watcher.failure})
    csv_rows(directory / "watchers.csv", viewers)
    late = [row for row in bids if row["actual_offset_ms"] >= 0]
    outcomes = Counter(row["outcome"] for row in bids)
    return {
        "attempted": len(bids), "accepted": outcomes["accepted"], "bid_too_low": outcomes["bid_too_low"],
        "rejected_closed": outcomes["auction_closed"], "system_errors": outcomes["system_error"],
        "actual_pre_deadline_bids": len(bids) - len(late), "actual_post_deadline_bids": len(late),
        "pre_deadline_sent_rejected_closed": sum(row["actual_offset_ms"] < 0 and row["outcome"] == "auction_closed" for row in bids),
        "post_deadline_sent_rejected_closed": sum(row["outcome"] == "auction_closed" for row in late),
        "phase_crossovers": sum((row["phase"] == "before") != (row["actual_offset_ms"] < 0) for row in bids),
        "max_start_delay_ms": max(row["start_delay_ms"] for row in bids),
        "late_accepted": sum(row["late_accepted"] for row in results),
        "bad_close_count": sum(row["close_events"] != 1 for row in results),
        "wrong_winners": sum(not row["winner_matches"] for row in results),
        "history_mismatches": sum(not row["ordered_history"] or not row["history_matches_receipts"] for row in results),
        "early_closes": sum(row["deadline_to_close_ms"] is not None and row["deadline_to_close_ms"] < 0 for row in results),
        "missed_or_wrong_viewer_closes": sum(not row["matches_close"] for row in viewers),
        "extra_viewer_closes": sum(row["extra_close_frames"] for row in viewers),
        "viewer_socket_failures": sum(bool(row["failure"]) for row in viewers),
        "http_latency_ms": distribution(Counter(round(row["http_ms"], 1) for row in bids)),
        **{metric: distribution(Counter(row[metric] for row in data if row[metric] is not None))
           for data, metric in ((results, "deadline_to_close_ms"), (viewers, "close_to_viewer_ms"), (viewers, "deadline_to_viewer_ms"))},
    }


def run_trial(engine, auctions, repetition, args, suite):
    mode, persistence = ("streams", "aof_everysec") if engine == "redis" else ("sql", "wal_sync")
    run_id = uuid4().hex[:12]
    directory = args.output / run_id
    seed = args.seed + repetition - 1
    manifest = {"id": run_id, "suite": suite, "experiment": "deadline_spike", "engine": engine,
                "event_mode": mode, "persistence": persistence, "auctions": auctions, "watchers": args.watchers,
                "bids_per_phase": args.bids, "seed": seed, "repetition": repetition,
                "git_commit": git_commit(), "created_at": utc_now(), "status": "running"}
    write_json(directory / "manifest.json", manifest)
    try:
        with ComposeLab(engine, mode, persistence) as lab, AuctionClient(lab.base_url) as client, ExitStack() as sessions:
            manifest["environment"] = lab.settings()
            tokens = [client.login(f"bidder_{index:03}") for index in range(1, args.bids + 1)]
            bid_clients = [sessions.enter_context(AuctionClient(lab.base_url)) for _ in range(args.bids * 2)]
            fixtures = json.loads(lab.exec("api", "python", "-c", CREATE_FIXTURES, str(auctions)))
            manifest.update(fixtures)
            write_json(directory / "manifest.json", manifest)
            metrics = measure(client, fixtures["auction_ids"], fixtures["deadline_ms"], bid_clients, tokens,
                              args.watchers, seed, directory)
            metrics["verified"] = not any(metrics[field] for field in (
                "system_errors", "late_accepted", "bad_close_count", "wrong_winners", "history_mismatches", "early_closes",
                "missed_or_wrong_viewer_closes", "extra_viewer_closes", "viewer_socket_failures", "phase_crossovers",
            )) and metrics["post_deadline_sent_rejected_closed"] == args.bids
            write_json(directory / "metrics.json", metrics)
        manifest["status"] = "completed"
        return metrics["verified"]
    except Exception as error:
        manifest.update(status="failed", error=str(error))
        raise
    finally:
        manifest["finished_at"] = utc_now()
        write_json(directory / "manifest.json", manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auctions", type=int, nargs="+", default=[1, 60])
    parser.add_argument("--watchers", type=int, default=120)
    parser.add_argument("--bids", type=int, default=120, help="Bids per side of the deadline")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    if not 1 <= args.bids <= 200 or not 1 <= args.watchers <= 1000 or not 1 <= args.repetitions or any(
        not 1 <= count <= min(args.bids, args.watchers) for count in args.auctions
    ):
        parser.error("Use 1–200 bids per phase, 1–1000 watchers, and at least one bid and watcher per auction")
    suite = uuid4().hex[:12]
    failures = 0
    for auctions in dict.fromkeys(args.auctions):
        for repetition in range(1, args.repetitions + 1):
            engines = ["redis", "postgres"]
            Random(args.seed + auctions + repetition).shuffle(engines)
            for engine in engines:
                print(f"Deadline spike {engine}, {auctions} auctions, repetition {repetition}", flush=True)
                try:
                    if not run_trial(engine, auctions, repetition, args, suite):
                        failures += 1
                        print("Deadline spike verification failed; see the saved metrics", flush=True)
                except Exception as error:
                    failures += 1
                    print(f"Trial execution failed: {error}", flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
