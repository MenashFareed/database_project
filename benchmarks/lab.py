"""An isolated Compose project per trial, with a verified Docker ownership boundary."""

from contextlib import AbstractContextManager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import websocket

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
PROJECT_PATTERN = re.compile(r"auctionlab-exp-[0-9a-f]{12}\Z")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def git_commit():
    if injected := os.getenv("AUCTIONLAB_GIT_COMMIT"):
        return injected
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
        ).stdout.strip() or None
    except FileNotFoundError:
        return None


def docker(*args, check=True, timeout=1800):
    return subprocess.run(
        ["docker", *args], cwd=ROOT, text=True, capture_output=True,
        check=check, timeout=timeout,
    ).stdout.strip()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)


class ComposeLab(AbstractContextManager):
    def __init__(self, engine="redis", event_mode="streams", persistence="none", bidder_count=499, *, overrides=()):
        if not 1 <= bidder_count <= 1000:
            raise ValueError("bidder_count must be between 1 and 1000")
        self.project = f"auctionlab-exp-{uuid4().hex[:12]}"
        self.network = f"{self.project}_default"
        self.env = {
            **os.environ,
            "APP_MODE": "benchmark",
            "BIDDING_ENGINE": engine,
            "EVENT_MODE": "streams" if event_mode == "sql" else event_mode,
            "REDIS_PERSISTENCE": persistence if engine == "redis" else "none",
            "SEED_DEMO_AUCTIONS": "0",
            "SEED_BIDDER_COUNT": str(bidder_count),
            "API_PORT": "0",
            "POOL_SIZE": "16",
            "ARCHIVE_BATCH_SIZE": "100",
            "ARCHIVE_CLAIM_IDLE_MS": "1000",
            "ARCHIVE_FAILPOINT": "",
        }
        self.engine = engine
        self.overrides = overrides
        self.runner = None
        self.base_url = None

    def compose(self, *args, check=True):
        command = [
            "docker", "compose", "--project-name", self.project,
            "--project-directory", str(ROOT), "-f", str(ROOT / "docker-compose.yml"),
            "-f", str(ROOT / "benchmarks" / "isolated.yml"),
        ]
        if self.engine == "postgres":
            command.extend(["-f", str(ROOT / "benchmarks" / "isolated_postgres.yml")])
        for override in self.overrides:
            command.extend(["-f", str(ROOT / "benchmarks" / override)])
        command.extend(args)
        result = subprocess.run(
            command, cwd=ROOT, env=self.env, text=True, capture_output=True, timeout=1800,
        )
        if result.returncode and check:
            raise RuntimeError(f"Compose {' '.join(args)} failed: {result.stderr[-5000:]}")
        return result.stdout.strip()

    def __enter__(self):
        services = ["api", "closure"]
        if self.engine == "redis":
            services.extend(["archive", "recovery"])
        try:
            self.compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "120", *services)
            api_id = self.container_id("api")
            if os.getenv("AUCTIONLAB_CONNECT_RUNNER") == "1":
                runner = socket.gethostname()
                docker("network", "connect", self.network, runner)
                self.runner = runner
                inspect = json.loads(docker("inspect", api_id))[0]
                address = inspect["NetworkSettings"]["Networks"][self.network]["IPAddress"]
                self.base_url = f"http://{address}:8000"
            else:
                endpoint = self.compose("port", "api", "8000").splitlines()[0]
                self.base_url = f"http://127.0.0.1:{endpoint.rsplit(':', 1)[1]}"
            wait_until(lambda: httpx.get(f"{self.base_url}/ready", timeout=3, trust_env=False).is_success, timeout=30)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_exc):
        if PROJECT_PATTERN.fullmatch(self.project) is None:
            raise RuntimeError("Unexpected experiment project name")
        if self.runner:
            docker("network", "disconnect", self.network, self.runner, check=False)
            self.runner = None
        self.compose("down", "--volumes", "--remove-orphans", "--timeout", "3")

    def container_id(self, service):
        ids = self.compose("ps", "--all", "--quiet", service).splitlines()
        if len(ids) != 1:
            raise RuntimeError(f"Expected one {service} container in {self.project}, got {len(ids)}")
        labels = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", ids[0]))
        if (
            PROJECT_PATTERN.fullmatch(self.project) is None
            or labels.get("com.docker.compose.project") != self.project
            or labels.get("com.docker.compose.service") != service
        ):
            raise RuntimeError(f"Unable to verify Compose ownership for {service}")
        return ids[0]

    def kill(self, service):
        docker("kill", "--signal", "SIGKILL", self.container_id(service))

    def exec(self, service, *args):
        return docker("exec", self.container_id(service), *args)

    def redis_persistence_status(self):
        # INFO values expose persistence activity and last snapshot/rewrite metadata.
        lines = self.exec("redis", "redis-cli", "INFO", "persistence").splitlines()
        return dict(line.split(":", 1) for line in lines if ":" in line)

    def settings(self):
        settings = {
            "docker": docker("version", "--format", "{{.Server.Version}}"),
            "host": json.loads(docker("info", "--format", '{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"architecture":"{{.Architecture}}"}')),
            "postgres": self.exec("postgres", "postgres", "--version"),
            "api_packages": json.loads(self.exec(
                "api", "python", "-c",
                'import json; from importlib.metadata import version; '
                'print(json.dumps({n: version(n) for n in ("fastapi", "uvicorn", "psycopg", "redis")}))',
            )),
            "postgres_settings": self.exec(
                "postgres", "sh", "-ec",
                'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SHOW fsync; SHOW synchronous_commit; SHOW max_connections"',
            ).splitlines(),
        }
        names = ["api", "postgres", "closure"]
        if self.engine == "redis":
            names.extend(["redis", "archive", "recovery"])
            settings["redis"] = self.exec("redis", "redis-server", "--version")
            settings["redis_settings"] = json.loads(self.exec(
                "redis", "redis-cli", "--json", "CONFIG", "GET", "save", "appendonly", "appendfsync",
            ))
            settings["redis_persistence_initial"] = self.redis_persistence_status()
        settings["containers"] = {}
        for service in names:
            inspect = json.loads(docker("inspect", self.container_id(service)))[0]
            settings["containers"][service] = {
                "image": inspect["Config"]["Image"],
                "image_id": inspect["Image"],
                "nano_cpus": inspect["HostConfig"]["NanoCpus"],
                "memory_bytes": inspect["HostConfig"]["Memory"],
            }
        return settings


def wait_until(check, timeout=20, interval=0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except httpx.HTTPError:
            pass
        time.sleep(interval)
    raise TimeoutError("Experiment readiness or recovery condition timed out")


class AuctionClient:
    def __init__(self, base_url):
        self.http = httpx.Client(base_url=base_url, timeout=15, trust_env=False)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.http.close()

    def login(self, username):
        return self.http.post("/api/auth/demo-login", json={"username": username}).raise_for_status().json()["token"]

    @staticmethod
    def headers(token):
        return {"Authorization": f"Bearer {token}"}

    def create(self, token, name, starting_price_cents=1000, minimum_increment_cents=25):
        return self.http.post(
            "/api/auctions", headers=self.headers(token),
            json={
                "name": name,
                "description": "Synthetic, independent auction for the AuctionLab experiment.",
                "category": "Experiment",
                "starting_price_cents": starting_price_cents,
                "minimum_increment_cents": minimum_increment_cents,
                "duration_seconds": 3600,
            },
        ).raise_for_status().json()

    def websocket(self, auction_id, after=None, timeout=3):
        endpoint = urlsplit(str(self.http.base_url))
        suffix = f"?after={after}" if after is not None else ""
        url = f"ws://{endpoint.netloc}/ws/auctions/{auction_id}{suffix}"
        # The isolated Compose bridge address is reachable directly from the runner.
        connection = socket.create_connection((endpoint.hostname, endpoint.port), timeout=timeout)
        try:
            return websocket.create_connection(url, timeout=timeout, socket=connection)
        except BaseException:
            connection.close()
            raise

    def bid(self, auction_id, cents, request_id, token):
        return self.http.post(
            f"/api/auctions/{auction_id}/bid", headers=self.headers(token),
            json={"amount_cents": cents, "request_id": str(request_id)},
        )

    def snapshot(self, auction_id):
        return self.http.get(f"/api/auctions/{auction_id}").raise_for_status().json()
