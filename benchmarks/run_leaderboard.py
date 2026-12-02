"""Compare a Redis sorted set with a PostgreSQL B-tree for live top bids."""

import argparse
import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack
import gzip
import heapq
import json
from pathlib import Path
import random
from statistics import median
import time
from uuid import NAMESPACE_URL, uuid5

import httpx

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, docker, git_commit, utc_now, write_json
from benchmarks.report_leaderboard import report

ROUTE = "/api/benchmark/leaderboard"
REDIS_KEY = "bids:benchmark:leaderboard"
INDEX = "benchmark_top_bids"
CONDITIONS = (("baseline", False, False), ("index_only", True, False), ("with_readers", True, True))


def sql(lab, query):
    return lab.exec("postgres", "sh", "-ec",
                    'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"', "psql", query)


def rank(row):
    return row["amount_cents"], row["request_id"], row["auction_id"]


def read_top(client, limit):
    return client.http.get(ROUTE, params={"limit": limit}).raise_for_status().json()["bids"]


def percentile(values, fraction):
    ordered = sorted(values)
    if not ordered:
        return None
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    return ordered[lower] + (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower]) * (position - lower)


def latencies(rows, field):
    return {f"p{p}": percentile([row[field] for row in rows], p / 100) for p in (50, 95, 99)}


def journal(path, rows):
    with gzip.open(path, "wt", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row, separators=(",", ":")) + "\n")


async def submit(client, headers, auction, sequence, amount, request_id):
    response = await client.post(f"/api/auctions/{auction}/bid",
                                 json={"amount_cents": amount, "request_id": request_id}, headers=headers)
    result = response.json()
    if (response.status_code != 200 or result.get("outcome") != "accepted" or result.get("replayed")
            or result.get("sequence") != sequence or result.get("current_price_cents") != amount):
        raise RuntimeError(f"Unexpected bid result for {auction} #{sequence}: {response.status_code} {result}")
    return result["database_ack_ms"]


async def workload(lab, auctions, tokens, args, seed, readers, directory):
    fixture, bids, reads = [], [], []
    namespace = uuid5(NAMESPACE_URL, f"auctionlab-leaderboard:{seed}")
    rng = random.Random(seed)
    offsets = [rng.randrange(16) * 25 for _ in auctions]
    sequences = [0] * len(auctions)
    async with AsyncExitStack() as sessions:
        async def open_client():
            return await sessions.enter_async_context(httpx.AsyncClient(
                base_url=lab.base_url, timeout=15, trust_env=False,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1, keepalive_expiry=30)))

        writers = [await open_client() for _ in range(args.writers)]
        read_clients = [await open_client() for _ in range(args.readers)] if readers else []

        async def write_lane(lane, history, start, deadline):
            client = writers[lane]
            headers = AuctionClient.headers(tokens[lane])
            indices = range(lane, len(auctions), args.writers)
            slot = lane
            while True:
                for index in indices:
                    if not history:
                        if slot >= args.seconds * args.write_rate:
                            return
                        target = start + slot / args.write_rate
                        await asyncio.sleep(max(0, target - time.perf_counter()))
                    if time.perf_counter() >= deadline:
                        return
                    auction = auctions[index]
                    sequence = sequences[index] + 1
                    amount = 1000 + offsets[index] + 25 * sequence
                    bid_id = str(uuid5(namespace, f"{index}:{sequence}"))
                    started = time.perf_counter()
                    database_ms = await submit(client, headers, auction, sequence, amount, bid_id)
                    finished = time.perf_counter()
                    sequences[index] = sequence
                    row = {"auction_index": index, "auction_id": auction, "request_id": bid_id,
                           "sequence": sequence, "amount_cents": amount}
                    if history:
                        fixture.append(row)
                    else:
                        bids.append({**row, "scheduled": target, "started": started, "finished": finished,
                                     "http_ms": (finished - started) * 1000, "database_ms": database_ms})
                        slot += args.writers
                if history and sequences[lane] == args.history:
                    return

        async def timed_reader(reader, start, deadline):
            client = read_clients[reader]
            limit = 10 if reader % 2 == 0 else 100
            for slot in range(reader, args.seconds * args.read_rate, args.readers):
                target = start + slot / args.read_rate
                await asyncio.sleep(max(0, target - time.perf_counter()))
                started = time.perf_counter()
                if started >= deadline:
                    break
                response = await client.get(ROUTE, params={"limit": limit})
                finished = time.perf_counter()
                result = response.raise_for_status().json()
                reads.append({"limit": limit, "scheduled": target, "started": started, "finished": finished,
                              "http_ms": (finished - started) * 1000, "database_ms": result["database_read_ms"],
                              "bids": result["bids"]})

        try:
            async with asyncio.TaskGroup() as group:
                for lane in range(args.writers):
                    group.create_task(write_lane(lane, True, 0, float("inf")))
            print(f"  Seeded {len(fixture):,} acknowledged bids", flush=True)
            if readers is not None:
                seeded_top = {}
                for limit in (10, 100):
                    response = await writers[0].get(ROUTE, params={"limit": limit})
                    expected = heapq.nlargest(limit, (rank(row) for row in fixture))
                    seeded_top[limit] = response.raise_for_status().json()["bids"]
                    if [rank(row) for row in seeded_top[limit]] != expected:
                        raise RuntimeError("Seeded leaderboard did not match the acknowledged history")
                write_json(directory / "seeded_top.json", seeded_top)
            else:
                response = await writers[0].get(ROUTE)
                if response.status_code != 404:
                    raise RuntimeError("The baseline leaderboard endpoint should be disabled")
            wait_for_sql_count(lab, len(fixture))
            index_bytes = index_size(lab) if readers is not None else 0
            measure_seeded_size(lab, directory)
            if read_clients:
                responses = await asyncio.gather(*(client.get(ROUTE) for client in read_clients))
                for response in responses:
                    response.raise_for_status()
            started = time.perf_counter()
            cpu_started = time.process_time()
            deadline = started + args.seconds
            async with asyncio.TaskGroup() as group:
                for lane in range(args.writers):
                    group.create_task(write_lane(lane, False, started, deadline))
                if readers:
                    for reader in range(args.readers):
                        group.create_task(timed_reader(reader, started, deadline))
            generator_cpu = (time.process_time() - cpu_started) / args.seconds * 100
        finally:
            journal(directory / "fixture.jsonl.gz", fixture)
            journal(directory / "bids.jsonl.gz", bids)
            journal(directory / "reads.jsonl.gz", reads)
    return fixture, bids, reads, started, deadline, generator_cpu, index_bytes


def index_size(lab):
    if lab.engine == "postgres":
        return int(sql(lab, f"SELECT pg_relation_size('{INDEX}')"))
    return int(lab.exec("redis", "redis-cli", "MEMORY", "USAGE", REDIS_KEY, "SAMPLES", "0"))


def measure_seeded_size(lab, directory):
    services = ("api", "postgres", "closure", "redis", "archive", "recovery") if lab.engine == "redis" else (
        "api", "postgres", "closure")
    containers = {lab.container_id(service)[:12]: service for service in services}
    samples = []
    for _ in range(3):
        rows = docker("stats", "--no-stream", "--format", "{{json .}}", *containers, timeout=20)
        samples.append({containers[row["ID"]]: {"memory": row["MemUsage"], "cpu": row["CPUPerc"]}
                        for row in map(json.loads, rows.splitlines())})
    if any(set(sample) != set(containers.values()) for sample in samples):
        raise RuntimeError("Docker stats omitted a trial container")
    write_json(directory / "seeded_docker_stats.json", samples)


def verify_live_reads(fixture, bids, reads):
    known = {rank(row): row for row in fixture + bids}
    confirmed = sorted(bids, key=lambda row: row["finished"])
    top = heapq.nlargest(100, (rank(row) for row in fixture))
    heapq.heapify(top)
    cursor = 0
    for read in sorted(reads, key=lambda row: row["started"]):
        while cursor < len(confirmed) and confirmed[cursor]["finished"] <= read["started"]:
            value = rank(confirmed[cursor])
            if len(top) < 100:
                heapq.heappush(top, value)
            else:
                heapq.heappushpop(top, value)
            cursor += 1
        limit = read["limit"]
        returned = [rank(row) for row in read["bids"]]
        bound = heapq.nlargest(limit, top)
        returned_set = set(returned)
        if (len(returned) < len(bound) or len(returned) > limit
                or returned != sorted(set(returned), reverse=True)
                or any(value not in known or known[value].get("started", 0) > read["finished"] for value in returned)
                or any(actual < minimum for actual, minimum in zip(returned, bound))
                or (returned and any(value > returned[-1] and value not in returned_set for value in bound))):
            raise RuntimeError(f"Invalid concurrent top-{limit} at {read['started']}")


def wait_for_sql_count(lab, expected):
    deadline = time.monotonic() + 180
    while True:
        stored = int(sql(lab, "SELECT count(*) FROM accepted_bids"))
        if stored == expected:
            return
        if lab.engine == "postgres" or stored > expected or time.monotonic() > deadline:
            raise RuntimeError(f"SQL stored {stored} of {expected} acknowledged bids")
        time.sleep(2)


def verify_archive(lab, client, history):
    expected = {(row["auction_id"], row["request_id"]): (row["amount_cents"], row["sequence"]) for row in history}
    wait_for_sql_count(lab, len(expected))
    if lab.engine == "redis":
        archive = client.http.get("/api/system/status").raise_for_status().json()["archive"]
        if archive["warnings"]:
            raise RuntimeError("Archive reported reconciliation warnings")
    rows = sql(lab, "SELECT auction_id, request_id, amount_cents, sequence FROM accepted_bids").splitlines()
    actual = {(auction, request): (int(amount), int(sequence)) for auction, request, amount, sequence
              in (line.split("|") for line in rows)}
    if len(actual) != len(rows) or actual != expected:
        raise RuntimeError("Stored bid identities, amounts or sequences differ from acknowledgements")


def trial(args, engine, condition, repetition):
    name, indexed, readers = condition
    seed = args.seed + repetition - 1
    directory = args.output / f"{engine}-{name}-{repetition}"
    mode, persistence = ("streams", "aof_everysec") if engine == "redis" else ("sql", "wal_sync")
    manifest = {"experiment": "leaderboard", "engine": engine, "condition": name, "repetition": repetition,
                "event_mode": mode, "persistence": persistence, "seed": seed, "auctions": args.auctions,
                "history_per_auction": args.history, "writers": args.writers, "seconds": args.seconds,
                "target_bids_per_second": args.write_rate,
                "readers": args.readers if readers else 0, "target_reads_per_second": args.read_rate if readers else 0,
                "git_commit": git_commit(), "created_at": utc_now(), "status": "running"}
    write_json(directory / "manifest.json", manifest)
    lab = ComposeLab(engine, mode, persistence, bidder_count=args.writers, overrides=("leaderboard.yml",))
    lab.env.update(BENCHMARK_LEADERBOARD="1" if indexed else "0",
                   LEADERBOARD_POSTGRES_CPUS="1" if engine == "redis" else "3",
                   LEADERBOARD_POSTGRES_MEMORY="512m" if engine == "redis" else "1280m")
    try:
        with lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            services = manifest["environment"]["containers"].values()
            if (sum(service["nano_cpus"] for service in services) != 5_500_000_000
                    or sum(service["memory_bytes"] for service in services) != 1792 * 1024**2):
                raise RuntimeError("Expected matching total limits of 5.5 CPUs and 1,792 MiB per stack")
            if manifest["environment"]["postgres_settings"][:2] != ["on", "on"]:
                raise RuntimeError("Expected PostgreSQL fsync and synchronous_commit on")
            if engine == "postgres" and "redis" in lab.compose("ps", "--services", "--status", "running").splitlines():
                raise RuntimeError("Redis must be absent from the PostgreSQL-only trial")
            if indexed and engine == "postgres":
                sql(lab, f"CREATE INDEX {INDEX} ON accepted_bids (amount_cents DESC, request_id DESC, auction_id DESC)")
            admin = client.login("demo_admin")
            tokens = [client.login(f"bidder_{i:03}") for i in range(1, args.writers + 1)]
            auctions = [client.create(admin, f"Leaderboard lot {i:04}")["id"] for i in range(args.auctions)]
            write_json(directory / "manifest.json", manifest)
            fixture, bids, reads, started, deadline, cpu, seeded_index_bytes = asyncio.run(
                workload(lab, auctions, tokens, args, seed, readers if indexed else None, directory))
            if len(fixture) != args.auctions * args.history or not bids or (readers and not reads):
                raise RuntimeError("Trial did not reach its fixture size or exercise its measured traffic")
            history = fixture + bids
            verify_live_reads(fixture, bids, reads)
            if indexed:
                rows = {limit: read_top(client, limit) for limit in (10, 100)}
                if any([rank(row) for row in result] != heapq.nlargest(limit, (rank(row) for row in history))
                       for limit, result in rows.items()):
                    raise RuntimeError("Final ranking did not match all acknowledged bids")
                write_json(directory / "final_top.json", rows)
            verify_archive(lab, client, history)
            index_bytes = 0
            if indexed and engine == "postgres":
                plan = sql(lab, """EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
                    SELECT auction_id, request_id, amount_cents FROM accepted_bids
                    ORDER BY amount_cents DESC, request_id DESC, auction_id DESC LIMIT 100""")
                write_json(directory / "query_plan.json", json.loads(plan))
                if INDEX not in plan:
                    raise RuntimeError("PostgreSQL leaderboard query did not use the ranking index")
            if indexed and engine == "redis":
                if int(lab.exec("redis", "redis-cli", "ZCARD", REDIS_KEY)) != len(history):
                    raise RuntimeError("Redis sorted set did not contain one member per acknowledged bid")
            if indexed:
                index_bytes = index_size(lab)
            bid_window = [row for row in bids if row["finished"] <= deadline]
            metrics = {"fixture_bids": len(fixture), "verified_bids": len(history), "measured_bid_starts": len(bids),
                       "accepted_in_window": len(bid_window), "accepted_per_second": len(bid_window) / args.seconds,
                       "bid_starts_per_second": len(bids) / args.seconds,
                       "bid_dispatch_p99_ms": percentile([(r["started"] - r["scheduled"]) * 1000 for r in bids], .99),
                       "bid_http_ms": latencies(bids, "http_ms"), "bid_database_ms": latencies(bids, "database_ms"),
                       "generator_cpu_percent_of_one_core": cpu, "index_bytes_at_end": index_bytes,
                       "seeded_index_bytes": seeded_index_bytes,
                       "index_entries_at_end": len(history) if indexed else 0, "window_start_monotonic": started,
                       "read_starts_per_second": len(reads) / args.seconds,
                       "read_dispatch_p99_ms": percentile([(r["started"] - r["scheduled"]) * 1000 for r in reads], .99)}
            for limit in (10, 100):
                cohort = [row for row in reads if row["limit"] == limit]
                metrics[f"top_{limit}"] = {"reads": len(cohort), "http_ms": latencies(cohort, "http_ms"),
                                           "database_ms": latencies(cohort, "database_ms")}
            write_json(directory / "metrics.json", metrics)
        manifest["status"] = "completed"
        print(f"  Verified {len(history):,} bids and {len(reads):,} ranking responses", flush=True)
    except (Exception, KeyboardInterrupt) as error:
        manifest.update(status="failed", error=str(error))
        raise
    finally:
        manifest["finished_at"] = utc_now()
        write_json(directory / "manifest.json", manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--auctions", type=int, default=250)
    parser.add_argument("--history", type=int, default=40)
    parser.add_argument("--writers", type=int, default=16)
    parser.add_argument("--write-rate", type=int, default=300)
    parser.add_argument("--seconds", type=int, default=15)
    parser.add_argument("--readers", type=int, default=16)
    parser.add_argument("--read-rate", type=int, default=160)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--condition", choices=tuple(c[0] for c in CONDITIONS), action="append")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    if (not 1 <= args.writers <= min(64, args.auctions) or not 1 <= args.auctions <= 1000
            or not 1 <= args.history <= 1000 or not 2 <= args.readers <= 64 or args.readers % 2
            or not 1 <= args.write_rate <= 2000 or not 1 <= args.read_rate <= 2000
            or not 1 <= args.repetitions <= 20 or not 2 <= args.seconds <= 120):
        parser.error("Expected 1–1000 auctions and history, 1–64 writers at most auctions, 2–64 even readers, "
                     "1–2000 bids or reads/s, 1–20 repetitions and 2–120 seconds")
    conditions = [condition for condition in CONDITIONS if not args.condition or condition[0] in args.condition]
    failures = 0
    for repetition in range(1, args.repetitions + 1):
        matrix = [(engine, condition) for condition in conditions for engine in ("postgres", "redis")]
        random.Random(args.seed + repetition - 1).shuffle(matrix)
        for engine, condition in matrix:
            print(f"Leaderboard {engine} {condition[0]}, repetition {repetition}", flush=True)
            try:
                trial(args, engine, condition, repetition)
            except Exception:
                import traceback
                traceback.print_exc()
                failures += 1
    report(args.output)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
