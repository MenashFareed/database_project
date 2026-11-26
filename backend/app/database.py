"""Create bounded client pools for each long-running process."""

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import BlockingConnectionPool, Redis

from app.config import Settings


async def open_pool(settings: Settings) -> AsyncConnectionPool:
    pool = AsyncConnectionPool(
        conninfo=settings.database_url,
        min_size=1,
        max_size=settings.pool_size,
        timeout=5,
        kwargs={"row_factory": dict_row, "options": "-c statement_timeout=8000 -c lock_timeout=5000"},
        open=False,
    )
    try:
        await pool.open(wait=True, timeout=15)
    except BaseException:
        await pool.close()
        raise
    return pool


async def open_redis(settings: Settings) -> Redis:
    pool = BlockingConnectionPool.from_url(
        settings.redis_url,
        decode_responses=True,
        max_connections=settings.pool_size,
        timeout=5,
        socket_connect_timeout=3,
        socket_timeout=5,
        health_check_interval=15,
    )
    redis = Redis.from_pool(pool)
    try:
        await redis.ping()
    except BaseException:
        await redis.aclose()
        raise
    return redis
