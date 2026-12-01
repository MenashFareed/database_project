"""Exercise event replay, archival and Redis process recovery in disposable local labs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.metadata import version
import json
import os
from pathlib import Path
from random import Random
import subprocess
from threading import Event
import time
from uuid import UUID, uuid4

import httpx
import websocket

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, docker, git_commit, utc_now, wait_until, write_json

SCENARIOS = ("viewer", "archive", "backlog", "postgres", "redis", "postgres_crash")
PERSISTENCE = ("none", "rdb", "aof_everysec", "aof_always")


def accepted(client, auction, index, token):
    request_id = uuid4()
    response = client.bid(auction["id"], auction["starting_price_cents"] + index * 25, request_id, token)
    payload = response.raise_for_status().json()
    if payload["outcome"] != "accepted" or payload["replayed"]:
        raise RuntimeError(f"Expected a new acceptance, received {payload}")
    return {"request_id": str(request_id), "sequence": payload["sequence"]}


def receive(connection, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    messages = []
    while time.monotonic() < deadline:
        try:
            message = json.loads(connection.recv())
        except websocket.WebSocketTimeoutException:
            continue
        if message["type"] not in ("heartbeat", "ping"):
            messages.append(message)
        if predicate(messages):
            return messages
    return messages


def event_sequences(messages):
    return [msg["event"]["sequence"] for msg in messages if msg["type"] == "event"]


def viewer(lab, client, admin, bidder, *_):
    auction = client.create(admin, "Viewer reconnection")
    with closing(client.websocket(auction["id"], timeout=0.5)) as socket:
        if not receive(socket, lambda messages: any(msg["type"] == "snapshot" for msg in messages)):
            raise RuntimeError("Initial snapshot was not received")
        initial = accepted(client, auction, 1, bidder)["sequence"]
        observed = event_sequences(receive(socket, lambda messages: initial in event_sequences(messages)))
        if initial not in observed:
            raise RuntimeError("Initial live bid was not observed")
    missed = [accepted(client, auction, index, bidder)["sequence"] for index in range(2, 7)]
    started = time.monotonic()
    with closing(client.websocket(auction["id"], after=initial, timeout=0.5)) as socket:
        messages = receive(socket, lambda items: any(msg["type"] == "snapshot" for msg in items))
        next_sequence = accepted(client, auction, 7, bidder)["sequence"]
        messages.extend(receive(socket, lambda items: next_sequence in event_sequences(items), timeout=3))
    observed = event_sequences(messages)
    replayed = [sequence for sequence in observed if sequence in missed]
    snapshots = [msg["auction"]["sequence"] for msg in messages if msg["type"] == "snapshot"]
    api_sequence = client.snapshot(auction["id"])["sequence"]
    duplicates = len(observed) - len(set(observed))
    delivered_live = next_sequence in observed
    recovered_state = api_sequence == next_sequence and any(sequence in (max(missed), next_sequence) for sequence in snapshots)
    return {
        "missed_events": len(missed),
        "replayed_events": len(set(replayed)),
        "missing_events_after_reconnect": len(set(missed) - set(replayed)),
        "duplicate_events": duplicates,
        "sequence_gaps": sum(1 for previous, current in zip([initial, *observed], observed) if current > previous + 1),
        "replayed_sequences": replayed,
        "observed_sequences": observed,
        "snapshot_sequences": snapshots,
        "current_state_correct": recovered_state,
        "resumed_live_delivery": delivered_live,
        "recovery_seconds": time.monotonic() - started,
    }


def archived(lab, auction_id):
    auction = UUID(auction_id)
    contents = lab.exec(
        "postgres", "sh", "-ec",
        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"', "psql",
        f"SELECT request_id FROM accepted_bids WHERE auction_id = '{auction}' ORDER BY sequence;",
    )
    return [row for row in contents.splitlines() if row]


def pending(lab, auction_id):
    key = f"auction:{UUID(auction_id)}:events"
    text = lab.exec("redis", "redis-cli", "--json", "XINFO", "GROUPS", key)
    groups = json.loads(text)
    if not isinstance(groups, list) or not groups:
        return 0
    info = groups[0]
    if isinstance(info, list):
        info = dict(zip(info[::2], info[1::2], strict=True))
    return int(info.get("pending", 0))


def archive_failure(lab, client, admin, bidder, directory, failpoint, *_):
    lab.compose("stop", "archive")
    auction = client.create(admin, f"Archive interruption {failpoint or 'backlog'}")
    count = 20 if not failpoint else 1
    receipts = [accepted(client, auction, index, bidder) for index in range(1, count + 1)]
    before = archived(lab, auction["id"])
    if before:
        raise RuntimeError("Archive worker did not stop before experiment")
    failure = {}
    if failpoint:
        with_args = (
            "run", "--no-deps", "-d", "-e", f"ARCHIVE_FAILPOINT={failpoint}", "archive",
        )
        container = lab.compose(*with_args).splitlines()[-1]
        labels = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", container))
        if labels.get("com.docker.compose.project") != lab.project or labels.get("com.docker.compose.service") != "archive":
            raise RuntimeError("Archive failpoint container ownership could not be verified")
        wait_until(lambda: docker("inspect", "--format", "{{.State.Status}}", container) == "exited", timeout=30)
        failure = {
            "exit_code": int(docker("inspect", "--format", "{{.State.ExitCode}}", container)),
            "pending_after_exit": pending(lab, auction["id"]),
            "archived_after_exit": len(archived(lab, auction["id"])),
        }
        expected_commits = int(failpoint == "after_commit")
        if failure["exit_code"] == 0 or failure["pending_after_exit"] != 1 or failure["archived_after_exit"] != expected_commits:
            raise RuntimeError(f"Failpoint did not demonstrate {failpoint}: {failure}")
        docker("rm", container)
    started = time.monotonic()
    lab.compose("start", "archive")
    samples = []
    requested = {receipt["request_id"] for receipt in receipts}

    def drained():
        records = archived(lab, auction["id"])
        waiting = pending(lab, auction["id"])
        samples.append({
            "elapsed_seconds": time.monotonic() - started, "pending": waiting,
            "unarchived": len(requested - set(records)), "archived": len(records),
        })
        return records if set(records) == requested and waiting == 0 else None

    rows = wait_until(drained, timeout=45)
    write_json(directory / "backlog.json", samples)
    duplicates = len(rows) - len(set(rows))
    if duplicates:
        raise RuntimeError("Duplicate archive records after recovery")
    return {
        "failpoint": failpoint,
        "accepted": len(receipts),
        "archived": len(rows),
        "duplicate_archive_records": duplicates,
        "pending": samples[-1]["pending"],
        "initial_backlog": len(receipts),
        "recovery_seconds": time.monotonic() - started,
        **failure,
    }


def postgres_unavailable(lab, client, admin, bidder, directory, *_):
    lab.compose("stop", "archive")
    auction = client.create(admin, "PostgreSQL outage")
    receipts = [accepted(client, auction, index, bidder) for index in range(1, 11)]
    postgres = lab.container_id("postgres")
    archive = lab.container_id("archive")
    docker("stop", "--time", "3", postgres)
    # Starting only the validated worker leaves the SQL service offline.
    docker("start", archive)
    source = f"auction:{UUID(auction['id'])}:events"
    retained_count = int(lab.exec("redis", "redis-cli", "XLEN", source))
    readiness = client.http.get("/ready").status_code
    if retained_count != len(receipts) or readiness != 503:
        raise RuntimeError(
            f"PostgreSQL outage observed readiness HTTP {readiness} and {retained_count} surviving Redis entries "
            f"for {len(receipts)} acknowledged bids"
        )
    started = time.monotonic()
    docker("start", postgres)
    wait_until(lambda: client.http.get("/ready").is_success, timeout=30)
    docker("start", archive)
    expected = {receipt["request_id"] for receipt in receipts}

    def drained():
        records = archived(lab, auction["id"])
        return records if set(records) == expected and pending(lab, auction["id"]) == 0 else None

    records = wait_until(drained, timeout=45)
    return {
        "accepted": len(receipts), "retained_while_postgres_unavailable": retained_count,
        "archived": len(records), "duplicate_archive_records": len(records) - len(set(records)),
        "recovery_seconds": time.monotonic() - started,
    }


def record_attempts(url, auction, bidder, journal, indices, tail_ready=None, stop=None):
    acknowledgements = 0
    with AuctionClient(url) as client, journal.open("a", encoding="utf-8") as stream:
        for index in indices:
            if stop is not None and stop.is_set():
                break
            request_id = uuid4()
            amount = auction["starting_price_cents"] + index * auction["minimum_increment_cents"]
            observation = {
                "request_id": str(request_id), "amount_cents": amount, "acknowledged": False,
                "started_monotonic": time.monotonic(),
            }
            try:
                response = client.bid(auction["id"], amount, request_id, bidder)
                observation["response_status"] = response.status_code
                body = response.json()
                observation.update({
                    "acknowledged": response.is_success and body.get("outcome") == "accepted" and not body.get("replayed"),
                    "outcome": body.get("outcome"), "sequence": body.get("sequence"),
                })
            except (httpx.HTTPError, ValueError) as error:
                observation["error"] = type(error).__name__
            observation["observed_monotonic"] = time.monotonic()
            stream.write(json.dumps(observation) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            acknowledgements += observation["acknowledged"]
            if tail_ready is not None and acknowledgements == 5:
                tail_ready.set()
            time.sleep(0.025)
    return acknowledgements


def snapshot_rdb(lab):
    def start_snapshot():
        status = lab.redis_persistence_status()
        if status["rdb_bgsave_in_progress"] == "0":
            result = lab.exec("redis", "redis-cli", "BGSAVE")
            if result == "Background saving started":
                return status
        return None

    before = int(wait_until(start_snapshot, timeout=20)["rdb_saves"])

    def saved():
        status = lab.redis_persistence_status()
        if (int(status["rdb_saves"]) > before and status["rdb_bgsave_in_progress"] == "0"
                and status["rdb_last_bgsave_status"] == "ok"):
            return status
        return None

    return wait_until(saved, timeout=20)


def crash_during_bids(lab, auction, bidder, directory, persistence):
    service = lab.engine
    container = lab.container_id(service)
    journal = directory / "acknowledgements.jsonl"
    if record_attempts(lab.base_url, auction, bidder, journal, range(1, 11)) != 10:
        raise RuntimeError("Expected all 10 initial bids to be acknowledged")
    snapshot = snapshot_rdb(lab) if persistence == "rdb" else None
    tail_ready, stop = Event(), Event()

    def database_up():
        try:
            if service == "redis":
                return docker("exec", container, "redis-cli", "PING", timeout=3) == "PONG"
            docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-U", "auctionlab", "-d", "auctionlab", timeout=3)
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return False

    with ThreadPoolExecutor(1) as executor:
        bidding = executor.submit(record_attempts, lab.base_url, auction, bidder, journal, range(11, 171), tail_ready, stop)
        try:
            if not tail_ready.wait(timeout=15):
                raise RuntimeError("Expected five acknowledged tail bids before the crash")
            if bidding.done():
                raise RuntimeError("Bidding finished before process crash")
            before_crash = lab.redis_persistence_status() if snapshot else None
            started = time.monotonic()
            lab.kill(service)
            stopped = time.monotonic()
            lab.compose("start", service)
            wait_until(database_up, timeout=30, interval=0.05)
            ready_seconds = time.monotonic() - started
            bidding.result(timeout=45)
        finally:
            stop.set()

    attempts = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    after_kill = [row for row in attempts if row["started_monotonic"] >= stopped]
    if not after_kill:
        raise RuntimeError("Expected attempts to continue after the process was killed")
    timing = {
        "database_ready_seconds": ready_seconds,
        "bidding_resumed_seconds": next((
            row["observed_monotonic"] - started for row in after_kill if row["acknowledged"]
        ), None),
        "attempts_started_after_kill": len(after_kill),
        "acknowledged_after_kill": sum(row["acknowledged"] for row in after_kill),
        "acknowledged_before_kill": sum(row["acknowledged"] and row["observed_monotonic"] < started for row in attempts),
    }
    write_json(directory / "crash.json", {
        "auction_id": auction["id"], "killed_service": service, "signal": "SIGKILL",
        "kill_requested_monotonic": started, "kill_returned_monotonic": stopped,
        "rdb_snapshot": snapshot, "rdb_before_crash": before_crash, **timing,
    })
    return attempts, timing, started


def recovery_counts(attempts, primary, started, archive=()):
    good = {row["request_id"] for row in attempts if row["acknowledged"]}
    retained, archived_ids = set(primary), set(archive)
    missing = good - retained - archived_ids
    return {
        "attempted": len(attempts), "acknowledged": len(good),
        "missing_acknowledged": len(missing), "missing_request_ids": sorted(missing),
        "missing_acknowledged_before_kill": sum(
            row["request_id"] in missing and row["observed_monotonic"] < started for row in attempts
        ),
        "stored_without_acknowledgement": len((retained | archived_ids) - good),
        "duplicate_bid_records": len(primary) - len(retained),
    }


def redis_restart(lab, client, admin, bidder, directory, _failpoint, persistence):
    auction = client.create(admin, "Redis process restart")
    attempts, timing, started = crash_during_bids(lab, auction, bidder, directory, persistence)
    # Read Redis directly because the API fences uncertain active auctions.
    raw = lab.exec("redis", "redis-cli", "--json", "XRANGE", f"auction:{auction['id']}:events", "-", "+")
    retained = []
    for _stream_id, fields in json.loads(raw):
        entry = dict(zip(fields[::2], fields[1::2], strict=True)) if isinstance(fields, list) else fields
        if embedded := entry.get("event"):
            entry = json.loads(embedded)
        if request := entry.get("request_id"):
            retained.append(request)
    sql = archived(lab, auction["id"])
    good = {row["request_id"] for row in attempts if row["acknowledged"]}
    snapshot = client.http.get(f"/api/auctions/{auction['id']}")
    live = snapshot.json()
    redis_state = lab.exec("redis", "redis-cli", "HGET", f"auction:{auction['id']}", "sequence")
    probe = client.bid(auction["id"], attempts[-1]["amount_cents"] + auction["minimum_increment_cents"], uuid4(), bidder)
    guarded = probe.status_code == 503 and probe.json().get("outcome") == "recovery_required"
    if not guarded:
        raise RuntimeError(f"Expected active auction quarantine after Redis restart, received HTTP {probe.status_code}")
    return {
        **timing, **recovery_counts(attempts, retained, started, sql),
        "recovered_in_redis": len(good & set(retained)),
        "recovered_archive_only": len(good & (set(sql) - set(retained))),
        "duplicate_archive_records": len(sql) - len(set(sql)),
        "redis_snapshot_sequence": int(redis_state) if redis_state else None,
        "snapshot_http_status": snapshot.status_code,
        "snapshot_status": live.get("status", live.get("outcome")),
        "redis_readiness_seconds": timing["database_ready_seconds"],
        "recovery_seconds": time.monotonic() - started,
        "bidding_guard_observed": guarded,
    }


def postgres_restart(lab, client, admin, bidder, directory, _failpoint, persistence):
    auction = client.create(admin, "PostgreSQL process restart")
    attempts, timing, started = crash_during_bids(lab, auction, bidder, directory, persistence)
    auction_id = UUID(auction["id"])
    raw = lab.exec(
        "postgres", "sh", "-ec",
        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"', "psql",
        "SELECT json_build_object('request_id', b.request_id, 'sequence', b.sequence, "
        "'amount_cents', b.amount_cents, 'bidder_id', b.bidder_id, 'event_matches', "
        "(e.type = 'bid_accepted' AND e.request_id = b.request_id AND e.amount_cents = b.amount_cents "
        "AND e.bidder_id = b.bidder_id AND e.occurred_at_ms = b.occurred_at_ms)) "
        "FROM accepted_bids b LEFT JOIN auction_events e USING (auction_id, sequence) "
        f"WHERE b.auction_id = '{auction_id}' ORDER BY b.sequence",
    )
    history = [json.loads(line) for line in raw.splitlines()]
    write_json(directory / "recovered_history.json", history)
    view = wait_until(lambda: client.snapshot(auction["id"]), timeout=20)
    recovered = {row["request_id"]: row for row in history}
    last = history[-1] if history else None
    projection_matches = bool(last and view["status"] == "open" and view["bid_count"] == len(history)
                              and view["sequence"] == last["sequence"]
                              and view["current_price_cents"] == last["amount_cents"]
                              and view["leader_id"] == last["bidder_id"])
    payloads_match = all(
        (row["sequence"], row["amount_cents"]) == (recovered[row["request_id"]]["sequence"], recovered[row["request_id"]]["amount_cents"])
        for row in attempts if row["acknowledged"] and row["request_id"] in recovered
    )
    first = attempts[0]
    retry = client.bid(auction["id"], first["amount_cents"], first["request_id"], bidder).json()
    retry_matches = bool(retry.get("replayed") and retry.get("outcome") == "accepted"
                         and retry.get("sequence") == first["sequence"])
    probe = accepted(client, auction, 171, bidder)
    continued = client.snapshot(auction["id"])
    probe_matches = bool(last and probe["sequence"] == last["sequence"] + 1
                         and continued["sequence"] == probe["sequence"]
                         and continued["bid_count"] == len(history) + 1)
    if timing["bidding_resumed_seconds"] is None:
        timing["bidding_resumed_seconds"] = time.monotonic() - started
    return {
        **timing, **recovery_counts(attempts, [row["request_id"] for row in history], started),
        "recovered_in_postgres": sum(row["acknowledged"] and row["request_id"] in recovered for row in attempts),
        "sequence_gaps": sum(row["sequence"] != expected for expected, row in enumerate(history, 1)),
        "events_match_history": all(row["event_matches"] for row in history),
        "acknowledged_payloads_match": payloads_match, "projection_matches_history": projection_matches,
        "receipt_replayed": retry_matches, "post_restart_probe_sequence": probe["sequence"],
        "post_restart_probe_matches": probe_matches,
        "recovery_seconds": time.monotonic() - started,
    }

def run(scenario, mode, persistence, failpoint, output, repetition):
    name = uuid4().hex[:12]
    directory = output / name
    directory.mkdir(parents=True)
    engine = "postgres" if scenario == "postgres_crash" else "redis"
    manifest = {
        "id": name, "experiment": "reliability", "scenario": scenario, "engine": engine,
        "event_mode": mode, "persistence": persistence, "created_at": utc_now(),
        "repetition": repetition,
        "git_commit": git_commit(),
        "packages": {package: version(package) for package in ("httpx", "websocket-client")},
        "status": "running",
    }
    write_json(directory / "manifest.json", manifest)
    try:
        with ComposeLab(engine, mode, persistence) as lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            services = lab.compose("ps", "--services", "--status", "running").splitlines()
            manifest["environment"]["running_services"] = sorted(services)
            write_json(directory / "manifest.json", manifest)
            if engine == "postgres" and ("redis" in services
                    or manifest["environment"]["postgres_settings"][:2] != ["on", "on"]):
                raise RuntimeError("Expected a PostgreSQL-only stack with fsync and synchronous_commit on")
            admin = client.login("demo_admin")
            bidder = client.login("bidder_001")
            handler = {
                "viewer": viewer, "archive": archive_failure, "backlog": archive_failure,
                "postgres": postgres_unavailable, "redis": redis_restart, "postgres_crash": postgres_restart,
            }[scenario]
            metrics = handler(lab, client, admin, bidder, directory, failpoint, persistence)
            if engine == "redis":
                manifest["environment"]["redis_persistence_final"] = lab.redis_persistence_status()
            write_json(directory / "metrics.json", metrics)
            if scenario == "postgres_crash" and (
                metrics["sequence_gaps"] or metrics["duplicate_bid_records"]
                or not all(metrics[key] for key in ("events_match_history", "acknowledged_payloads_match",
                                                   "projection_matches_history", "receipt_replayed", "post_restart_probe_matches"))
            ):
                raise RuntimeError("Recovered PostgreSQL history, projection, or receipt checks failed")
            if scenario == "viewer":
                required_replays = metrics["missed_events"] if mode == "streams" else 0
                if metrics["replayed_events"] != required_replays or not metrics["resumed_live_delivery"] or not metrics["current_state_correct"] or metrics["duplicate_events"]:
                    raise RuntimeError(f"Unexpected viewer recovery observations: {metrics}")
        manifest["status"] = "completed"
    except Exception as error:
        manifest["status"] = "failed"
        manifest["error"] = str(error)
        raise
    finally:
        manifest["finished_at"] = utc_now()
        write_json(directory / "manifest.json", manifest)


def configurations(args):
    scenarios = SCENARIOS if args.scenario == "full" else ("redis", "postgres_crash") if args.scenario == "crashes" else (args.scenario,)
    for scenario in scenarios:
        if scenario == "postgres_crash":
            yield scenario, "sql", "wal_sync", None
            continue
        modes = [args.event_mode or "streams"]
        if scenario == "viewer" and args.event_mode is None:
            modes = ["pubsub", "streams"]
        policies = [args.persistence or "aof_everysec"]
        if scenario == "redis" and args.scenario in ("full", "crashes") and args.persistence is None:
            policies = PERSISTENCE
        failpoints = ("before_commit", "after_commit") if scenario == "archive" else (None,)
        for mode in modes:
            for persistence in policies:
                for failpoint in failpoints:
                    yield scenario, mode, persistence, failpoint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=(*SCENARIOS, "full", "crashes"), default="viewer")
    parser.add_argument("--event-mode", choices=("pubsub", "streams"))
    parser.add_argument("--persistence", choices=PERSISTENCE)
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    failures = 0
    planned = list(configurations(args))
    for repetition in range(1, args.repetitions + 1):
        ordered = list(planned)
        if args.scenario == "crashes":
            Random(repetition).shuffle(ordered)
        for scenario, mode, persistence, failpoint in ordered:
            print(f"Running {scenario} ({mode}, {persistence}, {failpoint or 'normal worker'}, repetition {repetition})", flush=True)
            try:
                run(scenario, mode, persistence, failpoint, args.output, repetition)
            except Exception as error:
                failures += 1
                print(f"Scenario failed: {error}", flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
