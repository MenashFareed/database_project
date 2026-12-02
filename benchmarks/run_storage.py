"""Measure stack storage at equal verified bid counts in disposable Docker labs."""
# ruff: noqa: E402

import argparse
from collections import defaultdict
from contextlib import ExitStack
import csv
import gzip
from hashlib import md5
import json
from pathlib import Path
from statistics import median
import time
from uuid import NAMESPACE_URL, uuid4, uuid5

from benchmarks.run_experiments import csv_rows

import gevent
from gevent.event import Event
import httpx

from benchmarks.analyse_results import bytes_from_label
from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, docker, git_commit, utc_now, wait_until, write_json


def sql(lab, query):
    return lab.exec("postgres", "sh", "-ec", 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"', "psql", query)


def request_id(seed, auction_index, sequence):
    return uuid5(NAMESPACE_URL, f"auctionlab-storage:{seed}:{auction_index}:{sequence}")


def disk(lab):
    sql(lab, "CHECKPOINT")
    pg_data, wal = lab.exec("postgres", "sh", "-ec", 'du -sk "$PGDATA"; du -sk "$PGDATA/pg_wal"').splitlines()
    pg_bytes, wal_bytes = (int(line.split()[0]) * 1024 for line in (pg_data, wal))
    sizes = {"postgres_data_bytes": pg_bytes - wal_bytes, "postgres_wal_bytes": wal_bytes,
             "postgres_database_logical_bytes": int(sql(lab, "SELECT pg_database_size(current_database())")),
             "postgres_wal_lsn": sql(lab, "SELECT pg_current_wal_lsn()"),
             "redis_aof_bytes": 0, "redis_other_bytes": 0}
    if lab.engine == "redis":
        def flushed():
            state = lab.redis_persistence_status()
            if state["aof_last_write_status"] != "ok":
                raise RuntimeError("Redis reported an AOF write failure")
            return state if state["aof_rewrite_in_progress"] == state["aof_pending_bio_fsync"] == "0" else None

        state = wait_until(flushed, timeout=30, interval=1)
        total, aof = lab.exec("redis", "sh", "-ec", "du -sk /data; du -sk /data/appendonlydir").splitlines()
        redis_bytes, aof_bytes = (int(line.split()[0]) * 1024 for line in (total, aof))
        sizes.update(redis_aof_bytes=aof_bytes, redis_other_bytes=redis_bytes - aof_bytes)
        sizes["redis_aof_logical_bytes"] = int(state["aof_current_size"])
        sizes["redis_aof_pending_fsync"] = int(state["aof_pending_bio_fsync"])
    sizes["total_disk_bytes"] = sum(sizes[key] for key in (
        "postgres_data_bytes", "postgres_wal_bytes", "redis_aof_bytes", "redis_other_bytes",
    ))
    return sizes


def wal_position(lsn):
    high, low = (int(part, 16) for part in lsn.split("/"))
    return (high << 32) + low


def ram_sample(containers, phase, samples, started):
    timestamp = utc_now()
    elapsed = time.monotonic() - started
    output = docker("stats", "--no-stream", "--format", "{{json .}}", *containers, timeout=15)
    rows = []
    for line in output.splitlines():
        raw = json.loads(line)
        rows.append({"phase": phase, "sample": len(samples), "timestamp": timestamp,
                     "elapsed_seconds": round(elapsed, 3), "service": containers[raw["ID"]],
                     "memory_bytes": bytes_from_label(raw["MemUsage"]), "memory_display": raw["MemUsage"],
                     "cpu": raw["CPUPerc"]})
    if {row["service"] for row in rows} != set(containers.values()) or any(row["memory_bytes"] is None for row in rows):
        raise RuntimeError("Docker memory sample did not contain every stack service")
    samples.append(rows)


def sample_ingestion(containers, samples, started, stop):
    while not stop.is_set():
        ram_sample(containers, "ingestion", samples, started)
        stop.wait(timeout=1)


def ram_summary(samples, phase):
    observed = [sample for sample in samples if sample[0]["phase"] == phase]
    by_service = defaultdict(list)
    for sample in observed:
        for row in sample:
            by_service[row["service"]].append(row["memory_bytes"])
    reduce = max if phase == "ingestion" else median
    return {"samples": len(observed), "stack_bytes": reduce(sum(row["memory_bytes"] for row in sample) for sample in observed),
            "services_bytes": {service: reduce(values) for service, values in by_service.items()}}


def ingest(base_url, auctions, tokens, args, directory, progress):
    stop = Event()
    with ExitStack() as sessions, gzip.open(directory / "bid_journal.csv.gz", "wt", newline="", encoding="utf-8") as journal:
        writer = csv.writer(journal)
        writer.writerow(("auction_index", "sequence", "request_id", "amount_cents", "status", "outcome", "elapsed_seconds"))
        clients = [sessions.enter_context(AuctionClient(base_url)) for _ in tokens]
        started = time.monotonic()

        def bid_lane(lane):
            client, token = clients[lane], tokens[lane]
            for sequence in range(1, args.bids_per_auction + 1):
                for index in range(lane, len(auctions), len(tokens)):
                    if stop.is_set():
                        return
                    bid_id = request_id(args.seed, index, sequence)
                    amount = 1000 + sequence * 25
                    status, outcome = None, ""
                    try:
                        response = client.bid(auctions[index], amount, bid_id, token)
                        status = response.status_code
                        body = response.json()
                        outcome = body.get("outcome", "missing_outcome")
                        if status != 200 or outcome != "accepted" or body.get("replayed") or body.get("sequence") != sequence or body.get("current_price_cents") != amount:
                            raise RuntimeError(f"Auction {index}, bid {sequence}: HTTP {status} {outcome}")
                        progress["accepted"] += 1
                        if progress["accepted"] % 5000 == 0:
                            write_json(directory / "progress.json", progress)
                            print(f"  {progress['accepted']:,} bids acknowledged", flush=True)
                    except (httpx.HTTPError, ValueError, RuntimeError) as error:
                        outcome = outcome or type(error).__name__
                        stop.set()
                        raise
                    finally:
                        writer.writerow((index, sequence, str(bid_id), amount, status, outcome, round(time.monotonic() - started, 6)))

        tasks = [gevent.spawn(bid_lane, lane) for lane in range(len(tokens))]
        try:
            gevent.joinall(tasks, raise_error=True)
        finally:
            stop.set()
            gevent.killall(tasks)
        return time.monotonic() - started


def drain(lab, client, expected, timeout, directory, started):
    samples = []
    try:
        while True:
            stored = int(sql(lab, "SELECT count(*) FROM accepted_bids"))
            sample = {"elapsed_seconds": round(time.monotonic() - started, 3), "sql_accepted": stored}
            if lab.engine == "redis" and stored == expected:
                archive = client.http.get("/api/system/status").raise_for_status().json()["archive"]
                sample.update(pending=archive["pending"], backlog=archive["backlog"], warnings=len(archive["warnings"]))
            samples.append(sample)
            if stored > expected or sample.get("warnings", 0):
                raise RuntimeError("Storage verification found unexpected SQL rows or archival warnings")
            if stored == expected and not sample.get("pending", 0) and not sample.get("backlog", 0):
                return time.monotonic() - started if lab.engine == "redis" else None
            if time.monotonic() - started >= timeout:
                raise TimeoutError(f"Archive did not drain within {timeout} seconds ({stored}/{expected} rows)")
            gevent.sleep(2)
    finally:
        csv_rows(directory / "drain.csv", samples)


def verify(lab, client, auctions, args, directory, expected_counts=None):
    # Match every stored request ID in sequence, independently of the HTTP counts.
    raw = sql(lab, """
        SELECT json_build_object('auction_id', auction_id, 'bids', count(*),
            'request_digest', md5(string_agg(request_id::text, ',' ORDER BY sequence)),
            'valid_amounts', bool_and(amount_cents = 1000 + sequence * 25),
            'valid_sequence', min(sequence) = 1 AND max(sequence) = count(*))
        FROM accepted_bids GROUP BY auction_id
    """)
    stored = {row["auction_id"]: row for row in map(json.loads, raw.splitlines())}
    visible = {view["id"]: view for view in client.http.get("/api/auctions", params={"status": "open"}).raise_for_status().json()}
    counts = []
    if expected_counts is None:
        expected_counts = [args.bids_per_auction] * len(auctions)
    for index, (auction, count) in enumerate(zip(auctions, expected_counts, strict=True)):
        expected = ",".join(str(request_id(args.seed, index, sequence)) for sequence in range(1, count + 1))
        row = stored.get(auction, {})
        view = visible.get(auction, {})
        match = (row.get("bids", 0) == count and view.get("bid_count") == count and (
            not count or (row.get("valid_sequence") and row.get("valid_amounts")
                          and row.get("request_digest") == md5(expected.encode(), usedforsecurity=False).hexdigest())
        ))
        counts.append({"auction_index": index, "auction_id": auction, "sql_bids": row.get("bids", 0),
                       "live_bids": view.get("bid_count"), "digest_matches": bool(match)})
    csv_rows(directory / "verified_auctions.csv", counts)
    if len(stored) != sum(count > 0 for count in expected_counts) or set(visible) != set(auctions) or not all(row["digest_matches"] for row in counts):
        raise RuntimeError("Archived SQL bid identities, amounts, or live counts did not match the workload")
    return sum(row["sql_bids"] for row in counts)


def run(engine, args):
    mode, persistence = ("streams", "aof_everysec") if engine == "redis" else ("sql", "wal_sync")
    name = uuid4().hex[:12]
    directory = args.output / name
    expected = args.auctions * args.bids_per_auction
    manifest = {"id": name, "experiment": "storage", "engine": engine, "event_mode": mode,
                "persistence": persistence, "auctions": args.auctions, "bids_per_auction": args.bids_per_auction,
                "workers": args.workers, "seed": args.seed, "expected_bids": expected, "git_commit": git_commit(),
                "created_at": utc_now(), "status": "running"}
    write_json(directory / "manifest.json", manifest)
    progress = {"phase": "setup", "accepted": 0, "expected": expected}
    samples = []
    started = time.monotonic()
    try:
        with ComposeLab(engine, mode, persistence) as lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            if manifest["environment"]["postgres_settings"][:2] != ["on", "on"]:
                raise RuntimeError("Expected PostgreSQL fsync and synchronous_commit to be on")
            if engine == "redis" and manifest["environment"]["redis_settings"] != {"save": "", "appendonly": "yes", "appendfsync": "everysec"}:
                raise RuntimeError("Expected Redis AOF everysec with RDB disabled")
            containers = {lab.container_id(service)[:12]: service for service in manifest["environment"]["containers"]}
            admin = client.login("demo_admin")
            tokens = [client.login(f"bidder_{index:03}") for index in range(1, args.workers + 1)]
            auctions = [client.create(admin, f"Storage lot {index:04}")["id"] for index in range(args.auctions)]
            visible = client.http.get("/api/auctions", params={"status": "open"}).raise_for_status().json()
            if {auction["id"] for auction in visible} != set(auctions) or any(auction["bid_count"] for auction in visible):
                raise RuntimeError("Expected the complete empty auction fixture")
            manifest["verified_open_auctions"] = len(visible)
            write_json(directory / "manifest.json", manifest)
            baseline_disk = disk(lab)
            write_json(directory / "baseline_disk.json", baseline_disk)
            for _ in range(3):
                ram_sample(containers, "baseline", samples, started)
            progress["phase"] = "ingestion"
            write_json(directory / "progress.json", progress)
            stop = Event()
            monitor = gevent.spawn(sample_ingestion, containers, samples, started, stop)
            try:
                ingestion_seconds = ingest(lab.base_url, auctions, tokens, args, directory, progress)
                drained_from = time.monotonic()
            finally:
                stop.set()
                monitor.get(timeout=20)
            if progress["accepted"] != expected:
                raise RuntimeError("Client acknowledgements did not reach the requested bid count")
            progress["phase"] = "drain"
            write_json(directory / "progress.json", progress)
            print(f"  {expected:,} acknowledged; checking SQL storage and archive drain", flush=True)
            drain_seconds = drain(lab, client, expected, args.drain_timeout, directory, drained_from)
            verified = verify(lab, client, auctions, args, directory)
            progress["phase"] = "settle"
            write_json(directory / "progress.json", progress)
            gevent.sleep(5)
            settled_disk = disk(lab)
            write_json(directory / "settled_disk.json", settled_disk)
            for _ in range(3):
                ram_sample(containers, "settled", samples, started)
            baseline, peak, settled = (ram_summary(samples, name) for name in ("baseline", "ingestion", "settled"))
            write_json(directory / "ram_summary.json", {"baseline": baseline, "ingestion_peak": peak, "settled": settled})
            delta = {f"added_{key}": settled_disk[key] - value for key, value in baseline_disk.items() if key.endswith("_bytes")}
            write_json(directory / "metrics.json", {
                **delta, "accepted": verified, "ingestion_seconds": ingestion_seconds, "archive_drain_seconds": drain_seconds,
                "postgres_wal_generated_bytes": wal_position(settled_disk["postgres_wal_lsn"]) - wal_position(baseline_disk["postgres_wal_lsn"]),
                "baseline_ram_bytes": baseline["stack_bytes"], "peak_ingestion_ram_bytes": peak["stack_bytes"],
                "settled_ram_bytes": settled["stack_bytes"], "added_ram_bytes": settled["stack_bytes"] - baseline["stack_bytes"],
                "ingestion_ram_samples": peak["samples"],
            })
        manifest["status"] = progress["phase"] = "completed"
    except Exception as error:
        manifest.update(status="failed", error=str(error))
        raise
    finally:
        manifest["finished_at"] = utc_now()
        csv_rows(directory / "ram.csv", (row for sample in samples for row in sample))
        write_json(directory / "progress.json", progress)
        write_json(directory / "manifest.json", manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auctions", type=int, default=1000)
    parser.add_argument("--bids-per-auction", type=int, default=100)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--drain-timeout", type=int, default=900)
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    if not 1 <= args.auctions <= 1000 or not 1 <= args.workers <= min(100, args.auctions) or not 1 <= args.bids_per_auction <= 1000 or args.drain_timeout <= 0:
        parser.error("Expected 1–1,000 auctions and bids per auction, 1–100 workers no greater than auctions, and a positive drain timeout")
    failures = 0
    for engine in ("postgres", "redis"):
        print(f"Storage {engine}: {args.auctions:,} auctions, {args.auctions * args.bids_per_auction:,} bids", flush=True)
        try:
            run(engine, args)
        except Exception as error:
            failures += 1
            print(f"Storage trial failed: {error}", flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
