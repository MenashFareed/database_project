"""Detect unsafe Redis state without replaying an unprovable history."""

from typing import Any

from app.engines.redis_engine import RedisEngine


async def check_recovery(engine: RedisEngine) -> dict[str, Any]:
    run_id = (await engine.redis.info("server"))["run_id"]
    quarantine = []
    for projection in await engine._projections():
        auction_id = projection["id"]
        # Repair the narrow interruption window after PostgreSQL commits its
        # registration and before same-process Redis activation.
        if projection["redis_run_id"] == run_id and await engine.activate(auction_id, run_id):
            continue
        if not projection["archive_reconciled"]:
            quarantine.append(auction_id)
    return {
        "status": "recovery_required" if quarantine else "healthy",
        "redis_run_id": run_id,
        "quarantined": len(quarantine),
        "quarantined_examples": quarantine[:10],
    }
