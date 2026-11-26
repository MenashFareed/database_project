"""Validate currency and request payloads consistently before engine dispatch."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

MAX_CENTS = 1_000_000_000_000


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DemoLogin(Payload):
    username: str = Field(min_length=1, max_length=40)


class CreateAuction(Payload):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=1500)
    category: str = Field(min_length=1, max_length=60)
    starting_price_cents: int = Field(strict=True, ge=0, le=MAX_CENTS)
    minimum_increment_cents: int = Field(strict=True, ge=1, le=MAX_CENTS)
    duration_seconds: int = Field(strict=True, ge=1, le=2_592_000)
    item_id: UUID | None = None


class PlaceBid(Payload):
    amount_cents: int = Field(strict=True, ge=1, le=MAX_CENTS)
    request_id: UUID
