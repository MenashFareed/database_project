"""Collect Docker resource stats and application state without contributing workload traffic."""

import json
import os
import time

import gevent
import httpx

from benchmarks.lab import docker, utc_now


def monitor(lab, stop, rows, samples, interval=2, include_system=True):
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
