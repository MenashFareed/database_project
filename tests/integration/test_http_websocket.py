import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from websockets.asyncio.client import connect


@pytest.fixture
async def client(base_url):
    async with httpx.AsyncClient(base_url=base_url, timeout=10, trust_env=False) as http:
        yield http


async def authenticate(client, username):
    response = await client.post("/api/auth/demo-login", json={"username": username})
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['token']}"}


async def create_auction(client, *, duration_seconds=120):
    headers = await authenticate(client, "demo_admin")
    response = await client.post(
        "/api/auctions",
        headers=headers,
        json=auction_payload(duration_seconds),
    )
    assert response.status_code == 201, response.text
    return response.json()


def auction_payload(duration_seconds=120):
    return {
        "name": f"HTTP fixture {uuid4()}",
        "description": "HTTP and WebSocket test auction.",
        "category": "Research",
        "starting_price_cents": 1000,
        "minimum_increment_cents": 100,
        "duration_seconds": duration_seconds,
    }


async def bid(client, auction_id, headers, amount, request_id=None):
    return await client.post(
        f"/api/auctions/{auction_id}/bid",
        headers=headers,
        json={"amount_cents": amount, "request_id": request_id or str(uuid4())},
    )


async def next_data_message(connection):
    async with asyncio.timeout(10):
        while True:
            message = json.loads(await connection.recv())
            if message.get("type") != "heartbeat":
                return message


async def test_health_and_authenticated_http_contract(client):
    for path in ("/health", "/ready", "/api/config", "/docs"):
        assert (await client.get(path)).status_code == 200
    users = (await client.get("/api/users")).json()
    assert len(users) >= 500
    assert {"demo_admin", "bidder_001", "bidder_002"}.issubset(user["username"] for user in users)

    bidder = await authenticate(client, "bidder_001")
    auction = await create_auction(client)
    auction_id = auction["id"]
    assert (await client.post("/api/auctions", headers=bidder, json=auction_payload())).status_code == 403
    assert (await bid(client, auction_id, {}, 1100)).status_code == 401
    assert (await bid(client, auction_id, {"Authorization": "Bearer invalid"}, 1100)).status_code == 401
    assert (await bid(client, str(uuid4()), bidder, 1100)).status_code == 404
    assert (await bid(client, "not-a-uuid", bidder, 1100)).status_code == 422
    for invalid in (0, -1, 1100.5, "1100", True):
        assert (await bid(client, auction_id, bidder, invalid)).status_code == 422
    assert (await bid(client, auction_id, bidder, 1100, "not-a-uuid")).status_code == 422

    low = await bid(client, auction_id, bidder, 1099)
    assert low.status_code == 409
    assert low.json()["outcome"] == "bid_too_low"

    request_id = str(uuid4())
    first = await bid(client, auction_id, bidder, 1100, request_id)
    repeat = await bid(client, auction_id, bidder, 1100, request_id)
    assert first.status_code == repeat.status_code == 200
    assert first.json()["outcome"] == repeat.json()["outcome"] == "accepted"
    assert first.json()["replayed"] is False
    assert repeat.json()["replayed"] is True
    assert first.json()["database_ack_ms"] >= 0
    assert first.json()["sequence"] == repeat.json()["sequence"] == 1

    second_bidder = await authenticate(client, "bidder_002")
    collision = await bid(client, auction_id, second_bidder, 1100, request_id)
    assert collision.status_code == 409
    assert collision.json()["outcome"] == "request_conflict"
    [bid_event] = (await client.get(f"/api/auctions/{auction_id}/bids")).json()
    assert bid_event["request_id"] == request_id


async def test_live_fanout_and_reconnect(client, base_url):
    config = (await client.get("/api/config")).json()
    auction_id = (await create_auction(client))["id"]
    bidder = await authenticate(client, "bidder_001")
    socket_url = base_url.replace("http", "ws", 1) + f"/ws/auctions/{auction_id}"
    async with connect(socket_url, proxy=None) as viewer, connect(socket_url, proxy=None) as observer:
        for socket in (viewer, observer):
            message = await next_data_message(socket)
            assert message["type"] == "snapshot"
            assert message["auction"]["sequence"] == 0
        assert (await bid(client, auction_id, bidder, 1100)).status_code == 200
        for socket in (viewer, observer):
            event = await next_data_message(socket)
            assert event["type"] == "event"
            assert event["event"]["sequence"] == 1

    for amount in (1200, 1300):
        assert (await bid(client, auction_id, bidder, amount)).status_code == 200

    async with connect(f"{socket_url}?after=1", proxy=None) as resumed:
        if config["engine"] != "redis" or config["event_mode"] == "streams":
            for sequence in (2, 3):
                event = await next_data_message(resumed)
                assert event["type"] == "event"
                assert event["event"]["sequence"] == sequence
        snapshot = await next_data_message(resumed)
        assert snapshot["type"] == "snapshot"
        assert snapshot["auction"]["sequence"] == 3
        assert snapshot["auction"]["current_price_cents"] == 1300

        assert (await bid(client, auction_id, bidder, 1400)).status_code == 200
        next_event = await next_data_message(resumed)
        assert next_event["type"] == "event"
        assert next_event["event"]["sequence"] == 4


async def test_live_closure_and_http_rejection(client, base_url):
    auction_id = (await create_auction(client, duration_seconds=3))["id"]
    bidder = await authenticate(client, "bidder_001")
    socket_url = base_url.replace("http", "ws", 1) + f"/ws/auctions/{auction_id}"
    async with connect(socket_url, proxy=None) as connection:
        assert (await next_data_message(connection))["type"] == "snapshot"
        assert (await bid(client, auction_id, bidder, 1100)).status_code == 200
        assert (await next_data_message(connection))["event"]["type"] == "bid_accepted"
        closure = await next_data_message(connection)
        assert closure["event"]["type"] == "auction_closed"
        assert closure["event"]["sequence"] == 2
    response = await bid(client, auction_id, bidder, 1200)
    assert response.status_code == 409
    assert response.json()["outcome"] == "auction_closed"


@pytest.mark.usefixtures("users", "redis")
@pytest.mark.parametrize("engine_name", ["postgres", "redis"])
async def test_application_lifespan_restart_preserves_receipt(engine_name, monkeypatch):
    # A second lifespan creates fresh API pools, engines and counters while
    # leaving the authoritative database state intact.
    from app.main import app

    monkeypatch.setenv("BIDDING_ENGINE", engine_name)
    request_id = str(uuid4())
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://auctionlab.test"
    ) as http:
        auction_id = (await create_auction(http))["id"]
        bidder = await authenticate(http, "bidder_001")
        accepted = await bid(http, auction_id, bidder, 1100, request_id)
        assert accepted.status_code == 200
        assert accepted.json()["replayed"] is False

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://auctionlab.test"
    ) as http:
        repeat = await bid(http, auction_id, bidder, 1100, request_id)
        assert repeat.status_code == 200
        assert repeat.json()["replayed"] is True
        [event] = (await http.get(f"/api/auctions/{auction_id}/events")).json()
        assert event["request_id"] == request_id
