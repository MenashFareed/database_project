"""Periodically finalize auctions whose authoritative server clock reached the deadline."""

from app.engines.base import BiddingEngine


async def close_due_auctions(engine: BiddingEngine) -> dict[str, int | str]:
    return {"status": "healthy", "closed_last_tick": await engine.close_due()}
