"""Exercise event replay, archival and Redis process recovery in disposable local labs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import UUID, uuid4

import httpx
import websocket

from benchmarks.lab import AuctionClient, ComposeLab, RESULTS, docker, git_commit, utc_now, wait_until, write_json

SCENARIOS = ("viewer", "archive", "backlog", "postgres", "redis")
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


def archive_failure(lab, client, admin, bidder, directory, failpoint):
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


def record_attempts(url, auction, bidder, journal):
    with AuctionClient(url) as client, journal.open("w", encoding="utf-8") as stream:
        for index in range(1, 101):
            request_id = uuid4()
            try:
                response = client.bid(auction["id"], auction["starting_price_cents"] + index * 25, request_id, bidder)
                body = response.json()
                observation = {
                    "request_id": str(request_id), "response_status": response.status_code,
                    "acknowledged": response.is_success and body.get("outcome") == "accepted" and not body.get("replayed"),
                    "outcome": body.get("outcome"), "sequence": body.get("sequence"),
                }
            except (httpx.HTTPError, ValueError) as error:
                observation = {"request_id": str(request_id), "acknowledged": False, "error": type(error).__name__}
            stream.write(json.dumps(observation) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            time.sleep(0.02)


def redis_restart(lab, client, admin, bidder, directory, *_):
    auction = client.create(admin, "Redis process restart")
    journal = directory / "acknowledgements.jsonl"
    with ThreadPoolExecutor(1) as executor:
        bidding = executor.submit(record_attempts, lab.base_url, auction, bidder, journal)
        def has_initial_acknowledgement():
            return journal.exists() and '"acknowledged": true' in journal.read_text(encoding="utf-8")
        wait_until(has_initial_acknowledgement, timeout=15)
        if bidding.done():
            raise RuntimeError("Bidding finished before process crash")
        started = time.monotonic()
        lab.kill("redis")
        lab.compose("start", "redis")

        def ping():
            try:
                return lab.exec("redis", "redis-cli", "PING") == "PONG"
            except subprocess.CalledProcessError:
                return False

        wait_until(ping, timeout=30)
        service_seconds = time.monotonic() - started
        bidding.result(timeout=30)

    attempts = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    good = {row["request_id"] for row in attempts if row["acknowledged"]}
    # Read Redis directly. The API can deliberately block reads or writes during recovery.
    raw = lab.exec("redis", "redis-cli", "--json", "XRANGE", f"auction:{auction['id']}:events", "-", "+")
    values = json.loads(raw)
    retained = set()
    for _stream_id, fields in values:
        entry = dict(zip(fields[::2], fields[1::2], strict=True)) if isinstance(fields, list) else fields
        embedded = entry.get("event")
        if embedded:
            entry = json.loads(embedded)
        if request := entry.get("request_id"):
            retained.add(request)
    sql = archived(lab, auction["id"])
    records = set(sql)
    snapshot = client.http.get(f"/api/auctions/{auction['id']}")
    live = snapshot.json()
    redis_state = lab.exec("redis", "redis-cli", "HGET", f"auction:{auction['id']}", "sequence")
    probe = client.bid(auction["id"], auction["starting_price_cents"] + 101 * 25, uuid4(), bidder)
    guarded = probe.status_code == 503 and probe.json().get("outcome") == "recovery_required"
    if not guarded:
        raise RuntimeError(f"Expected active auction quarantine after Redis restart, received HTTP {probe.status_code}")
    completed = time.monotonic() - started
    return {
        "attempted": len(attempts),
        "acknowledged": len(good),
        "recovered_in_redis": len(good & retained),
        "recovered_archive_only": len(good & (records - retained)),
        "missing_acknowledged": len(good - retained - records),
        "missing_request_ids": sorted(good - retained - records),
        "stored_without_acknowledgement": len((retained | records) - good),
        "duplicate_archive_records": len(sql) - len(records),
        "redis_snapshot_sequence": int(redis_state) if redis_state else None,
        "snapshot_http_status": snapshot.status_code,
        "snapshot_status": live.get("status", live.get("outcome")),
        "redis_readiness_seconds": service_seconds,
        "recovery_seconds": completed,
        "bidding_guard_observed": guarded,
    }


def run(scenario, mode, persistence, failpoint, output):
    name = uuid4().hex[:12]
    directory = output / name
    directory.mkdir(parents=True)
    manifest = {
        "id": name, "experiment": "reliability", "scenario": scenario, "engine": "redis",
        "event_mode": mode, "persistence": persistence, "created_at": utc_now(),
        "git_commit": git_commit(),
        "packages": {package: version(package) for package in ("httpx", "websocket-client")},
        "status": "running",
    }
    write_json(directory / "manifest.json", manifest)
    try:
        with ComposeLab(event_mode=mode, persistence=persistence) as lab, AuctionClient(lab.base_url) as client:
            manifest["environment"] = lab.settings()
            admin = client.login("demo_admin")
            bidder = client.login("bidder_001")
            handler = {
                "viewer": viewer, "archive": archive_failure, "backlog": archive_failure,
                "postgres": postgres_unavailable, "redis": redis_restart,
            }[scenario]
            metrics = handler(lab, client, admin, bidder, directory, failpoint)
            manifest["environment"]["redis_persistence_final"] = lab.redis_persistence_status()
            write_json(directory / "metrics.json", metrics)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=(*SCENARIOS, "full"), default="viewer")
    parser.add_argument("--event-mode", choices=("pubsub", "streams"))
    parser.add_argument("--persistence", choices=PERSISTENCE)
    parser.add_argument("--output", type=Path, default=RESULTS / "raw")
    args = parser.parse_args()
    scenarios = SCENARIOS if args.scenario == "full" else (args.scenario,)
    failures = 0
    for scenario in scenarios:
        modes = [args.event_mode or "streams"]
        if scenario == "viewer" and args.event_mode is None:
            modes = ["pubsub", "streams"]
        policies = [args.persistence or "aof_everysec"]
        if scenario == "redis" and args.scenario == "full" and args.persistence is None:
            policies = PERSISTENCE
        failpoints = ("before_commit", "after_commit") if scenario == "archive" else (None,)
        for mode in modes:
            for persistence in policies:
                for failpoint in failpoints:
                    print(f"Running {scenario} ({mode}, {persistence}, {failpoint or 'normal worker'})", flush=True)
                    try:
                        run(scenario, mode, persistence, failpoint, args.output)
                    except Exception as error:
                        failures += 1
                        print(f"Scenario failed: {error}", flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
