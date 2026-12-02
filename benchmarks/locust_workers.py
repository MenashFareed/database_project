"""Independent Locust processes with a shared monotonic measurement window."""

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from benchmarks.run_experiments import Bidder, Environment, Event, Samples, csv_rows, gevent, monitor
from benchmarks.run_experiments import observe_events
from benchmarks.lab import wait_until, write_json
from benchmarks.locustfile import Workload

INTERVAL = 0.5


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def worker(directory, index):
    plan = read(directory / f"worker-{index}.json")
    environment = Environment(user_classes=[Bidder], host=plan["url"])
    environment.auction_workload = Workload(plan["seed"], plan["auctions"], plan["tokens"], plan["first_slot"])
    samples = Samples()
    environment.experiment_samples = samples
    environment.events.request.add_listener(samples.request)
    runner = environment.create_local_runner()
    arrivals = []
    try:
        size = len(plan["tokens"])
        runner.start(size, spawn_rate=size * 2)
        wait_until(lambda: runner.user_count == size, timeout=30, interval=.05)
        write_json(directory / f"ready-{index}.json", {"clients": runner.user_count})
        marker = directory / "start.json"
        wait_until(marker.exists, timeout=45 + plan["warmup"], interval=.025)
        schedule = read(marker)
        start, duration = schedule["monotonic"], schedule["duration"]
        gevent.sleep(max(0, start - time.monotonic()))
        cpu_start = time.process_time()
        samples.wall_start = schedule["wall"]
        samples.stop_at = start + duration
        samples.measuring = True
        index_in_window = 0
        while index_in_window * INTERVAL < duration:
            gevent.sleep(max(0, start + index_in_window * INTERVAL - time.monotonic()))
            arrivals.append({"index": index_in_window, "observed_seconds": time.monotonic() - start,
                             "active_clients": runner.user_count, "target_clients": size, **samples.counts})
            index_in_window += 1
        gevent.sleep(max(0, start + duration - time.monotonic()))
        samples.measuring = False
        result = {"cpu_percent": 100 * (time.process_time() - cpu_start) / duration,
                  "stop_lateness_seconds": time.monotonic() - start - duration,
                  "arrivals": arrivals, "counts": samples.counts,
                  "histograms": {key: list(hist.items()) for key, hist in samples.histograms.items()},
                  "activity": samples.auction_activity}
        write_json(directory / f"result-{index}.json", result)
    finally:
        runner.quit()


def distributed(lab, client, trial, target_ids, tokens, directory, merged):
    resources, system, arrivals, workers = [], [], [], []
    stop, viewer_ready = Event(), Event()
    events = gevent.spawn(observe_events, client, target_ids[0], merged, stop, viewer_ready)
    resource_task = None
    with TemporaryDirectory(prefix="auction-locust-") as scratch:
        scratch = Path(scratch)
        processes = []
        try:
            if not viewer_ready.wait(timeout=8):
                events.get(timeout=.1)
                raise TimeoutError("Instrumented WebSocket did not receive a snapshot")
            for index in range(trial.workers):
                first = index * len(tokens) // trial.workers
                end = (index + 1) * len(tokens) // trial.workers
                write_json(scratch / f"worker-{index}.json", {"url": lab.base_url, "seed": trial.seed,
                           "auctions": target_ids, "tokens": tokens[first:end], "first_slot": first,
                           "warmup": trial.warmup_seconds})
                with (directory / f"worker-{index}.log").open("w", encoding="utf-8") as log:
                    processes.append(subprocess.Popen([sys.executable, "-m", "benchmarks.locust_workers",
                                                      str(scratch), str(index)], stdout=log, stderr=subprocess.STDOUT))

            def all_ready():
                for index, process in enumerate(processes):
                    if process.poll() is not None:
                        raise RuntimeError(f"Locust worker {index} exited during startup")
                return all((scratch / f"ready-{index}.json").is_file() for index in range(trial.workers))

            wait_until(all_ready, timeout=45, interval=.05)
            lead = max(.5, trial.warmup_seconds)
            start = time.monotonic() + lead
            merged.wall_start = time.time() + lead
            write_json(scratch / "start.json", {"monotonic": start, "wall": merged.wall_start,
                                               "duration": trial.measurement_seconds})
            gevent.sleep(max(0, start - time.monotonic()))
            merged.measuring = True
            resource_task = gevent.spawn(monitor, lab, stop, resources, system, archive_heartbeat_only=True,
                                         archive_counts=trial.engine == "redis")
            gevent.sleep(max(0, start + trial.measurement_seconds - time.monotonic()))
            merged.measuring = False
            stop.set()
            if events.ready():
                events.get()
                raise RuntimeError("Instrumented WebSocket exited before measurement completed")
            for index, process in enumerate(processes):
                if process.wait(timeout=15):
                    raise RuntimeError(f"Locust worker {index} failed. See its saved log.")
                result = read(scratch / f"result-{index}.json")
                workers.append({"worker": index, "cpu_percent": result["cpu_percent"],
                                "stop_lateness_seconds": result["stop_lateness_seconds"],
                                "clients": result["arrivals"][0]["target_clients"],
                                "requests": result["counts"].get("requests", 0)})
                merged.counts.update(result["counts"])
                for label, histogram in result["histograms"].items():
                    merged.histograms[label].update(dict(histogram))
                for auction_id, counts in result["activity"].items():
                    merged.auction_activity[auction_id].update(counts)
                arrivals.append(result["arrivals"])
            combined_arrivals = []
            for index, batch in enumerate(zip(*arrivals, strict=True)):
                totals = Counter()
                for row in batch:
                    totals.update({key: value for key, value in row.items() if key not in ("observed_seconds", "index")})
                combined_arrivals.append({"elapsed_seconds": index * INTERVAL,
                                          "worker_max_sample_delay_seconds": max(row["observed_seconds"] for row in batch) - index * INTERVAL,
                                          **totals})
            return resources, system, combined_arrivals, workers
        finally:
            merged.measuring = False
            stop.set()
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
            gevent.killall([task for task in (events, resource_task) if task is not None], block=True)
            csv_rows(directory / "workers.csv", workers)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("index", type=int)
    arguments = parser.parse_args()
    worker(arguments.directory, arguments.index)
