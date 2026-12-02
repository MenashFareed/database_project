"""Common HTTP and WebSocket entry points for both bidding engines."""

import asyncio
import json
import logging
import os
import time
from collections import Counter
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg_pool import PoolTimeout
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.websockets import WebSocketDisconnect

from app.auth import issue_token, token_subject
from app.config import Settings
from app.database import open_pool, open_redis
from app.engines.postgres_engine import PostgresEngine
from app.engines.redis_engine import RedisEngine, auction_keys, stream_event
from app.schemas import MAX_CENTS, CreateAuction, DemoLogin, PlaceBid

logger = logging.getLogger(__name__)
bearer = HTTPBearer(auto_error=False)
DATABASE_ERRORS = (psycopg.Error, PoolTimeout, RedisError)
HTTP_OUTCOMES = {
    "accepted": 200,
    "not_found": 404,
    "bid_too_low": 409,
    "auction_closed": 409,
    "request_conflict": 409,
    "recovery_required": 503,
    "invalid_amount": 422,
}


@asynccontextmanager
async def lifespan(application: FastAPI):
    state = application.state
    state.settings = Settings()
    state.leaderboard = state.settings.app_mode == "benchmark" and os.getenv("BENCHMARK_LEADERBOARD") == "1"
    state.pool = await open_pool(state.settings)
    state.redis = None
    state.outcomes = Counter()
    state.websocket_connections = 0
    try:
        if state.settings.bidding_engine == "redis":
            state.redis = await open_redis(state.settings)
            state.engine = RedisEngine(state.pool, state.redis, state.settings.event_mode, leaderboard=state.leaderboard)
        else:
            state.engine = PostgresEngine(state.pool)
        yield
    finally:
        if state.redis is not None:
            await state.redis.aclose()
        await state.pool.close()


app = FastAPI(title="AuctionLab", version="1.0.0", lifespan=lifespan)


async def sql_rows(state, query, params=()):
    async with state.pool.connection() as connection:
        return await (await connection.execute(query, params)).fetchall()


async def user_by(state, column, value):
    if column == "username":
        query = "SELECT id, username, name, role FROM users WHERE username = %s"
    else:
        query = "SELECT id, username, name, role FROM users WHERE id = %s"
    rows = await sql_rows(state, query, (value,))
    return rows[0] if rows else None


def fail(status, outcome, message):
    return JSONResponse(status_code=status, content={"outcome": outcome, "message": message})


async def require_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    state = request.app.state
    user_id = token_subject(state.settings.demo_token_secret, credentials.credentials) if credentials else None
    user = await user_by(state, "id", user_id) if user_id else None
    if user is None:
        raise HTTPException(401, "Select a demo user and send its bearer token.",
                            headers={"WWW-Authenticate": "Bearer"})
    return user


def public_config(state):
    settings = state.settings
    return {
        "engine": settings.bidding_engine,
        "event_mode": settings.event_mode if settings.bidding_engine == "redis" else "sql",
        "persistence": settings.redis_persistence,
        "app_mode": settings.app_mode,
        "database_pool_limit": settings.pool_size,
    }


async def redis_health(state):
    if state.redis is not None:
        return bool(await state.redis.ping())
    # PostgreSQL bidding and readiness never depend on this optional monitoring probe.
    redis = await open_redis(state.settings)
    await redis.aclose()
    return True


async def healthy(check):
    try:
        return bool(await check)
    except DATABASE_ERRORS:
        return False


@app.exception_handler(HTTPException)
async def http_error(_request, exc):
    outcome = {401: "unauthorized", 403: "forbidden", 404: "not_found"}.get(exc.status_code, "invalid_request")
    return JSONResponse(status_code=exc.status_code, content={"outcome": outcome, "message": exc.detail},
                        headers=exc.headers)


async def database_error(_request, exc):
    logger.error("Database request failed", exc_info=exc)
    return fail(503, "service_unavailable", "A required database is temporarily unavailable.")


for error_class in DATABASE_ERRORS:
    app.add_exception_handler(error_class, database_error)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/ready")
async def ready(request: Request):
    state = request.app.state
    if not await healthy(sql_rows(state, "SELECT 1 FROM users LIMIT 1")):
        return fail(503, "service_unavailable", "PostgreSQL schema or seed data is unavailable.")
    if state.redis is not None and not await healthy(redis_health(state)):
        return fail(503, "service_unavailable", "Redis is unavailable.")
    return {"status": "ready"}


@app.get("/api/config")
async def config(request: Request):
    return public_config(request.app.state)


@app.get("/api/users")
async def users(request: Request):
    return await sql_rows(request.app.state, "SELECT id, username, name, role FROM users ORDER BY role, username")


@app.get("/api/items")
async def items(request: Request):
    return await sql_rows(request.app.state, "SELECT id, name, description, category FROM items WHERE is_catalog "
                                              "ORDER BY name, id")


@app.post("/api/auth/demo-login")
async def demo_login(payload: DemoLogin, request: Request):
    state = request.app.state
    user = await user_by(state, "username", payload.username)
    if user is None:
        raise HTTPException(401, "Unknown demo user.")
    return {"token": issue_token(state.settings.demo_token_secret, user["id"]), "user": user}


@app.get("/api/auctions")
async def auctions(request: Request, status: str | None = None, q: str = "", category: str | None = None):
    needle = q.casefold()
    return [row for row in await request.app.state.engine.list()
            if (status is None or row["status"] == status)
            and (category is None or row["category"].casefold() == category.casefold())
            and (not needle or needle in f"{row['name']} {row['description']} {row['category']}".casefold())]


@app.get("/api/benchmark/leaderboard")
async def leaderboard(request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 10):
    state = request.app.state
    if not state.leaderboard:
        raise HTTPException(404, "Leaderboard experiment is disabled.")
    started = time.perf_counter()
    rows = await state.engine.top_bids(limit)
    return {"bids": rows, "database_read_ms": (time.perf_counter() - started) * 1000}


@app.post("/api/auctions", status_code=201)
async def create_auction(payload: CreateAuction, request: Request, user: Annotated[dict, Depends(require_user)]):
    if user["role"] != "admin":
        raise HTTPException(403, "Auction creation requires the demo administrator.")
    if payload.starting_price_cents + payload.minimum_increment_cents > MAX_CENTS:
        raise HTTPException(422, "The initial minimum bid exceeds the supported currency limit.")
    values = payload.model_dump(mode="json", exclude={"duration_seconds"}, exclude_none=True)
    state = request.app.state
    if payload.item_id and not await sql_rows(
        state, "SELECT 1 FROM items WHERE id = %s AND is_catalog", (payload.item_id,)
    ):
        raise HTTPException(404, "Catalog item does not exist.")
    values.update(creator_id=str(user["id"]), deadline_ms=time.time_ns() // 1_000_000 + payload.duration_seconds * 1000)
    return await state.engine.create(values)


@app.get("/api/auctions/{auction_id}")
async def get_auction(auction_id: UUID, request: Request):
    snapshot = await request.app.state.engine.get(str(auction_id))
    if snapshot is None:
        raise HTTPException(404, "Auction does not exist in this engine.")
    return snapshot


@app.post("/api/auctions/{auction_id}/bid")
async def bid(auction_id: UUID, payload: PlaceBid, request: Request, user: Annotated[dict, Depends(require_user)]):
    state = request.app.state
    started = time.perf_counter()
    result = await state.engine.bid(str(auction_id), str(user["id"]), payload.amount_cents, str(payload.request_id))
    result = {**result, "database_ack_ms": round((time.perf_counter() - started) * 1000, 4)}
    outcome = result["outcome"]
    if not result.get("replayed"):
        state.outcomes[outcome] += 1
    return JSONResponse(status_code=HTTP_OUTCOMES.get(outcome, 500), content=result)


@app.get("/api/auctions/{auction_id}/events")
@app.get("/api/auctions/{auction_id}/bids")
async def events(auction_id: UUID, request: Request, after: Annotated[int, Query(ge=0)] = 0,
                 limit: Annotated[int, Query(ge=1, le=500)] = 250):
    engine = request.app.state.engine
    if await engine.get(str(auction_id)) is None:
        raise HTTPException(404, "Auction does not exist in this engine.")
    result = await engine.events(str(auction_id), after=after, limit=limit)
    if request.url.path.endswith("/bids"):
        return [event for event in result if event["type"] == "bid_accepted"]
    return result


def metrics_payload(state):
    return {
        "accepted_bids": state.outcomes["accepted"],
        "rejected_bids": sum(count for outcome, count in state.outcomes.items() if outcome != "accepted"),
        "websocket_connections": state.websocket_connections,
        "outcomes": dict(state.outcomes),
        "postgres_pool": state.pool.get_stats(),
    }


@app.get("/api/metrics")
async def metrics(request: Request):
    return metrics_payload(request.app.state)


@app.get("/api/system/status")
async def system_status(request: Request):
    state = request.app.state
    pg_ok, redis_ok = await asyncio.gather(
        healthy(sql_rows(state, "SELECT 1")), healthy(redis_health(state))
    )
    workers = {}
    if pg_ok:
        rows = await sql_rows(state, """
          SELECT worker, detail, updated_at,
                 (updated_at > clock_timestamp() - interval '15 seconds'
                  AND COALESCE(detail->>'status', 'healthy') <> 'degraded') AS healthy
          FROM worker_heartbeats
        """)
        workers = {row["worker"]: {**(row["detail"] or {}), "healthy": row["healthy"],
                                   "updated_at": row["updated_at"]} for row in rows}
    inactive = {"healthy": False, "status": "inactive"}
    if state.redis is None:
        archive = inactive
        recovery = inactive
    else:
        archive = workers.get("archive", {"healthy": False})
        recovery = workers.get("recovery", {"healthy": False})
    if redis_ok and state.redis is not None:
        try:
            archive = {**archive, **await state.engine.archive_status()}
            recovery = {**recovery, **await state.engine.recovery_status()}
        except DATABASE_ERRORS:
            logger.warning("Worker metrics unavailable", exc_info=True)
    redis_details = {"healthy": redis_ok}
    if redis_ok and state.redis is not None:
        try:
            memory = await state.redis.info("memory")
            redis_details["used_memory"] = memory.get("used_memory")
            redis_details["used_memory_peak"] = memory.get("used_memory_peak")
            redis_details["settings"] = await state.redis.config_get("save", "appendonly", "appendfsync")
        except RedisError:
            logger.warning("Redis memory metrics unavailable", exc_info=True)
    postgres_details = {"healthy": pg_ok}
    if pg_ok:
        rows = await sql_rows(state, """
            SELECT current_setting('synchronous_commit') AS synchronous_commit,
                   current_setting('fsync') AS fsync
        """)
        postgres_details["settings"] = rows[0]
    return {**public_config(state), **metrics_payload(state), "redis": redis_details,
            "postgres": postgres_details, "archive": archive, "recovery": recovery,
            "closure": workers.get("closure", {"healthy": False})}


def experiment_rows(state):
    for path in sorted(state.settings.results_dir.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            logger.warning("Could not load experiment output %s", path.name)
            continue
        for row in data if isinstance(data, list) else [data]:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                yield row


@app.get("/api/experiments")
async def experiments(request: Request):
    return list(experiment_rows(request.app.state))


@app.get("/api/experiments/{experiment_id}")
async def experiment(experiment_id: str, request: Request):
    for row in experiment_rows(request.app.state):
        if row["id"] == experiment_id:
            return row
    raise HTTPException(404, "Experiment has no processed results.")


async def send_snapshot(socket, engine, auction_id):
    snapshot = await engine.get(auction_id)
    if snapshot is None:
        await socket.close(4404)
        return None
    await socket.send_json({"type": "snapshot", "auction": jsonable_encoder(snapshot)})
    return snapshot["sequence"]


async def synchronize(socket, engine, auction_id, after):
    snapshot = await engine.get(auction_id)
    if snapshot is None:
        await socket.close(4404)
        return None
    end = snapshot["sequence"]
    if snapshot["status"] != "recovery_required" and after is not None and 0 < end - after <= 500:
        history = [event for event in await engine.events(auction_id, after=after, limit=500)
                   if event["sequence"] <= end]
        if [event["sequence"] for event in history] == list(range(after + 1, end + 1)):
            for event in history:
                await socket.send_json({"type": "event", "event": event})
    await socket.send_json({"type": "snapshot", "auction": jsonable_encoder(snapshot)})
    if snapshot["status"] == "recovery_required":
        await socket.close(1013)
        return None
    return end


async def stream_or_sql(socket, state, auction_id, after, redis):
    engine = state.engine
    cursor = await synchronize(socket, engine, auction_id, after)
    if cursor is None:
        return
    heartbeat = time.monotonic() + 10
    stream = auction_keys(auction_id)[1]
    while cursor is not None:
        if redis is None:
            await asyncio.sleep(0.15)
            events = await engine.events(auction_id, after=cursor, limit=100)
        else:
            available = await redis.xread({stream: f"{cursor}-0"}, count=100, block=1000)
            events = [stream_event(fields) for _, entries in available for _, fields in entries]
        for event in events:
            if event["sequence"] != cursor + 1:
                cursor = await send_snapshot(socket, engine, auction_id)
                break
            await socket.send_json({"type": "event", "event": event})
            cursor = event["sequence"]
        if time.monotonic() >= heartbeat:
            if redis is not None and cursor is not None:
                snapshot = await engine.get(auction_id)
                if snapshot is not None and snapshot["status"] == "recovery_required":
                    await socket.send_json({"type": "snapshot", "auction": jsonable_encoder(snapshot)})
                    await socket.close(1013)
                    return
            await socket.send_json({"type": "heartbeat"})
            heartbeat = time.monotonic() + 10


async def pubsub_events(socket, engine, auction_id, redis):
    channel = auction_keys(auction_id)[4]
    async with redis.pubsub() as subscription:
        await subscription.subscribe(channel)
        # Redis acknowledges SUBSCRIBE before the snapshot; later messages queue in its socket.
        async with asyncio.timeout(5):
            async for message in subscription.listen():
                if message["type"] == "subscribe":
                    break
        cursor = await send_snapshot(socket, engine, auction_id)
        while cursor is not None:
            message = await subscription.get_message(ignore_subscribe_messages=True, timeout=10)
            if not message:
                snapshot = await engine.get(auction_id)
                if snapshot is None:
                    await socket.close(4404)
                    return
                if snapshot["sequence"] != cursor or snapshot["status"] == "recovery_required":
                    await socket.send_json({"type": "snapshot", "auction": jsonable_encoder(snapshot)})
                    cursor = snapshot["sequence"]
                await socket.send_json({"type": "heartbeat"})
                continue
            event = json.loads(message["data"])
            sequence = event["sequence"]
            if sequence == cursor + 1:
                await socket.send_json({"type": "event", "event": event})
                cursor = sequence
            elif sequence > cursor:
                cursor = await send_snapshot(socket, engine, auction_id)


async def deliver(socket, state, auction_id, after):
    if state.redis is None:
        await stream_or_sql(socket, state, auction_id, after, None)
        return
    # Viewer connections must not consume the bidding pool during blocking reads.
    async with Redis.from_url(state.settings.redis_url, decode_responses=True,
                              max_connections=1, socket_connect_timeout=3, socket_timeout=12) as redis:
        if state.settings.event_mode == "pubsub":
            await pubsub_events(socket, state.engine, auction_id, redis)
        else:
            await stream_or_sql(socket, state, auction_id, after, redis)


async def wait_until_disconnect(socket):
    while (await socket.receive())["type"] != "websocket.disconnect":
        pass


@app.websocket("/ws/auctions/{auction_id}")
async def live_auction(socket: WebSocket, auction_id: UUID, after: Annotated[int | None, Query(ge=0)] = None):
    state = socket.app.state
    await socket.accept()
    state.websocket_connections += 1
    tasks = {asyncio.create_task(wait_until_disconnect(socket)),
             asyncio.create_task(deliver(socket, state, str(auction_id), after))}
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except DATABASE_ERRORS + (TimeoutError,):
        logger.warning("Auction live delivery interrupted", exc_info=True)
        await socket.close(1013)
    except WebSocketDisconnect:
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        state.websocket_connections -= 1
