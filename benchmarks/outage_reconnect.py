"""Watchers that reconnect with a recorded sequence during a database outage."""

from collections import Counter, defaultdict
import json
from math import ceil
import time

import websocket

from benchmarks.lab import AuctionClient

SOCKET_ERRORS = (OSError, ValueError, RuntimeError, websocket.WebSocketException)
RETRY_INTERVAL = 0.5
SNAPSHOT_TIMEOUT = 3


def frame(socket, start, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            raw = socket.recv()
            if not raw:
                raise RuntimeError("socket_closed")
            return time.monotonic() - start, json.loads(raw)
        except websocket.WebSocketTimeoutException:
            continue
    raise TimeoutError("snapshot_timeout")


def connect_watch(base_url, auction, ready, stop, viewer, schedule, clock, delay):
    """Capture the original cursor, then start immediate or delayed retry attempts."""
    socket = None
    try:
        with AuctionClient(base_url) as client:
            socket = client.websocket(auction, timeout=SNAPSHOT_TIMEOUT)
            socket.settimeout(.25)
            _, message = frame(socket, 0, SNAPSHOT_TIMEOUT)
            if message["type"] != "snapshot":
                raise RuntimeError("missing_initial_snapshot")
            viewer["cursor"] = message["auction"]["sequence"]
            viewer["ready"] = True
            ready.set()
            while not stop.is_set() and not schedule["offline"].is_set():
                try:
                    raw = socket.recv()
                    if not raw:
                        raise RuntimeError("socket_closed")
                    message = json.loads(raw)
                except websocket.WebSocketTimeoutException:
                    continue
                at = time.monotonic()
                if message["type"] == "heartbeat":
                    viewer["heartbeats"].append(at)
                elif message["type"] == "event" and message["event"]["type"] == "bid_accepted":
                    event = message["event"]
                    viewer["events"].append((at, event["request_id"], event["sequence"]))
                    viewer["cursor"] = event["sequence"]
                elif message["type"] == "snapshot":
                    viewer["cursor"] = message["auction"]["sequence"]
    except SOCKET_ERRORS as error:
        viewer.update(failure=str(error) or type(error).__name__, failed_at=time.monotonic())
    finally:
        ready.set()
        if socket is not None:
            socket.shutdown()

    if not viewer["ready"]:
        return
    viewer["disconnected_at"] = time.monotonic()
    while not schedule["offline"].is_set():
        if stop.wait(.05):
            return
    gate = time.monotonic()
    if viewer["cohort"] == "delayed":
        while not schedule["restart"].is_set():
            if stop.wait(.05):
                return
        gate = schedule["restart_at"] + delay
        if stop.wait(max(0, gate - time.monotonic())):
            return
    start = clock()
    viewer["eligible_seconds"] = gate - start
    while not stop.is_set():
        attempt = {"started_seconds": time.monotonic() - start, "events": [], "snapshots": []}
        viewer["attempts"].append(attempt)
        socket = None
        try:
            with AuctionClient(base_url) as client:
                socket = client.websocket(auction, after=viewer["cursor"], timeout=SNAPSHOT_TIMEOUT)
                socket.settimeout(.25)
                deadline = time.monotonic() + SNAPSHOT_TIMEOUT
                while not stop.is_set():
                    try:
                        raw = socket.recv()
                        if not raw:
                            raise RuntimeError("socket_closed")
                        message = json.loads(raw)
                    except websocket.WebSocketTimeoutException:
                        if not attempt["snapshots"] and time.monotonic() >= deadline:
                            raise TimeoutError("snapshot_timeout")
                        continue
                    at = time.monotonic() - start
                    if message["type"] == "snapshot":
                        attempt["snapshots"].append({"seconds": at, "sequence": message["auction"]["sequence"],
                            "amount_cents": message["auction"]["current_price_cents"], "leader_id": message["auction"]["leader_id"],
                            "status": message["auction"]["status"]})
                    elif message["type"] == "event" and message["event"]["type"] == "bid_accepted":
                        event = message["event"]
                        attempt["events"].append({"seconds": at, "sequence": event["sequence"], "request_id": event["request_id"],
                                                 "amount_cents": event["amount_cents"], "leader_id": event["bidder_id"]})
        except SOCKET_ERRORS as error:
            if not stop.is_set():
                attempt["error"] = str(error) or type(error).__name__
        finally:
            if socket is not None:
                socket.shutdown()
            attempt["finished_seconds"] = time.monotonic() - start
        if any(snapshot["status"] == "open" for snapshot in attempt["snapshots"]):
            return
        stop.wait(RETRY_INTERVAL)


def percentile(values, fraction):
    return sorted(values)[ceil(len(values) * fraction) - 1] if values else None


def assess(viewers, history, acknowledgements, clock, phases, write_json, write_rows, directory):
    by_auction = defaultdict(dict)
    for row in history.values():
        if row["auction_id"] in viewers:
            by_auction[row["auction_id"]][row["sequence"]] = row
    ack_by_auction = defaultdict(list)
    for row in acknowledgements:
        if row["auction_id"] in viewers:
            ack_by_auction[row["auction_id"]].append(row)
    rows = []
    for auction, viewer in viewers.items():
        auction_history = by_auction[auction]
        cursor = viewer["cursor"]
        cohort = viewer["cohort"]
        attempts = viewer["attempts"]
        row = {"auction_id": auction, "cohort": cohort, "cursor": cursor,
               "disconnected_seconds": viewer["disconnected_at"] - clock, "eligible_seconds": viewer.get("eligible_seconds"),
               "attempts": len(attempts), "failed_before_snapshot": 0, "verified_snapshot": False,
               "invalid_snapshots": 0, "live_frames": 0, "invalid_frames": 0, "live_missed": 0,
               "missed_while_disconnected": 0, "replayed": 0, "snapshot_only": 0,
               "duplicates": 0, "out_of_order": 0}
        delivered = []
        for attempt in attempts:
            floor = max((ack["sequence"] for ack in ack_by_auction[auction]
                         if ack["completed_seconds"] <= attempt["started_seconds"]), default=cursor)
            for snapshot in attempt["snapshots"]:
                seq = snapshot["sequence"]
                bid = auction_history.get(seq, {"amount_cents": 1000, "bidder_id": None} if seq == 0 else {})
                good = (snapshot["status"] == "open" and seq >= max(cursor, floor)
                        and snapshot["amount_cents"] == bid.get("amount_cents")
                        and snapshot["leader_id"] == bid.get("bidder_id"))
                row["invalid_snapshots"] += not good
                if good and not row["verified_snapshot"]:
                    row.update(verified_snapshot=True, verified_snapshot_seconds=snapshot["seconds"], snapshot_sequence=seq,
                               since_eligible_ms=(snapshot["seconds"] - viewer["eligible_seconds"]) * 1000,
                               since_successful_attempt_ms=(snapshot["seconds"] - attempt["started_seconds"]) * 1000,
                               since_restart_ms=(snapshot["seconds"] - phases["restart_requested"]) * 1000)
            if not row["verified_snapshot"]:
                row["failed_before_snapshot"] += 1
            for event in attempt["events"]:
                bid = auction_history.get(event["sequence"], {})
                if (event["request_id"], event["amount_cents"], event["leader_id"]) != (
                        bid.get("request_id"), bid.get("amount_cents"), bid.get("bidder_id")):
                    row["invalid_frames"] += 1
                delivered.append(event)
        observed = [event["sequence"] for event in delivered]
        counts = Counter(observed)
        row["duplicates"] = sum(n - 1 for n in counts.values()) + sum(seq <= cursor for seq in counts)
        row["out_of_order"] = sum(left > right for left, right in zip(observed, observed[1:]))
        if row["verified_snapshot"]:
            boundary = row["snapshot_sequence"]
            missing = set(range(cursor + 1, boundary + 1))
            replayed = {event["sequence"] for event in delivered if event["seconds"] <= row["verified_snapshot_seconds"]}
            live_expected = {ack["sequence"] for ack in ack_by_auction[auction] if ack["sequence"] > boundary}
            row.update(missed_while_disconnected=len(missing), replayed=len(missing & replayed),
                       snapshot_only=len(missing - replayed), live_frames=sum(seq > boundary for seq in observed),
                       live_missed=len(live_expected - counts.keys()))
        rows.append(row)
    write_json(directory / "reconnect_attempts.json", {auction: viewer["attempts"] for auction, viewer in viewers.items()})
    write_rows(directory / "reconnect_watchers.csv", rows)
    write_rows(directory / "reconnect_sql_history.csv",
               [bid for history in by_auction.values() for bid in history.values()])
    metrics = {}
    for cohort in ("immediate", "delayed"):
        selected = [row for row in rows if row["cohort"] == cohort]
        verified = [row for row in selected if row["verified_snapshot"]]
        prefix = f"reconnect_{cohort}_"
        metrics.update({prefix + "watchers": len(selected), prefix + "verified": len(verified),
                        prefix + "offline_verified": sum(row["verified_snapshot_seconds"] < phases["restart_requested"] for row in verified)})
        for field in ("attempts", "failed_before_snapshot", "missed_while_disconnected", "replayed", "snapshot_only",
                      "duplicates", "invalid_snapshots", "invalid_frames", "out_of_order", "live_missed"):
            metrics[prefix + field] = sum(row[field] for row in selected)
        for field in ("since_eligible_ms", "since_successful_attempt_ms", "since_restart_ms"):
            for quantile, fraction in (("p50", .50), ("p95", .95)):
                metrics[prefix + field + "_" + quantile] = percentile([row[field] for row in verified], fraction)
    return metrics
