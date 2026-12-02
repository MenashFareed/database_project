"""PostgreSQL reference engine with row-level serialization and committed events."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4, uuid5

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from .base import EVENT_PAGE_SIZE, MAX_PRICE_CENTS, CreateAuction

DB_TIME_MS = "floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint"

AUCTION_SELECT = """
    SELECT a.id::text, i.name, i.description, i.category,
           a.starting_price_cents, a.minimum_increment_cents, a.current_price_cents,
           a.leader_id::text, a.status, a.bid_count, a.sequence, a.deadline_ms,
           a.engine, a.created_at, a.closed_at_ms, a.creator_id::text
    FROM auctions AS a
    JOIN items AS i ON i.id = a.item_id
"""

EVENT_SELECT = """
    SELECT auction_id::text, sequence, type, bidder_id::text, amount_cents,
           request_id::text, occurred_at_ms
    FROM auction_events
"""

TOP_BIDS = """
    SELECT auction_id::text, request_id::text, amount_cents
    FROM accepted_bids
    ORDER BY accepted_bids.amount_cents DESC, accepted_bids.request_id DESC, accepted_bids.auction_id DESC
    LIMIT %s
"""


async def get_auction(
    conn: AsyncConnection, auction_id: str, engine: str
) -> dict[str, Any] | None:
    cursor = await conn.execute(
        AUCTION_SELECT + " WHERE a.id = %s AND a.engine = %s", (auction_id, engine)
    )
    return await cursor.fetchone()


async def list_auctions(conn: AsyncConnection, engine: str) -> list[dict[str, Any]]:
    cursor = await conn.execute(
        AUCTION_SELECT + " WHERE a.engine = %s ORDER BY a.deadline_ms, a.id", (engine,)
    )
    return await cursor.fetchall()


async def insert_auction(
    conn: AsyncConnection, payload: CreateAuction, engine: str
) -> dict[str, Any]:
    auction_id = UUID(payload["id"]) if "id" in payload else uuid4()
    item_id = payload.get("item_id")
    if item_id is None:
        item_id = str(uuid5(auction_id, "item"))
        await conn.execute(
            """
            INSERT INTO items (id, name, description, category)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (item_id, payload["name"], payload["description"], payload["category"]),
        )

    await conn.execute(
        """
        INSERT INTO auctions
            (id, item_id, creator_id, engine, starting_price_cents,
             minimum_increment_cents, current_price_cents, deadline_ms)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (id) DO NOTHING
        """,
        (
            auction_id,
            item_id,
            payload.get("creator_id"),
            engine,
            payload["starting_price_cents"],
            payload["minimum_increment_cents"],
            payload["starting_price_cents"],
            payload["deadline_ms"],
        ),
    )
    auction = await get_auction(conn, str(auction_id), engine)
    if auction is None:
        raise ValueError("Auction identifier is assigned to another bidding engine")
    return auction


async def _database_time_ms(conn: AsyncConnection) -> int:
    cursor = await conn.execute(f"SELECT {DB_TIME_MS} AS milliseconds")
    return (await cursor.fetchone())["milliseconds"]


async def _lock_auction(conn: AsyncConnection, auction_id: str) -> dict[str, Any] | None:
    cursor = await conn.execute(
        """
        SELECT id::text, status, deadline_ms, current_price_cents, minimum_increment_cents,
               leader_id::text, sequence
        FROM auctions
        WHERE id = %s AND engine = 'postgres'
        FOR UPDATE
        """,
        (auction_id,),
    )
    return await cursor.fetchone()


async def _finalize(
    conn: AsyncConnection, auction: dict[str, Any], now_ms: int
) -> None:
    auction_id = auction["id"]
    sequence = auction["sequence"] + 1
    await conn.execute(
        """
        UPDATE auctions SET status = 'closed', closed_at_ms = %s, sequence = %s
        WHERE id = %s
        """,
        (now_ms, sequence, auction_id),
    )
    await conn.execute(
        """
        INSERT INTO auction_events
            (auction_id, sequence, type, bidder_id, amount_cents, occurred_at_ms)
        VALUES (%s, %s, 'auction_closed', %s, %s, %s)
        """,
        (
            auction_id,
            sequence,
            auction["leader_id"],
            auction["current_price_cents"] if auction["leader_id"] else None,
            now_ms,
        ),
    )


class PostgresEngine:
    def __init__(self, pool: AsyncConnectionPool):
        self.pool = pool

    async def create(self, payload: CreateAuction) -> dict[str, Any]:
        async with self.pool.connection() as conn, conn.transaction():
            return await insert_auction(conn, payload, "postgres")

    async def get(self, auction_id: str) -> dict[str, Any] | None:
        async with self.pool.connection() as conn:
            return await get_auction(conn, auction_id, "postgres")

    async def list(self) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            return await list_auctions(conn, "postgres")

    async def top_bids(self, limit: int) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            return await (await conn.execute(TOP_BIDS, (limit,))).fetchall()

    async def bid(
        self, auction_id: str, bidder_id: str, amount_cents: int, request_id: str
    ) -> dict[str, Any]:
        if type(amount_cents) is not int or not 1 <= amount_cents <= MAX_PRICE_CENTS:
            return {"outcome": "invalid_amount", "replayed": False}

        async with self.pool.connection() as conn, conn.transaction():
            auction = await _lock_auction(conn, auction_id)
            if auction is None:
                return {"outcome": "not_found", "replayed": False}

            # Query receipts after locking. With READ COMMITTED this statement can
            # see a prior bidder's transaction even if the lock request had to wait.
            receipt_result = await conn.execute(
                f"""
                SELECT r.bidder_id::text, r.amount_cents, r.response, {DB_TIME_MS} AS now_ms
                FROM (VALUES (1)) AS lookup(anchor)
                LEFT JOIN bid_request_receipts AS r ON r.auction_id = %s AND r.request_id = %s
                """,
                (auction_id, request_id),
            )
            receipt = await receipt_result.fetchone()
            if receipt["response"] is not None:
                if receipt["bidder_id"] == bidder_id and receipt["amount_cents"] == amount_cents:
                    return {**receipt["response"], "replayed": True}
                return {"outcome": "request_conflict", "replayed": False}

            now_ms = receipt["now_ms"]
            minimum = auction["current_price_cents"] + auction["minimum_increment_cents"]
            result = {
                "replayed": False,
                "sequence": auction["sequence"],
                "current_price_cents": auction["current_price_cents"],
                "minimum_bid_cents": minimum,
            }
            if auction["status"] == "recovery_required":
                result["outcome"] = "recovery_required"
            elif auction["status"] != "open" or now_ms >= auction["deadline_ms"]:
                result["outcome"] = "auction_closed"
            elif amount_cents < minimum:
                result["outcome"] = "bid_too_low"
            else:
                sequence = auction["sequence"] + 1
                # Feed the accepted bid into the event insert in one round trip.
                await conn.execute(
                    """
                    WITH updated AS (
                        UPDATE auctions
                        SET current_price_cents = %s, leader_id = %s,
                            bid_count = bid_count + 1, sequence = %s
                        WHERE id = %s
                        RETURNING id, current_price_cents, leader_id, sequence
                    ), accepted AS (
                        INSERT INTO accepted_bids
                            (auction_id, request_id, bidder_id, amount_cents, sequence, occurred_at_ms)
                        SELECT id, %s, leader_id, current_price_cents, sequence, %s FROM updated
                        RETURNING auction_id, request_id, bidder_id, amount_cents, sequence, occurred_at_ms
                    )
                    INSERT INTO auction_events
                        (auction_id, sequence, type, bidder_id, amount_cents, request_id, occurred_at_ms)
                    SELECT auction_id, sequence, 'bid_accepted', bidder_id, amount_cents, request_id,
                           occurred_at_ms
                    FROM accepted
                    """,
                    (amount_cents, bidder_id, sequence, auction_id, request_id, now_ms),
                )
                result.update(
                    outcome="accepted",
                    sequence=sequence,
                    current_price_cents=amount_cents,
                    minimum_bid_cents=amount_cents + auction["minimum_increment_cents"],
                    occurred_at_ms=now_ms,
                )

            await conn.execute(
                """
                INSERT INTO bid_request_receipts
                    (auction_id, request_id, bidder_id, amount_cents, response)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (auction_id, request_id, bidder_id, amount_cents, Jsonb(result)),
            )
        # Returning after context exit ensures the receipt, event and state are committed.
        return result

    async def events(
        self, auction_id: str, after: int = 0, limit: int = EVENT_PAGE_SIZE
    ) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            cursor = await conn.execute(
                EVENT_SELECT + """
                    WHERE auction_id = %s AND sequence > %s AND EXISTS (
                        SELECT 1 FROM auctions WHERE id = %s AND engine = 'postgres'
                    )
                    ORDER BY sequence
                    LIMIT %s
                    """,
                (auction_id, after, auction_id, limit),
            )
            return await cursor.fetchall()

    async def close(self, auction_id: str) -> dict[str, Any] | None:
        async with self.pool.connection() as conn, conn.transaction():
            auction = await _lock_auction(conn, auction_id)
            if auction is None:
                return None
            now_ms = await _database_time_ms(conn)
            if auction["status"] == "open" and now_ms >= auction["deadline_ms"]:
                await _finalize(conn, auction, now_ms)
            return await get_auction(conn, auction_id, "postgres")

    async def close_due(self) -> int:
        closed = 0
        async with self.pool.connection() as conn:
            # Lock and commit each closure independently. SKIP LOCKED lets a bid
            # holding the row finish; the next worker cycle can finalize it.
            for _ in range(50):
                async with conn.transaction():
                    cursor = await conn.execute(f"""
                        SELECT id::text, sequence, leader_id::text, current_price_cents,
                               {DB_TIME_MS} AS now_ms
                        FROM auctions
                        WHERE engine = 'postgres' AND status = 'open'
                            AND deadline_ms <= floor(extract(epoch FROM statement_timestamp()) * 1000)::bigint
                        ORDER BY deadline_ms, id
                        LIMIT 1
                        FOR UPDATE SKIP LOCKED
                        """)
                    auction = await cursor.fetchone()
                    if auction is None:
                        break
                    await _finalize(conn, auction, auction["now_ms"])
                    closed += 1
        return closed
