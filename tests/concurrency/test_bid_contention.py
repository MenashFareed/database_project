import asyncio
from collections import Counter
from uuid import uuid4

import pytest

from app.engines.postgres_engine import PostgresEngine


async def start_together(jobs):
    ready = asyncio.Event()

    async def submit(job):
        await ready.wait()
        return await job()

    tasks = [asyncio.create_task(submit(job)) for job in jobs]
    ready.set()
    return await asyncio.wait_for(asyncio.gather(*tasks), timeout=30)


@pytest.mark.parametrize("count", [10, 50, 100, 250])
async def test_identical_concurrent_offers_have_one_new_acceptance(engine, users, make_payload, count):
    auction = await engine.create(make_payload())
    auction_id = auction["id"]
    results = await start_together(
        [
            lambda bidder=users[index % len(users)]: engine.bid(
                auction_id, bidder, 1100, str(uuid4())
            )
            for index in range(count)
        ]
    )
    assert Counter(outcome["outcome"] for outcome in results) == {
        "accepted": 1,
        "bid_too_low": count - 1,
    }
    assert not any(result["replayed"] for result in results)
    assert (await engine.get(auction_id))["bid_count"] == 1
    [event] = await engine.events(auction_id)
    assert event["sequence"] == 1
    assert event["occurred_at_ms"] < auction["deadline_ms"]


async def test_concurrent_identical_retries_share_one_event(engine, users, make_payload):
    auction_id = (await engine.create(make_payload()))["id"]
    request_id = str(uuid4())
    results = await start_together(
        [lambda: engine.bid(auction_id, users[0], 1100, request_id) for _ in range(50)]
    )
    assert {result["outcome"] for result in results} == {"accepted"}
    assert sum(not result["replayed"] for result in results) == 1
    assert {result["sequence"] for result in results} == {1}
    assert len(await engine.events(auction_id)) == 1


async def test_varying_prices_are_monotonic_in_real_serialization_order(engine, users, make_payload):
    auction = await engine.create(make_payload(duration_ms=2500))
    auction_id = auction["id"]
    offers = [
        (users[index % len(users)], amount, str(uuid4()))
        for index, amount in enumerate(range(3800, 1000, -100))
    ]
    responses = await start_together(
        [
            lambda offer=offer: engine.bid(auction_id, *offer)
            for offer in offers
        ]
    )
    accepted = {
        offer[2] for offer, response in zip(offers, responses, strict=True)
        if response["outcome"] == "accepted" and not response["replayed"]
    }
    history = await engine.events(auction_id)
    ids = [str(event["request_id"]) for event in history]
    assert accepted == set(ids)
    assert len(ids) == len(accepted)
    assert [event["sequence"] for event in history] == list(range(1, len(history) + 1))

    previous_price = auction["starting_price_cents"]
    for event in history:
        assert event["occurred_at_ms"] < auction["deadline_ms"]
        assert event["amount_cents"] >= previous_price + auction["minimum_increment_cents"]
        previous_price = event["amount_cents"]
    assert previous_price == 3800

    await asyncio.sleep(2.5)
    await start_together([lambda: engine.close(auction_id) for _ in range(10)])
    closed = await engine.get(auction_id)
    assert closed["status"] == "closed"
    assert str(closed["leader_id"]) == str(history[-1]["bidder_id"])
    assert closed["current_price_cents"] == previous_price
    assert closed["bid_count"] == len(history)
    [event] = await engine.events(auction_id, after=len(history))
    assert event["type"] == "auction_closed"
    assert event["sequence"] == len(history) + 1


async def test_concurrent_independent_auctions_keep_separate_state(engine, users, make_payload):
    auctions = await asyncio.gather(*(engine.create(make_payload()) for _ in range(12)))
    jobs = [
        lambda auction=auction, index=index: engine.bid(
            auction["id"], users[index % len(users)], 1100 + 100 * index, str(uuid4())
        )
        for index, auction in enumerate(auctions)
    ]
    assert all(result["outcome"] == "accepted" for result in await start_together(jobs))
    snapshots = await asyncio.gather(*(engine.get(auction["id"]) for auction in auctions))
    assert [snapshot["current_price_cents"] for snapshot in snapshots] == list(range(1100, 2300, 100))
    assert all(snapshot["bid_count"] == snapshot["sequence"] == 1 for snapshot in snapshots)


async def test_late_bids_cannot_win_race_with_closure(engine, users, make_payload):
    auction_id = (await engine.create(make_payload(duration_ms=-10)))["id"]
    jobs = [lambda: engine.bid(auction_id, users[0], 1100, str(uuid4())) for _ in range(20)]
    jobs.insert(10, lambda: engine.close(auction_id))
    results = await start_together(jobs)
    assert all(result["outcome"] == "auction_closed" for index, result in enumerate(results) if index != 10)
    [event] = await engine.events(auction_id)
    assert event["type"] == "auction_closed"


async def test_postgres_bid_blocked_by_row_lock_uses_fresh_database_time(pool, users, make_payload):
    engine = PostgresEngine(pool)
    auction = await engine.create(make_payload(duration_ms=2500))
    auction_id = auction["id"]
    task = None
    try:
        async with pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT id FROM auctions WHERE id = %s FOR UPDATE", (auction_id,))
            task = asyncio.create_task(engine.bid(auction_id, users[0], 1100, str(uuid4())))
            async with pool.connection() as watcher:
                async with asyncio.timeout(2):
                    while True:
                        await watcher.execute("SELECT pg_stat_clear_snapshot()")
                        waiting = await watcher.execute(
                            """SELECT EXISTS (
                              SELECT 1 FROM pg_stat_activity
                              WHERE wait_event_type = 'Lock' AND query ILIKE '%FOR UPDATE%'
                            ) AS blocked"""
                        )
                        if (await waiting.fetchone())["blocked"]:
                            break
                        await asyncio.sleep(0.02)
            await asyncio.sleep(2.6)
            assert not task.done(), "The bid must be waiting on the auction row lock"
        outcome = await asyncio.wait_for(task, timeout=2)
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert outcome["outcome"] == "auction_closed"
    assert (await engine.get(auction_id))["bid_count"] == 0


async def test_exact_deadline_equality_is_rejected(engine, users, make_payload, monkeypatch):
    auction = await engine.create(make_payload())
    deadline = auction["deadline_ms"]
    # Pin only the clock expression. Keep the real SQL transaction and the
    # real Redis script and invariants while avoiding a flaky same-ms sleep.
    if auction["engine"] == "postgres":
        monkeypatch.setattr("app.engines.postgres_engine.DB_TIME_MS", f"{deadline}::bigint")
    else:
        from app.engines.redis_engine import COMMON_LUA, LUA_PATH

        bid_script = (LUA_PATH / "place_bid.lua").read_text(encoding="utf-8")
        deterministic_script = f"{COMMON_LUA}\nnow_ms = function() return {deadline} end\n{bid_script}"
        monkeypatch.setattr(engine, "_bid", engine.redis.register_script(deterministic_script))

    result = await engine.bid(auction["id"], users[0], 1100, str(uuid4()))
    assert result["outcome"] == "auction_closed"
    assert await engine.events(auction["id"]) == []
