"""Contracts shared by the two authoritative bidding stores."""

from __future__ import annotations

from typing import Any, Protocol, Required, TypedDict

MAX_PRICE_CENTS = 1_000_000_000_000
MAX_DEADLINE_MS = 90_000_000_000_000
EVENT_PAGE_SIZE = 200


class CreateAuction(TypedDict, total=False):
    id: str
    creator_id: str
    item_id: str
    name: str
    description: str
    category: str
    starting_price_cents: Required[int]
    minimum_increment_cents: Required[int]
    deadline_ms: Required[int]


class BiddingEngine(Protocol):
    async def create(self, payload: CreateAuction) -> dict[str, Any]: ...
    async def get(self, auction_id: str) -> dict[str, Any] | None: ...
    async def list(self) -> list[dict[str, Any]]: ...

    async def bid(
        self, auction_id: str, bidder_id: str, amount_cents: int, request_id: str
    ) -> dict[str, Any]: ...

    async def events(
        self, auction_id: str, after: int = 0, limit: int = EVENT_PAGE_SIZE
    ) -> list[dict[str, Any]]: ...

    async def close(self, auction_id: str) -> dict[str, Any] | None: ...
    async def close_due(self) -> int: ...
