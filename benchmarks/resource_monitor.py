"""Collect Docker resource stats and application state without contributing workload traffic."""

import json
import os
import time

import gevent
import httpx

from benchmarks.lab import docker, utc_now


def archive_heartbeat(lab, include_counts=False):
    # The large-catalog experiment avoids scanning every Stream through the API.
    counts = ", 'persisted_bids', (SELECT count(*) FROM accepted_bids)" if include_counts else ""
    raw = lab.exec(
        "postgres", "sh", "-ec",
        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"', "psql",
        "SELECT json_build_object('lag_ms', detail->'lag_ms', "
        f"'heartbeat_age_ms', floor(extract(epoch FROM clock_timestamp() - updated_at) * 1000){counts}) "
        "FROM worker_heartbeats WHERE worker = 'archive'",
    )
    return json.loads(raw) if raw else {}


def monitor(lab, stop, rows, samples, interval=2, include_system=True, archive_heartbeat_only=False, archive_counts=False):
    names = ["api", "postgres", "closure"]
    if lab.engine == "redis":
        names.extend(["redis", "archive", "recovery"])
    if os.getenv("AUCTIONLAB_CONNECT_RUNNER") == "1":
        names.append("load_generator")
    ids = {lab.container_id(name)[:12]: name for name in names if name != "load_generator"}
    if "load_generator" in names:
        ids[lab.runner[:12]] = "load_generator"
    started = time.monotonic()
    while not stop.is_set():
        now = utc_now()
        elapsed = round(time.monotonic() - started, 4)
        try:
            stats = docker("stats", "--no-stream", "--format", "{{json .}}", *ids)
            for row in filter(None, stats.splitlines()):
                point = json.loads(row)
                rows.append({"timestamp": now, "elapsed_seconds": elapsed, "service": ids[point["ID"]], **point})
        except Exception as error:
            samples.append({"elapsed_seconds": elapsed, "docker_error": type(error).__name__})
        if not include_system:
            gevent.sleep(interval)
            continue
        try:
            if archive_heartbeat_only and lab.engine == "redis":
                observation_start = time.monotonic()
                url = f"{lab.base_url}/api/metrics"
                if archive_counts:
                    before = httpx.get(url, timeout=3, trust_env=False).raise_for_status().json()["accepted_bids"]
                archive = archive_heartbeat(lab, include_counts=archive_counts)
                if archive_counts and "persisted_bids" in archive:
                    after = httpx.get(url, timeout=3, trust_env=False).raise_for_status().json()["accepted_bids"]
                    # Accepted HTTP outcomes and SQL row counts are monotonic in the isolated run.
                    # SQL may also overtake the HTTP outcome counter for an in-flight bid.
                    archive.update(accepted_before=before, accepted_after=after,
                                   backlog_lower=max(0, before - archive["persisted_bids"]),
                                   backlog_upper=max(0, after - archive["persisted_bids"]))
                samples.append({"timestamp": now, "elapsed_seconds": observation_start - started,
                                "sample_finished_seconds": time.monotonic() - started, "system": {"archive": archive}})
                gevent.sleep(interval)
                continue
            endpoint = "/api/system/status" if lab.engine == "redis" else "/api/metrics"
            state = httpx.get(f"{lab.base_url}{endpoint}", timeout=3, trust_env=False).raise_for_status().json()
            sample = {"timestamp": now, "elapsed_seconds": elapsed, "system": state}
            if lab.engine == "redis":
                info = lab.exec("redis", "redis-cli", "INFO", "memory")
                sample["redis_used_memory_bytes"] = int(next(line.split(":")[1] for line in info.splitlines() if line.startswith("used_memory:")))
            samples.append(sample)
        except Exception as error:
            samples.append({"elapsed_seconds": elapsed, "system_error": type(error).__name__})
        gevent.sleep(interval)
