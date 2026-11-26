import asyncio
from uuid import uuid4

import pytest


async def test_valid_offer_and_event(engine, users, make_payload):
    auction = await engine.create(make_payload())
    request_id = str(uuid4())
    acknowledgement = await engine.bid(auction["id"], users[0], 1100, request_id)
    assert acknowledgement["outcome"] == "accepted"
    assert acknowledgement["replayed"] is False

    state = await engine.get(auction["id"])
    assert state["current_price_cents"] == 1100
    assert str(state["leader_id"]) == users[0]
    assert state["bid_count"] == state["sequence"] == 1

    [event] = await engine.events(auction["id"], after=0)
    assert event["type"] == "bid_accepted"
    assert event["sequence"] == 1
    assert event["amount_cents"] == 1100
    assert str(event["request_id"]) == request_id
    assert str(event["bidder_id"]) == users[0]
    assert event["occurred_at_ms"] < auction["deadline_ms"]
    assert await engine.events(auction["id"], after=1) == []


async def test_low_offer_records_original_outcome(engine, users, make_payload):
    auction_id = (await engine.create(make_payload()))["id"]
    request_id = str(uuid4())
    rejection = await engine.bid(auction_id, users[0], 1099, request_id)
    assert rejection["outcome"] == "bid_too_low"
    assert rejection["minimum_bid_cents"] == 1100
    assert (await engine.bid(auction_id, users[1], 1400, str(uuid4())))["outcome"] == "accepted"
    replay = await engine.bid(auction_id, users[0], 1099, request_id)
    assert replay["outcome"] == "bid_too_low"
    assert replay["minimum_bid_cents"] == 1100
    assert replay["replayed"] is True
    assert len(await engine.events(auction_id)) == 1


async def test_nonexistent_auction(engine, users):
    auction_id = str(uuid4())
    assert await engine.get(auction_id) is None
    assert (await engine.bid(auction_id, users[0], 1100, str(uuid4())))["outcome"] == "not_found"


async def test_same_request_conflicts_on_changed_payload_or_user(engine, users, make_payload):
    auction_id = (await engine.create(make_payload()))["id"]
    request_id = str(uuid4())
    assert (await engine.bid(auction_id, users[0], 1100, request_id))["outcome"] == "accepted"
    for bidder_id, amount in [(users[0], 1200), (users[1], 1100)]:
        result = await engine.bid(auction_id, bidder_id, amount, request_id)
        assert result["outcome"] == "request_conflict"
    [event] = await engine.events(auction_id)
    assert event["amount_cents"] == 1100
    assert str(event["bidder_id"]) == users[0]


async def test_same_request_identifier_can_be_used_for_different_auctions(engine, users, make_payload):
    auctions = [await engine.create(make_payload()) for _ in range(2)]
    request_id = str(uuid4())
    outcomes = await asyncio.gather(
        *(engine.bid(auction["id"], users[0], 1100, request_id) for auction in auctions)
    )
    assert all(result["outcome"] == "accepted" and not result["replayed"] for result in outcomes)


async def test_expired_auction_has_no_winner_and_closes_once(engine, users, make_payload):
    auction_id = (await engine.create(make_payload(duration_ms=-1000)))["id"]
    result = await engine.bid(auction_id, users[0], 1100, str(uuid4()))
    assert result["outcome"] == "auction_closed"
    await asyncio.gather(*(engine.close(auction_id) for _ in range(5)))
    closed = await engine.get(auction_id)
    assert closed["status"] == "closed"
    assert closed["leader_id"] is None
    assert closed["bid_count"] == 0
    [event] = await engine.events(auction_id)
    assert event["type"] == "auction_closed"
    assert event["sequence"] == 1
    assert event["bidder_id"] is None


async def test_retry_of_accepted_bid_after_close(engine, users, make_payload):
    auction = await engine.create(make_payload(duration_ms=900))
    request_id = str(uuid4())
    accepted = await engine.bid(auction["id"], users[0], 1100, request_id)
    assert accepted["outcome"] == "accepted"
    await asyncio.sleep(1.0)
    await engine.close(auction["id"])
    retry = await engine.bid(auction["id"], users[0], 1100, request_id)
    assert retry["outcome"] == "accepted"
    assert retry["replayed"] is True
    assert retry["sequence"] == accepted["sequence"]
    rejected = await engine.bid(auction["id"], users[1], 1200, str(uuid4()))
    assert rejected["outcome"] == "auction_closed"
    assert [event["type"] for event in await engine.events(auction["id"])] == [
        "bid_accepted",
        "auction_closed",
    ]


@pytest.mark.parametrize("amount", [-1, 0, 2**53])
async def test_invalid_direct_amount_never_mutates_state(engine, users, make_payload, amount):
    auction = await engine.create(make_payload())
    try:
        result = await engine.bid(auction["id"], users[0], amount, str(uuid4()))
    except ValueError:
        pass
    else:
        assert result["outcome"] != "accepted"
    assert (await engine.get(auction["id"]))["bid_count"] == 0
    assert await engine.events(auction["id"]) == []
