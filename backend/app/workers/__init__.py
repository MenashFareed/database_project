"""Background processes and their durable heartbeats."""

from typing import Any

from psycopg.types.json import Jsonb


async def publish_heartbeat(pool, worker: str, detail: dict[str, Any]) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO worker_heartbeats (worker, updated_at, detail)
            VALUES (%s, clock_timestamp(), %s)
            ON CONFLICT (worker) DO UPDATE
            SET updated_at = EXCLUDED.updated_at, detail = EXCLUDED.detail
            """,
            (worker, Jsonb(detail)),
        )


async def worker_heartbeats(pool) -> dict[str, Any]:
    async with pool.connection() as conn:
        rows = await (await conn.execute("""
            SELECT worker, updated_at, detail,
                updated_at > clock_timestamp() - interval '15 seconds' AS recent
            FROM worker_heartbeats
        """)).fetchall()
    return {
        row["worker"]: {
            "healthy": row["recent"] and row["detail"].get("status", "healthy") == "healthy",
            "status": row["detail"].get("status", "healthy") if row["recent"] else "stale",
            "updated_at": row["updated_at"],
            "detail": row["detail"],
        }
        for row in rows
    }
