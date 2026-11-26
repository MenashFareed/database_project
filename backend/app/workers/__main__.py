"""Worker entry point for Docker Compose."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import time
from contextlib import AsyncExitStack

from app.config import Settings
from app.database import open_pool, open_redis
from app.engines.postgres_engine import PostgresEngine
from app.engines.redis_engine import RedisEngine
from app.workers import publish_heartbeat
from app.workers.archive_worker import ArchiveWorker, WorkerInterrupted
from app.workers.closure_worker import close_due_auctions
from app.workers.recovery_worker import check_recovery

log = logging.getLogger("auctionlab.workers")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in ("worker", "auction_id", "warning"):
            if name in record.__dict__:
                message[name] = record.__dict__[name]
        if record.exc_info:
            message["exception"] = self.formatException(record.exc_info)
        return json.dumps(message)


async def run_worker(worker: str) -> None:
    settings = Settings()
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopped.set)

    if worker != "closure" and settings.bidding_engine != "redis":
        log.info("worker inactive for PostgreSQL engine", extra={"worker": worker})
        await stopped.wait()
        return

    async with AsyncExitStack() as stack:
        pool = await open_pool(settings)
        stack.push_async_callback(pool.close)
        if settings.bidding_engine == "redis":
            client = await open_redis(settings)
            stack.push_async_callback(client.aclose)
            engine = RedisEngine(pool, client, settings.event_mode)
        else:
            engine = PostgresEngine(pool)

        if worker == "archive":
            failpoint = os.getenv("ARCHIVE_FAILPOINT") or None
            if failpoint and (settings.app_mode == "development" or failpoint not in {"before_commit", "after_commit"}):
                raise ValueError("Archive failpoints require testing or benchmark mode and a recognized stage")
            archive = ArchiveWorker(
                engine,
                batch_size=int(os.getenv("ARCHIVE_BATCH_SIZE", "100")),
                claim_ms=int(os.getenv("ARCHIVE_CLAIM_IDLE_MS", "5000")),
                failpoint=failpoint,
            )

            async def tick():
                processed = await archive.step()
                return {"status": "healthy", "processed_last_tick": processed, "lag_ms": archive.lag_ms}

            interval = 0.2
        elif worker == "closure":
            async def tick():
                return await close_due_auctions(engine)

            interval = 0.25
        else:
            async def tick():
                return await check_recovery(engine)

            interval = 3.0

        last_heartbeat = 0.0
        retry_delay = interval
        while not stopped.is_set():
            try:
                detail = await tick()
                now = time.monotonic()
                if now - last_heartbeat >= 2:
                    await publish_heartbeat(pool, worker, detail)
                    last_heartbeat = now
                retry_delay = interval
            except WorkerInterrupted:
                log.info("controlled worker interruption", extra={"worker": worker})
                raise
            except Exception:
                log.exception("worker tick failed", extra={"worker": worker})
                try:
                    await publish_heartbeat(pool, worker, {"status": "degraded"})
                except Exception:
                    log.warning("could not persist worker heartbeat", extra={"worker": worker})
                retry_delay = min(10, max(0.5, retry_delay * 2))
            try:
                await asyncio.wait_for(stopped.wait(), timeout=retry_delay)
            except TimeoutError:
                pass


def main() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", choices=("archive", "closure", "recovery"))
    try:
        asyncio.run(run_worker(parser.parse_args().worker))
    except WorkerInterrupted:
        raise SystemExit(75) from None


if __name__ == "__main__":
    main()
