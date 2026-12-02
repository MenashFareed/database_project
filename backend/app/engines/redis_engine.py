"""Redis is authoritative for active auctions; PostgreSQL registers and archives them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from .base import EVENT_PAGE_SIZE, MAX_PRICE_CENTS, CreateAuction
from .postgres_engine import AUCTION_SELECT, EVENT_SELECT, insert_auction

DEADLINES_KEY = "auctions:deadlines"
LEADERBOARD_KEY = "bids:benchmark:leaderboard"
ARCHIVE_GROUP = "archive"
LUA_PATH = Path(__file__).resolve().parents[1] / "lua"
COMMON_LUA = (LUA_PATH / "common.lua").read_text(encoding="utf-8")


def auction_keys(auction_id: str) -> tuple[str, str, str, str, str]:
    state = f"auction:{auction_id}"
    return state, f"{state}:events", f"{state}:requests", DEADLINES_KEY, f"{state}:live"


def stream_event(fields: dict[str, str]) -> dict[str, Any]:
    return {
        "auction_id": fields["auction_id"],
        "sequence": int(fields["sequence"]),
        "type": fields["type"],
        "bidder_id": fields["bidder_id"] or None,
        "request_id": fields["request_id"] or None,
        "amount_cents": int(fields["amount_cents"]) if fields["amount_cents"] else None,
        "occurred_at_ms": int(fields["occurred_at_ms"]),
    }


class RedisEngine:
    def __init__(self, pool: AsyncConnectionPool, redis: Redis, event_mode: str = "streams", *, leaderboard: bool = False):
        self.pool = pool
        self.redis = redis
        self.event_mode = event_mode
        self.leaderboard = leaderboard
        self._publish = "true" if event_mode == "pubsub" else "false"
        self._create = self._script("create_auction")
        self._activate = self._script("activate_auction")
        self._read = self._script("read_auction")
        self._bid = self._script("place_bid")
        self._close = self._script("close_auction")
        self._quarantine = self._script("quarantine_auction")

    def _script(self, name: str):
        return self.redis.register_script(
            COMMON_LUA + "\n" + (LUA_PATH / f"{name}.lua").read_text(encoding="utf-8")
        )

    async def create(self, payload: CreateAuction) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.transaction():
            auction = await insert_auction(conn, payload, "redis")
            auction_id = auction["id"]
            row = await conn.execute(
                "SELECT redis_run_id FROM auctions WHERE id = %s FOR UPDATE", (auction_id,)
            )
            run_id = (await row.fetchone())["redis_run_id"]
            if run_id is None:
                run_id = (await self.redis.info("server"))["run_id"]
                created = json.loads(
                    await self._create(
                        keys=auction_keys(auction_id),
                        args=[
                            auction_id, run_id, auction["name"], auction["description"],
                            auction["category"], auction["starting_price_cents"],
                            auction["minimum_increment_cents"], auction["deadline_ms"],
                            auction["created_at"].isoformat(), auction["creator_id"] or "",
                        ],
                    )
                )
                if created["outcome"] != "created":
                    raise ValueError(f"Redis initialization failed for {auction_id}: {created['outcome']}")
                await conn.execute(
                    "UPDATE auctions SET redis_run_id = %s WHERE id = %s", (run_id, auction_id)
                )
        # No bid can be acknowledged while the SQL registration is uncommitted.
        # A retry can activate a surviving, registered hash but cannot recreate a missing one.
        await self.activate(auction_id, run_id)
        snapshot = await self.get(auction_id)
        if snapshot is None:
            raise RuntimeError("Auction registration is missing")
        return snapshot

    async def activate(self, auction_id: str, run_id: str) -> bool:
        response = await self._activate(keys=auction_keys(auction_id), args=[auction_id, run_id])
        return json.loads(response)["outcome"] == "activated"

    async def quarantine(self, auction_id: str) -> None:
        await self._quarantine(keys=auction_keys(auction_id), args=[auction_id])

    async def _read_state(self, auction_id: str) -> dict[str, Any]:
        return json.loads(await self._read(keys=auction_keys(auction_id), args=[auction_id]))

    async def _projections(self, auction_id: str | None = None) -> list[dict[str, Any]]:
        query = AUCTION_SELECT.replace(
            "SELECT a.id::text,", "SELECT a.redis_run_id, a.archive_reconciled, a.id::text,"
        )
        query += " WHERE a.engine = 'redis'"
        params = ()
        if auction_id is not None:
            query += " AND a.id = %s"
            params = (auction_id,)
        query += " ORDER BY a.deadline_ms, a.id"
        async with self.pool.connection() as conn:
            return await (await conn.execute(query, params)).fetchall()

    @staticmethod
    def _fallback(projection: dict[str, Any]) -> dict[str, Any]:
        snapshot = projection.copy()
        reconciled = snapshot.pop("archive_reconciled")
        snapshot.pop("redis_run_id")
        if not reconciled:
            snapshot["status"] = "recovery_required"
            snapshot["closed_at_ms"] = None
        return snapshot

    async def get(self, auction_id: str) -> dict[str, Any] | None:
        try:
            state = await self._read_state(auction_id)
        except ResponseError as error:
            if "WRONGTYPE" not in str(error):
                raise
            state = {"outcome": "recovery_required"}
        if "outcome" not in state:
            return state
        projections = await self._projections(auction_id)
        return self._fallback(projections[0]) if projections else None

    async def list(self) -> list[dict[str, Any]]:
        projections = await self._projections()
        snapshots = []
        for offset in range(0, len(projections), 100):
            page = projections[offset : offset + 100]
            async with self.redis.pipeline(transaction=False) as pipe:
                for auction in page:
                    await self._read(keys=auction_keys(auction["id"]), args=[auction["id"]], client=pipe)
                results = await pipe.execute()
            for auction, result in zip(page, results, strict=True):
                snapshot = json.loads(result)
                snapshots.append(self._fallback(auction) if "outcome" in snapshot else snapshot)
        return snapshots

    async def bid(
        self, auction_id: str, bidder_id: str, amount_cents: int, request_id: str
    ) -> dict[str, Any]:
        if type(amount_cents) is not int or not 1 <= amount_cents <= MAX_PRICE_CENTS:
            return {"outcome": "invalid_amount", "replayed": False}
        keys = auction_keys(auction_id)
        if self.leaderboard:
            keys += (LEADERBOARD_KEY,)
        result = json.loads(
            await self._bid(
                keys=keys,
                args=[auction_id, bidder_id, request_id, amount_cents, self._publish],
            )
        )
        if result["outcome"] == "not_found" and await self._projections(auction_id):
            # A missing hash from a known definition is a failure, never a fresh auction.
            result["outcome"] = "recovery_required"
        return result

    async def top_bids(self, limit: int) -> list[dict[str, Any]]:
        rows = await self.redis.zrevrange(LEADERBOARD_KEY, 0, limit - 1, withscores=True)
        bids = []
        for member, score in rows:
            request_id, auction_id = member.split(":")
            bids.append({"auction_id": auction_id, "request_id": request_id, "amount_cents": int(score)})
        return bids

    async def events(
        self, auction_id: str, after: int = 0, limit: int = EVENT_PAGE_SIZE
    ) -> list[dict[str, Any]]:
        try:
            rows = await self.redis.xrange(auction_keys(auction_id)[1], min=f"({after}-0", count=limit)
        except ResponseError as error:
            if "WRONGTYPE" not in str(error):
                raise
            rows = []
        if rows:
            return [stream_event(fields) for _, fields in rows]
        if await self.redis.exists(auction_keys(auction_id)[0]):
            return []
        # Retained Redis history is the live source; SQL can still show verified
        # historical records if the process restarted without its memory image.
        async with self.pool.connection() as conn:
            return await (await conn.execute(
                EVENT_SELECT + """
                    WHERE auction_id = %s AND sequence > %s AND EXISTS (
                        SELECT 1 FROM auctions WHERE id = %s AND engine = 'redis'
                    )
                    ORDER BY sequence LIMIT %s
                    """,
                (auction_id, after, auction_id, limit),
            )).fetchall()

    async def close(self, auction_id: str) -> dict[str, Any] | None:
        await self._close(keys=auction_keys(auction_id), args=[auction_id, self._publish])
        return await self.get(auction_id)

    async def close_due(self) -> int:
        seconds, microseconds = await self.redis.time()
        now = seconds * 1000 + microseconds // 1000
        offset = 0
        closed = 0
        while True:
            due = await self.redis.zrangebyscore(DEADLINES_KEY, "-inf", now, start=offset, num=100)
            for auction_id in due:
                result = json.loads(await self._close(
                    keys=auction_keys(auction_id), args=[auction_id, self._publish]
                ))
                if result.get("type") == "auction_closed":
                    closed += 1
                else:
                    offset += 1
            if len(due) < 100:
                return closed


    async def recovery_status(self) -> dict[str, Any]:
        auctions = await self.list()
        quarantined = [auction["id"] for auction in auctions if auction["status"] == "recovery_required"]
        return {"status": "recovery_required" if quarantined else "healthy", "quarantined": len(quarantined)}

    async def archive_status(self) -> dict[str, Any]:
        from app.workers.archive_worker import archive_metrics

        return await archive_metrics(self)
