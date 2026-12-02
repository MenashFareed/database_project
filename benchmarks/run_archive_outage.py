"""Observe both application stacks while their PostgreSQL service is offline."""

import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import AsyncExitStack
import csv
import gzip
import json
from pathlib import Path
import subprocess
from threading import Event
import time
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx
import websocket

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, docker, git_commit, utc_now, write_json
from benchmarks.outage_reconnect import assess, connect_watch


def sql(container, query):
    return docker("exec", container, "sh", "-ec", 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"',
                  "psql", query, timeout=15)


def write_rows(path, rows):
    if rows:
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, list(dict.fromkeys(key for row in rows for key in row)))
            writer.writeheader()
            writer.writerows(rows)


def watch(base_url, auction, ready, stop, values):
    socket = None
    try:
        with AuctionClient(base_url) as client:
            socket = client.websocket(auction, timeout=3)
            if json.loads(socket.recv())["type"] != "snapshot":
                raise RuntimeError("Watcher did not receive an initial snapshot")
            socket.settimeout(0.5)
            values["ready"] = True
            ready.set()
            while not stop.is_set():
                try:
                    raw = socket.recv()
                    if not raw:
                        values["failure"] = "socket_closed"
                        values["failed_at"] = time.monotonic()
                        break
                    message = json.loads(raw)
                except websocket.WebSocketTimeoutException:
                    continue
                now = time.monotonic()
                if message["type"] == "heartbeat":
                    values["heartbeats"].append(now)
                elif message["type"] == "event" and message["event"]["type"] == "bid_accepted":
                    event = message["event"]
                    values["events"].append((now, event["request_id"], event["sequence"]))
    except (OSError, ValueError, RuntimeError, websocket.WebSocketException) as error:
        values["failure"] = type(error).__name__
        values["failed_at"] = time.monotonic()
    finally:
        ready.set()
        if socket is not None:
            socket.shutdown()


async def postgres_fault(container, args, clock, phases, schedule):
    await asyncio.sleep(max(0, clock + args.stop_at - time.monotonic()))
    phases["stop_requested"] = time.monotonic() - clock
    await asyncio.to_thread(docker, "stop", "--time", "3", container, timeout=15)
    if (await asyncio.to_thread(docker, "inspect", "--format", "{{.State.Running}}", container)) != "false":
        raise RuntimeError("PostgreSQL did not stop")
    phases["stopped"] = time.monotonic() - clock
    schedule["offline"].set()
    print(f"  PostgreSQL confirmed stopped at {phases['stopped']:.2f}s", flush=True)
    await asyncio.sleep(args.outage)
    phases["restart_requested"] = time.monotonic() - clock
    schedule["restart_at"] = clock + phases["restart_requested"]
    schedule["restart"].set()
    await asyncio.to_thread(docker, "start", container, timeout=20)
    for _ in range(120):
        try:
            await asyncio.to_thread(docker, "exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "auctionlab", timeout=3)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            await asyncio.sleep(0.25)
        else:
            phases["postgres_ready"] = time.monotonic() - clock
            print(f"  PostgreSQL accepting connections at {phases['postgres_ready']:.2f}s", flush=True)
            return
    raise TimeoutError("PostgreSQL did not become ready after restart")


async def sample(lab, container, auction, clock, phases, acknowledged, stop, rows):
    async with httpx.AsyncClient(base_url=lab.base_url, timeout=2, trust_env=False) as probe:
        while not stop.is_set():
            when = time.monotonic() - clock
            row = {"elapsed_seconds": round(when, 5), "acknowledged": len(acknowledged), "health_status": None,
                   "auction_read_status": None, "sql_status": "unavailable", "archived": None, "backlog": None}
            for field, route in (("health_status", "/health"), ("auction_read_status", f"/api/auctions/{auction}")):
                try:
                    row[field] = (await probe.get(route)).status_code
                except httpx.HTTPError:
                    row[field] = "transport_error"
            try:
                if lab.engine == "redis":
                    raw = await asyncio.to_thread(sql, container, "SELECT json_build_object('prefixes', "
                        "COALESCE(json_object_agg(auction_id, verified_sequence), '{}'::json), 'warnings', count(warning)) "
                        "FROM archive_reconciliation")
                else:
                    raw = await asyncio.to_thread(sql, container, "SELECT count(*) FROM accepted_bids")
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                pass
            else:
                if lab.engine == "redis":
                    state = json.loads(raw)
                    if state["warnings"]:
                        raise RuntimeError("Archive worker reported a reconciliation warning")
                    prefixes = state["prefixes"]
                    row.update(archived=sum(prefixes.values()),
                               backlog=sum(bid["sequence"] > prefixes.get(bid["auction_id"], 0) for bid in acknowledged))
                else:
                    row["archived"] = int(raw)
                row["sql_status"] = "sampled"
            row["sample_finished_seconds"] = round(time.monotonic() - clock, 5)
            rows.append(row)
            try:
                await asyncio.wait_for(stop.wait(), timeout=2)
            except TimeoutError:
                pass


async def bid(pool, auction, token, ordinal, rate, clock):
    request_id = str(uuid5(NAMESPACE_URL, f"auctionlab-archive-outage:{ordinal}"))
    amount = 1000 + (ordinal + 1) * 25
    row = {"ordinal": ordinal, "auction_id": auction, "request_id": request_id, "amount_cents": amount,
           "scheduled_seconds": ordinal / rate, "dispatched_seconds": time.monotonic() - clock,
           "wire_seconds": None, "status": None, "outcome": None, "sequence": None, "event_ms": None}

    async def trace(name, _info):
        if name == "http11.send_request_headers.started":
            row["wire_seconds"] = time.monotonic() - clock

    try:
        response = await pool.post(f"/api/auctions/{auction}/bid", headers=AuctionClient.headers(token),
                                   json={"amount_cents": amount, "request_id": request_id}, extensions={"trace": trace})
        row["status"] = response.status_code
        payload = response.json()
        row["outcome"] = payload.get("outcome", "unknown_response")
        if response.status_code == 200 and row["outcome"] == "accepted" and not payload.get("replayed"):
            row.update(sequence=payload["sequence"], event_ms=payload["occurred_at_ms"])
    except (httpx.HTTPError, ValueError, KeyError) as error:
        row["outcome"] = type(error).__name__
    row["completed_seconds"] = time.monotonic() - clock
    return row


async def offer(pools, auctions, tokens, args, clock, acknowledged, journal):
    writer = None
    count = 0
    inflight = set()

    async def record(ordinal):
        nonlocal writer, count
        row = await bid(pools[ordinal % len(pools)], auctions[ordinal % len(auctions)], tokens[ordinal % len(tokens)],
                        ordinal, args.rate, clock)
        if writer is None:
            writer = csv.DictWriter(journal, row.keys())
            writer.writeheader()
        writer.writerow(row)
        if row["sequence"] is not None:
            acknowledged.append(row)
        count += 1

    for ordinal in range(args.rate * args.seconds):
        remaining = clock + ordinal / args.rate - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(remaining)
        task = asyncio.create_task(record(ordinal))
        inflight.add(task)
        if ordinal % args.rate == 0:
            for finished in [task for task in inflight if task.done()]:
                finished.result()
                inflight.remove(finished)
    await asyncio.gather(*inflight)
    if count != args.rate * args.seconds:
        raise RuntimeError("Bid journal did not contain all scheduled attempts")


async def exercise(lab, container, auctions, tokens, args, directory):
    phases, acknowledged, samples = {}, [], []
    stop_watchers, stop_samples = Event(), asyncio.Event()
    schedule = {"offline": Event(), "restart": Event()}
    clock = None

    def start_time():
        return clock

    selected = [auctions[index * len(auctions) // args.watchers] for index in range(args.watchers)]
    viewers = {auction: {"ready": False, "heartbeats": [], "events": [], "failure": None} for auction in selected}
    gates = [Event() for _ in selected]
    watchers = []
    for index, (auction, gate) in enumerate(zip(selected, gates, strict=True)):
        viewer = viewers[auction]
        if args.reconnect:
            viewer.update(cohort="immediate" if index % 2 == 0 else "delayed", attempts=[])
            callback = asyncio.to_thread(connect_watch, lab.base_url, auction, gate, stop_watchers, viewer,
                                         schedule, start_time, args.reconnect_delay)
        else:
            callback = asyncio.to_thread(watch, lab.base_url, auction, gate, stop_watchers, viewer)
        watchers.append(asyncio.create_task(callback))
    try:
        limit = time.monotonic() + 15
        while not all(gate.is_set() for gate in gates) and time.monotonic() < limit:
            await asyncio.sleep(0.05)
        if not all(viewer["ready"] for viewer in viewers.values()):
            raise TimeoutError("Watchers did not all receive an initial snapshot")
        async with AsyncExitStack() as stack:
            pools = [await stack.enter_async_context(httpx.AsyncClient(base_url=lab.base_url, timeout=12, trust_env=False,
                limits=httpx.Limits(max_connections=128, max_keepalive_connections=40))) for _ in range(32)]
            clock = time.monotonic() + 2
            monitor = asyncio.create_task(sample(lab, container, selected[0], clock, phases, acknowledged, stop_samples, samples))
            try:
                with gzip.open(directory / "bids.csv.gz", "wt", encoding="utf-8", newline="") as journal:
                    await asyncio.gather(offer(pools, auctions, tokens, args, clock, acknowledged, journal),
                                         postgres_fault(container, args, clock, phases, schedule))
                phases["requests_completed"] = time.monotonic() - clock
                await asyncio.sleep(1)
                print(f"  Load stopped with {len(acknowledged):,} accepted bids; verifying SQL history", flush=True)
            finally:
                stop_samples.set()
                await monitor
                write_json(directory / "phases.json", phases)
                write_rows(directory / "archive_samples.csv", samples)
    finally:
        stop_watchers.set()
        await asyncio.gather(*watchers)
    return phases, acknowledged, samples, viewers, clock


def stored_history(container):
    raw = sql(container, "SELECT json_build_object('auction_id', auction_id, 'request_id', request_id, 'sequence', sequence, "
              "'amount_cents', amount_cents, 'bidder_id', bidder_id) FROM accepted_bids ORDER BY auction_id, sequence")
    rows = list(map(json.loads, raw.splitlines()))
    return rows, {row["request_id"]: row for row in rows}


def settle(engine, client, container, auctions, acknowledged, directory):
    started = time.monotonic()
    samples = []
    try:
        while engine == "redis" and time.monotonic() - started < 180:
            archive = client.http.get("/api/system/status").raise_for_status().json()["archive"]
            archived = int(sql(container, "SELECT count(*) FROM accepted_bids"))
            samples.append({"elapsed_seconds": time.monotonic() - started, "archived": archived, "pending": archive["pending"],
                            "backlog": archive["backlog"], "warnings": len(archive["warnings"])})
            if archive["warnings"]:
                raise RuntimeError("Archive reported a reconciliation warning")
            if archived >= len(acknowledged) and not archive["pending"] and not archive["backlog"]:
                break
            time.sleep(2)
        else:
            if engine == "redis":
                raise TimeoutError("Archive did not drain after the workload")
    finally:
        write_rows(directory / "drain.csv", samples)
    rows, ids = stored_history(container)
    if len(rows) != len(ids) or any(any(ids.get(ack["request_id"], {}).get(key) != ack[key]
        for key in ("auction_id", "sequence", "amount_cents")) for ack in acknowledged):
        raise RuntimeError("SQL history did not contain each acknowledged bid exactly once")
    history = defaultdict(list)
    for row in rows:
        history[row["auction_id"]].append(row)
    views = {a["id"]: a for a in client.http.get("/api/auctions", params={"status": "open"}).raise_for_status().json()}
    verified = []
    for auction in auctions:
        bids = history[auction]
        view = views[auction]
        last = bids[-1] if bids else {"amount_cents": 1000, "bidder_id": None}
        matches = view["bid_count"] == view["sequence"] == len(bids) and view["current_price_cents"] == last["amount_cents"] \
            and view["leader_id"] == last["bidder_id"] and [b["sequence"] for b in bids] == list(range(1, len(bids) + 1))
        verified.append({"auction_id": auction, "bid_count": len(bids), "matches": matches})
    write_rows(directory / "verified_auctions.csv", verified)
    if set(views) != set(auctions) or not all(row["matches"] for row in verified):
        raise RuntimeError("Final live auction state did not match archived bid history")
    unacknowledged = set(ids) - {row["request_id"] for row in acknowledged}
    write_rows(directory / "unacknowledged_sql_bids.csv", [ids[bid_id] for bid_id in sorted(unacknowledged)])
    return ids, {"sql_verified": len(ids), "acknowledgements_verified": len(acknowledged),
            "stored_without_acknowledgement": len(unacknowledged),
            "final_drain_seconds": samples[-1]["elapsed_seconds"] if samples else None}


def summarize(args, phases, acknowledged, samples, viewers, clock, directory):
    down, restart, ready = (phases[key] for key in ("stopped", "restart_requested", "postgres_ready"))
    with gzip.open(directory / "bids.csv.gz", "rt", encoding="utf-8", newline="") as journal:
        bids = list(csv.DictReader(journal))
    offline = [row for row in bids if down <= float(row["wire_seconds"] or row["dispatched_seconds"]) < restart]
    downtime_outcomes = Counter(row["status"] or row["outcome"] for row in offline)
    write_json(directory / "offline_outcomes.json", downtime_outcomes)
    first = min((row["completed_seconds"] for row in acknowledged if row["completed_seconds"] >= restart), default=None)
    before = [row["backlog"] for row in samples if 0 <= row["elapsed_seconds"] and row["sample_finished_seconds"] <= phases["stop_requested"] and row["backlog"] is not None]
    baseline_peak = max(before, default=None)
    catchup = None
    streak = 0
    for row in samples:
        if row["elapsed_seconds"] < ready or row["sample_finished_seconds"] > args.seconds:
            continue
        if baseline_peak is not None and row["backlog"] is not None and row["backlog"] <= baseline_peak:
            streak += 1
            if streak == 3:
                catchup = row["sample_finished_seconds"] - restart
                break
        else:
            streak = 0
    watcher_rows = []
    for auction, viewer in viewers.items():
        watcher_rows.extend({"auction_id": auction, "type": "heartbeat", "elapsed_seconds": t - clock} for t in viewer["heartbeats"])
        watcher_rows.extend({"auction_id": auction, "type": "bid", "elapsed_seconds": t - clock, "request_id": req, "sequence": seq}
                            for t, req, seq in viewer["events"])
    write_rows(directory / "watcher_events.csv", sorted(watcher_rows, key=lambda row: row["elapsed_seconds"]))
    write_rows(directory / "watchers.csv", [{"auction_id": key, "failure": value["failure"], "bid_events": len(value["events"]),
                                             "failure_elapsed_seconds": value["failed_at"] - clock if "failed_at" in value else None}
                                             for key, value in viewers.items()])
    expected = {ack["request_id"] for ack in acknowledged if ack["auction_id"] in viewers}
    delivered = [row["request_id"] for row in watcher_rows if row["type"] == "bid"]
    offline_probes = [row for row in samples if down <= row["elapsed_seconds"] and row["sample_finished_seconds"] <= restart]
    wire_delays = sorted(float(row["wire_seconds"]) - float(row["scheduled_seconds"]) for row in bids if row["wire_seconds"])
    return {"attempted": len(bids), "outage_seconds": restart - down, "offline_attempts": len(offline),
            "offline_http_503": downtime_outcomes["503"], "offline_timeouts": sum(n for key, n in downtime_outcomes.items() if key.endswith("Timeout")),
            "offline_other_failures": sum(n for key, n in downtime_outcomes.items() if key not in ("200", "503") and not key.endswith("Timeout")),
            "offline_sent_accepted": sum(row["sequence"] != "" for row in offline),
            "acknowledged_during_offline": sum(down <= row["completed_seconds"] < restart for row in acknowledged),
            "postgres_ready_seconds": ready - restart, "bid_resumed_seconds": first - restart if first is not None else None,
            "baseline_peak_backlog": baseline_peak, "peak_sampled_backlog": max((row["backlog"] for row in samples if row["backlog"] is not None), default=None),
            "caught_up_while_live_seconds": catchup, "watcher_failures": sum(bool(v["failure"]) for v in viewers.values()),
            "watcher_failures_during_offline": sum(down <= v["failed_at"] - clock < restart for v in viewers.values() if "failed_at" in v),
            "watchers_with_offline_heartbeat": len({w["auction_id"] for w in watcher_rows if w["type"] == "heartbeat" and down <= w["elapsed_seconds"] < restart}),
            "watcher_offline_bid_events": sum(w["type"] == "bid" and down <= w["elapsed_seconds"] < restart for w in watcher_rows),
            "offline_snapshot_attempts": len(offline_probes),
            "offline_snapshot_successes": sum(row["auction_read_status"] == 200 for row in offline_probes),
            "wire_p99_delay_ms": 1000 * wire_delays[min(len(wire_delays) - 1, int(len(wire_delays) * .99))],
            "wire_requests": len(wire_delays), "watcher_expected_acknowledgements": len(expected),
            "watcher_missed_acknowledgements": len(expected - set(delivered)),
            "watcher_duplicate_events": len(delivered) - len(set(delivered))}


def run_trial(args, repetition, engine, mode):
    name = uuid4().hex[:12]
    directory = args.output / name
    persistence = "aof_everysec" if engine == "redis" else "wal_sync"
    manifest = {"id": name, "experiment": "archive_outage", "engine": engine, "event_mode": mode,
                "persistence": persistence, "auctions": args.auctions, "watchers": args.watchers, "offered_rate": args.rate,
                "measurement_seconds": args.seconds, "stop_at": args.stop_at, "outage_target_seconds": args.outage,
                "reconnect": args.reconnect, "reconnect_delay_seconds": args.reconnect_delay if args.reconnect else None,
                "repetition": repetition, "git_commit": git_commit(), "created_at": utc_now(), "status": "running"}
    write_json(directory / "manifest.json", manifest)
    try:
        with ComposeLab(engine, mode, persistence) as lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            services = lab.compose("ps", "--services", "--status", "running").splitlines()
            manifest["environment"]["running_services"] = sorted(services)
            if engine == "postgres" and ("redis" in services or manifest["environment"]["postgres_settings"][:2] != ["on", "on"]):
                raise RuntimeError("Expected a PostgreSQL-only stack with fsync and synchronous_commit on")
            container = lab.container_id("postgres")
            admin = client.login("demo_admin")
            tokens = [client.login(f"bidder_{i:03}") for i in range(1, 65)]
            auctions = [client.create(admin, f"Archive outage lot {i:04}")["id"] for i in range(args.auctions)]
            manifest["verified_open_auctions"] = len(client.http.get("/api/auctions", params={"status": "open"}).raise_for_status().json())
            if manifest["verified_open_auctions"] != args.auctions:
                raise RuntimeError("Open auction count did not match the fixture")
            write_json(directory / "manifest.json", manifest)
            phases, acks, samples, viewers, clock = asyncio.run(exercise(lab, container, auctions, tokens, args, directory))
            results = summarize(args, phases, acks, samples, viewers, clock, directory)
            history, verification = settle(engine, client, container, auctions, acks, directory)
            results.update(verification)
            if args.reconnect:
                results.update(assess(viewers, history, acks, clock, phases, write_json, write_rows, directory))
            write_json(directory / "metrics.json", results)
        manifest["status"] = "completed"
    except Exception as error:
        manifest.update(status="failed", error=str(error))
        raise
    finally:
        manifest["finished_at"] = utc_now()
        write_json(directory / "manifest.json", manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=("redis", "postgres"))
    parser.add_argument("--reconnect", action="store_true", help="Run Streams, Pub/Sub and SQL polling with reconnecting watchers")
    parser.add_argument("--reconnect-delay", type=int, default=12)
    for label, default in (("rate", 400), ("seconds", 120), ("stop-at", 30), ("outage", 30),
                           ("auctions", 1000), ("watchers", 20), ("repetitions", 2)):
        parser.add_argument(f"--{label}", type=int, default=default)
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    if not 1 <= args.watchers <= min(24, args.auctions) or not 1 <= args.auctions <= 1000 or min(
        args.rate, args.stop_at, args.outage, args.repetitions
    ) < 1 or args.seconds < args.stop_at + args.outage + 8:
        parser.error("Use 1–24 watchers, up to 1,000 auctions, and leave at least eight seconds of load after the outage")
    if args.reconnect and (args.engine or args.watchers < 2 or args.reconnect_delay < 1
                           or args.seconds < args.stop_at + args.outage + args.reconnect_delay + 8):
        parser.error("The reconnect matrix needs at least two watchers and eight seconds of load after the delayed reconnect")
    failures = 0
    matrix = (("redis", "streams"), ("redis", "pubsub"), ("postgres", "sql")) if args.reconnect else (
        (args.engine or "redis", "sql" if args.engine == "postgres" else "streams"),)
    for repetition in range(1, args.repetitions + 1):
        order = matrix if repetition % 2 else matrix[::-1]
        for engine, mode in order:
            print(f"PostgreSQL outage on {engine} ({mode}): {args.rate} bids/s, repetition {repetition}", flush=True)
            try:
                run_trial(args, repetition, engine, mode)
            except Exception as error:
                failures += 1
                print(f"Outage trial failed: {error}", flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
