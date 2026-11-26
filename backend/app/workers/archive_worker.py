"""At-least-once Stream consumption with verified, idempotent SQL writes."""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from psycopg import IntegrityError
from psycopg.types.json import Jsonb
from redis.exceptions import ResponseError

from app.engines.postgres_engine import EVENT_SELECT
from app.engines.redis_engine import ARCHIVE_GROUP, RedisEngine, auction_keys, stream_event

log = logging.getLogger(__name__)


class WorkerInterrupted(RuntimeError):
    """An intentionally unacknowledged worker interruption in an isolated test."""


class ArchiveIntegrityError(ValueError):
    """A Stream event conflicts with a durable record or auction invariant."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ArchiveIntegrityError(message)


async def fetch_event(conn, auction_id: str, sequence: int) -> dict[str, Any] | None:
    return await (await conn.execute(
        EVENT_SELECT + " WHERE auction_id = %s AND sequence = %s", (auction_id, sequence)
    )).fetchone()


async def apply_event(conn, auction: dict[str, Any], event: dict[str, Any]) -> None:
    auction_id = auction["id"]
    sequence = event["sequence"]
    amount = event["amount_cents"]
    bidder_id = event["bidder_id"]
    request_id = event["request_id"]
    occurred_at_ms = event["occurred_at_ms"]
    starting = auction["starting_price_cents"]
    increment = auction["minimum_increment_cents"]

    require(event["auction_id"] == auction_id and sequence > 0, "Event identity mismatch")
    previous = await fetch_event(conn, auction_id, sequence)
    if previous is not None:
        # Once the SQL transaction included the bid and its event, a matching
        # event is proof of the original insert. Verify the accepted row too.
        require(previous == event, "Repeated sequence has a different payload")
        if event["type"] == "bid_accepted":
            existing = await (await conn.execute("""
                SELECT sequence, bidder_id::text, amount_cents, occurred_at_ms
                FROM accepted_bids WHERE auction_id = %s AND request_id = %s
            """, (auction_id, request_id))).fetchone()
            require(
                existing == {key: event[key] for key in ("sequence", "bidder_id", "amount_cents", "occurred_at_ms")},
                "Repeated bid has a different archived payload",
            )
        return

    if event["type"] == "bid_accepted":
        require(
            amount is not None and bidder_id is not None and request_id is not None,
            "Accepted bid is missing required fields",
        )
        require(occurred_at_ms < auction["deadline_ms"], "Accepted bid at or after deadline")
        require(amount >= starting + sequence * increment, "Bid violates minimum price bound")
        previous_bid = await fetch_event(conn, auction_id, sequence - 1)
        if previous_bid:
            require(previous_bid["type"] == "bid_accepted", "Bid appears after closure")
            require(amount >= previous_bid["amount_cents"] + increment, "Bid price did not advance")
        next_event = await fetch_event(conn, auction_id, sequence + 1)
        if next_event:
            if next_event["type"] == "bid_accepted":
                require(next_event["amount_cents"] >= amount + increment, "Next bid price did not advance")
            else:
                require(
                    next_event["amount_cents"] == amount and next_event["bidder_id"] == bidder_id,
                    "Closure does not match the last bid",
                )
        require(
            auction["status"] != "closed" or sequence < auction["sequence"],
            "Bid appears after finalized closure",
        )
        await conn.execute(
            """
            INSERT INTO accepted_bids
                (auction_id, request_id, bidder_id, amount_cents, sequence, occurred_at_ms)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (auction_id, request_id, bidder_id, amount, sequence, occurred_at_ms),
        )
        response = {
            "outcome": "accepted",
            "replayed": False,
            "sequence": sequence,
            "current_price_cents": amount,
            "minimum_bid_cents": amount + increment,
            "occurred_at_ms": occurred_at_ms,
        }
        await conn.execute(
            """
            INSERT INTO bid_request_receipts (auction_id, request_id, bidder_id, amount_cents, response)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (auction_id, request_id, bidder_id, amount, Jsonb(response)),
        )
    elif event["type"] == "auction_closed":
        require(request_id is None and occurred_at_ms >= auction["deadline_ms"], "Invalid closure")
        require(sequence > auction["sequence"], "Closure precedes a later event")
        if sequence == 1:
            require(amount is None and bidder_id is None, "Unbid auction has a winner")
        else:
            require(amount is not None and bidder_id is not None, "Closure is missing the winner")
            require(amount >= starting + (sequence - 1) * increment, "Winner violates minimum price bound")
            last_bid = await fetch_event(conn, auction_id, sequence - 1)
            if last_bid:
                require(
                    last_bid["type"] == "bid_accepted"
                    and last_bid["amount_cents"] == amount
                    and last_bid["bidder_id"] == bidder_id,
                    "Closure does not match the last bid",
                )
    else:
        raise ArchiveIntegrityError("Unknown auction event type")

    await conn.execute(
        """
        INSERT INTO auction_events
            (auction_id, sequence, type, bidder_id, amount_cents, request_id, occurred_at_ms)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (auction_id, sequence, event["type"], bidder_id, amount, request_id, occurred_at_ms),
    )
    if sequence <= auction["sequence"]:
        return
    closed = event["type"] == "auction_closed"
    projection = {
        "status": "closed" if closed else "open",
        "closed_at_ms": occurred_at_ms if closed else None,
        "sequence": sequence,
        "bid_count": sequence - int(closed),
        "current_price_cents": amount if amount is not None else starting,
        "leader_id": bidder_id,
    }
    await conn.execute(
        """
        UPDATE auctions SET status = %(status)s, closed_at_ms = %(closed_at_ms)s,
            sequence = %(sequence)s, bid_count = %(bid_count)s,
            current_price_cents = %(current_price_cents)s, leader_id = %(leader_id)s
        WHERE id = %(auction_id)s
        """,
        {**projection, "auction_id": auction_id},
    )
    auction.update(projection)


async def verify_prefix(conn, auction: dict[str, Any]) -> None:
    auction_id = auction["id"]
    row = await (await conn.execute(
        "SELECT verified_sequence, warning FROM archive_reconciliation WHERE auction_id = %s",
        (auction_id,),
    )).fetchone()
    verified = row["verified_sequence"] if row else 0
    # Every inserted adjacency is checked. A contiguous prefix proves no SQL
    # holes; it does not prove that Redis did not lose an unarchived tail.
    result = await (await conn.execute("""
        WITH suffix AS (
            SELECT sequence, %s + row_number() OVER (ORDER BY sequence) AS expected
            FROM auction_events WHERE auction_id = %s AND sequence > %s
        )
        SELECT COALESCE(min(expected) FILTER (WHERE sequence <> expected) - 1,
            max(sequence), %s) AS verified FROM suffix
    """, (verified, auction_id, verified, verified))).fetchone()
    verified = result["verified"]
    reconciled = auction["status"] == "closed" and verified == auction["sequence"] and not (row and row["warning"])
    await conn.execute("""
        INSERT INTO archive_reconciliation
            (auction_id, verified_sequence, reconciled_at)
        VALUES (%s, %s, CASE WHEN %s THEN clock_timestamp() END)
        ON CONFLICT (auction_id) DO UPDATE
        SET verified_sequence = EXCLUDED.verified_sequence,
            reconciled_at = COALESCE(archive_reconciliation.reconciled_at, EXCLUDED.reconciled_at),
            updated_at = clock_timestamp()
    """, (auction_id, verified, reconciled))
    if reconciled:
        await conn.execute("UPDATE auctions SET archive_reconciled = true WHERE id = %s", (auction_id,))


async def record_warning(engine: RedisEngine, auction_id: str, warning: str) -> None:
    await engine.quarantine(auction_id)
    async with engine.pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE auctions SET archive_reconciled = false WHERE id = %s", (auction_id,)
        )
        await conn.execute("""
            INSERT INTO archive_reconciliation (auction_id, warning)
            VALUES (%s, %s)
            ON CONFLICT (auction_id) DO UPDATE
            SET warning = EXCLUDED.warning, reconciled_at = NULL, updated_at = clock_timestamp()
        """, (auction_id, warning))


class ArchiveWorker:
    def __init__(
        self,
        engine: RedisEngine,
        batch_size: int = 100,
        claim_ms: int = 5000,
        failpoint: str | None = None,
    ):
        self.engine = engine
        self.redis = engine.redis
        self.batch_size = max(1, min(batch_size, 500))
        self.claim_ms = max(0, claim_ms)
        self.failpoint = failpoint
        self.consumer = f"archive-{uuid4()}"
        self.group_keys: set[str] = set()
        self.claim_cursors: dict[str, str] = {}
        self.lag_ms: int | None = None

    async def _messages(self, key: str) -> Sequence:
        if key not in self.group_keys:
            try:
                await self.redis.xgroup_create(key, ARCHIVE_GROUP, id="0-0")
            except ResponseError as error:
                if "BUSYGROUP" not in str(error):
                    if "requires the key to exist" in str(error):
                        return []
                    raise
            self.group_keys.add(key)
        try:
            pending = await self.redis.xpending(key, ARCHIVE_GROUP)
            if pending["pending"]:
                cursor, claimed, deleted = await self.redis.xautoclaim(
                    key, ARCHIVE_GROUP, self.consumer, self.claim_ms,
                    start_id=self.claim_cursors.get(key, "0-0"), count=self.batch_size,
                )
                self.claim_cursors[key] = cursor
                require(not deleted, "Pending entries were deleted from the Stream")
                if claimed:
                    return claimed
            rows = await self.redis.xreadgroup(
                ARCHIVE_GROUP, self.consumer, {key: ">"}, count=self.batch_size
            )
            return rows[0][1] if rows else []
        except ResponseError as error:
            if "NOGROUP" not in str(error):
                raise
            # A process restart or volume reset can remove a previously known group.
            self.group_keys.discard(key)
            self.claim_cursors.pop(key, None)
            return []

    async def _archive(self, auction_id: str, messages: Sequence) -> None:
        events = []
        for entry_id, fields in messages:
            try:
                event = stream_event(fields)
            except (KeyError, ValueError) as error:
                raise ArchiveIntegrityError("Malformed Stream payload") from error
            require(entry_id == f"{event['sequence']}-0", "Stream ID disagrees with sequence")
            events.append(event)

        async with self.engine.pool.connection() as conn, conn.transaction():
            row = await conn.execute("""
                SELECT id::text, starting_price_cents, minimum_increment_cents, deadline_ms,
                    sequence, status
                FROM auctions WHERE id = %s AND engine = 'redis' FOR UPDATE
            """, (auction_id,))
            auction = await row.fetchone()
            require(auction is not None, "No registered SQL auction for Stream")
            for event in sorted(events, key=lambda event: event["sequence"]):
                await apply_event(conn, auction, event)
            await verify_prefix(conn, auction)
            if self.failpoint == "before_commit":
                raise WorkerInterrupted("before_commit")

        if self.failpoint == "after_commit":
            raise WorkerInterrupted("after_commit")
        oldest_time = min(event["occurred_at_ms"] for event in events)
        self.lag_ms = max(0, time.time_ns() // 1_000_000 - oldest_time)
        # A worker failure after the commit is safe. Another consumer will
        # reclaim the PEL entry and compare it to the committed records.
        await self.redis.xack(auction_keys(auction_id)[1], ARCHIVE_GROUP, *(row[0] for row in messages))

    async def step(self, auction_id: str | None = None) -> int:
        auctions = await self.engine._projections(auction_id)
        processed = 0
        async with self.redis.pipeline(transaction=False) as pipe:
            for auction in auctions:
                pipe.type(auction_keys(auction["id"])[1])
            kinds = await pipe.execute()
        for auction, kind in zip(auctions, kinds, strict=True):
            auction_id = auction["id"]
            key = auction_keys(auction_id)[1]
            try:
                if kind == "none":
                    continue
                require(kind == "stream", "Unexpected event-key type")
                messages = await self._messages(key)
                if messages:
                    await self._archive(auction_id, messages)
                    processed += len(messages)
            except (ArchiveIntegrityError, IntegrityError) as error:
                warning = str(error).splitlines()[0]
                log.error("archive integrity check failed", extra={"auction_id": auction_id, "warning": warning})
                await record_warning(self.engine, auction_id, warning)
        return processed


async def archive_metrics(engine: RedisEngine) -> dict[str, Any]:
    auctions = await engine._projections()
    keys = [auction_keys(auction["id"])[1] for auction in auctions]
    async with engine.redis.pipeline(transaction=False) as pipe:
        for key in keys:
            pipe.xinfo_groups(key)
            pipe.xlen(key)
        responses = await pipe.execute(raise_on_error=False)
    pending = 0
    backlog = 0
    for groups, length in zip(responses[::2], responses[1::2], strict=True):
        if not isinstance(length, int):
            continue
        group = next((group for group in groups if group["name"] == ARCHIVE_GROUP), None) if isinstance(groups, list) else None
        if group is None:
            backlog += length
            continue
        pending += group["pending"]
        lag = group.get("lag")
        backlog += lag if lag is not None else max(0, length - int(group["last-delivered-id"].split("-")[0]))
    async with engine.pool.connection() as conn:
        warnings = await (await conn.execute("""
            SELECT auction_id::text, warning FROM archive_reconciliation
            WHERE warning IS NOT NULL
            ORDER BY updated_at DESC LIMIT 20
        """)).fetchall()
        heartbeat = await (await conn.execute("""
            SELECT detail FROM worker_heartbeats WHERE worker = 'archive'
        """)).fetchone()
    return {
        "pending": pending,
        "backlog": backlog + pending,
        "lag_ms": heartbeat["detail"].get("lag_ms") if heartbeat else None,
        "warnings": warnings,
    }
