import os
import time
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import BlockingConnectionPool, Redis


@pytest_asyncio.fixture
async def pool():
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        pytest.fail("Set DATABASE_URL to an initialized, disposable PostgreSQL test database")
    async with AsyncConnectionPool(
        dsn, open=False, min_size=1, max_size=24, timeout=10, kwargs={"row_factory": dict_row}
    ) as service:
        await service.wait(timeout=10)
        yield service


@pytest_asyncio.fixture
async def redis():
    url = os.environ.get("REDIS_URL")
    if not url:
        pytest.fail("Set REDIS_URL to a disposable Redis test database")
    connection_pool = BlockingConnectionPool.from_url(
        url, decode_responses=True, max_connections=16, timeout=5
    )
    async with Redis.from_pool(connection_pool) as service:
        assert await service.ping()
        yield service


@pytest_asyncio.fixture
async def users(pool):
    async with pool.connection() as conn:
        result = await conn.execute("SELECT id FROM users ORDER BY username LIMIT 2")
        rows = await result.fetchall()
    assert len(rows) == 2, "Seed the deterministic users before running live database tests"
    return tuple(str(row["id"]) for row in rows)


@pytest_asyncio.fixture(params=["redis", "postgres"])
async def engine(request, pool, redis):
    if request.param == "postgres":
        from app.engines.postgres_engine import PostgresEngine

        yield PostgresEngine(pool)
    else:
        from app.engines.redis_engine import RedisEngine

        yield RedisEngine(pool, redis, event_mode="streams")


@pytest.fixture
def make_payload(users):
    def create(*, duration_ms=120_000, **values):
        auction_id = str(uuid4())
        return {
            "id": auction_id,
            "creator_id": users[0],
            "name": f"Correctness fixture {auction_id}",
            "description": "Independent auction used by the live database correctness suite.",
            "category": "Research",
            "starting_price_cents": 1000,
            "minimum_increment_cents": 100,
            "deadline_ms": time.time_ns() // 1_000_000 + duration_ms,
            **values,
        }

    return create


@pytest.fixture
def base_url():
    url = os.environ.get("AUCTIONLAB_TEST_BASE_URL")
    if not url:
        pytest.skip("Set AUCTIONLAB_TEST_BASE_URL to run HTTP and WebSocket checks")
    return url.rstrip("/")
