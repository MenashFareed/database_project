import asyncio
from uuid import uuid4

import pytest

from app.engines.redis_engine import RedisEngine
from app.workers.archive_worker import ArchiveWorker, WorkerInterrupted


async def archived_bid_rows(pool, auction_id):
    async with pool.connection() as conn:
        result = await conn.execute(
            "SELECT * FROM accepted_bids WHERE auction_id = %s ORDER BY sequence", (auction_id,)
        )
        return await result.fetchall()


async def archive_until_persisted(worker, pool, auction_id):
    async with asyncio.timeout(8):
        while not await archived_bid_rows(pool, auction_id):
            await worker.step(auction_id=auction_id)
            await asyncio.sleep(0.02)


@pytest.mark.parametrize(("failure", "committed"), [("before_commit", False), ("after_commit", True)])
async def test_archive_interruption_reclaims_pending_and_never_duplicates(
    pool, redis, users, make_payload, failure, committed
):
    engine = RedisEngine(pool, redis)
    auction = await engine.create(make_payload())
    auction_id = auction["id"]
    request_id = str(uuid4())
    result = await engine.bid(auction_id, users[0], 1100, request_id)
    assert result["outcome"] == "accepted"

    worker = ArchiveWorker(engine, claim_ms=1, failpoint=failure)
    with pytest.raises(WorkerInterrupted):
        await worker.step(auction_id=auction_id)
    assert bool(await archived_bid_rows(pool, auction_id)) is committed

    restarted = ArchiveWorker(engine, claim_ms=1)
    await asyncio.sleep(0.01)
    await restarted.step(auction_id=auction_id)
    await archive_until_persisted(restarted, pool, auction_id)
    await restarted.step(auction_id=auction_id)
    [row] = await archived_bid_rows(pool, auction_id)
    [event] = await engine.events(auction_id)
    assert str(row["request_id"]) == str(event["request_id"]) == request_id
    assert str(row["bidder_id"]) == str(event["bidder_id"]) == users[0]
    assert row["sequence"] == event["sequence"] == 1
    assert row["amount_cents"] == event["amount_cents"] == 1100
    assert row["occurred_at_ms"] == event["occurred_at_ms"]

    groups = await redis.xinfo_groups(f"auction:{auction_id}:events")
    assert len(groups) == 1
    assert groups[0]["pending"] == 0

    retry = await engine.bid(auction_id, users[0], 1100, request_id)
    assert retry["outcome"] == "accepted"
    assert retry["replayed"] is True
    assert len(await engine.events(auction_id)) == 1


async def test_missing_redis_authority_fails_closed(pool, redis, users, make_payload):
    engine = RedisEngine(pool, redis)
    auction = await engine.create(make_payload())
    auction_id = auction["id"]
    first_request_id = str(uuid4())
    result = await engine.bid(auction_id, users[0], 1100, first_request_id)
    assert result["outcome"] == "accepted"
    assert await redis.delete(f"auction:{auction_id}") == 1

    restarted_engine = RedisEngine(pool, redis)
    recovery = await restarted_engine.bid(auction_id, users[1], 1200, str(uuid4()))
    assert recovery["outcome"] == "recovery_required"
    state = await restarted_engine.get(auction_id)
    assert state["status"] == "recovery_required"
    assert not await redis.exists(f"auction:{auction_id}")
    assert await redis.xlen(f"auction:{auction_id}:events") == 1


async def test_redis_bid_validates_corrupt_key_before_any_write(pool, redis, users, make_payload):
    engine = RedisEngine(pool, redis)
    auction_id = (await engine.create(make_payload()))["id"]
    state_key = f"auction:{auction_id}"
    receipts_key = f"{state_key}:requests"
    await redis.set(receipts_key, "wrong-type synthetic corruption")
    state_before = await redis.hgetall(state_key)

    outcome = await engine.bid(auction_id, users[0], 1100, str(uuid4()))

    assert outcome["outcome"] == "recovery_required"
    assert await redis.hgetall(state_key) == state_before
    assert await redis.get(receipts_key) == "wrong-type synthetic corruption"
    assert not await redis.exists(f"{state_key}:events")


async def test_archive_detects_durable_payload_conflict_and_leaves_pending(
    pool, redis, users, make_payload
):
    engine = RedisEngine(pool, redis)
    auction_id = (await engine.create(make_payload()))["id"]
    accepted = await engine.bid(auction_id, users[0], 1100, str(uuid4()))
    assert accepted["outcome"] == "accepted"

    worker = ArchiveWorker(engine, claim_ms=1, failpoint="after_commit")
    with pytest.raises(WorkerInterrupted):
        await worker.step(auction_id=auction_id)

    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE accepted_bids SET amount_cents = 1200 WHERE auction_id = %s", (auction_id,)
        )

    await asyncio.sleep(0.01)
    restarted = ArchiveWorker(engine, claim_ms=1)
    assert await restarted.step(auction_id=auction_id) == 0
    [group] = await redis.xinfo_groups(f"auction:{auction_id}:events")
    assert group["pending"] == 1
    [row] = await archived_bid_rows(pool, auction_id)
    assert row["amount_cents"] == 1200
    async with pool.connection() as conn:
        result = await conn.execute(
            "SELECT warning, reconciled_at FROM archive_reconciliation WHERE auction_id = %s",
            (auction_id,),
        )
        reconciliation = await result.fetchone()
    assert "different archived payload" in reconciliation["warning"]
    assert reconciliation["reconciled_at"] is None
