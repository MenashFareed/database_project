from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.auth import issue_token, token_subject
from app.schemas import PlaceBid
from database.seed import catalog, users


@pytest.mark.parametrize("amount", [True, "1100", 1100.5, 0, -1, 1_000_000_000_001])
def test_bid_schema_requires_bounded_integer_cents(amount):
    with pytest.raises(ValidationError):
        PlaceBid.model_validate({"amount_cents": amount, "request_id": str(uuid4())})


def test_bidder_identity_cannot_be_supplied_in_request_payload():
    with pytest.raises(ValidationError, match="extra_forbidden"):
        PlaceBid.model_validate(
            {"amount_cents": 1100, "request_id": str(uuid4()), "bidder_id": str(uuid4())}
        )


def test_signed_token_binds_identity_and_expires(monkeypatch):
    secret = "demo-unit-test"
    bidder_id = uuid4()
    monkeypatch.setattr("app.auth.time.time", lambda: 123456)
    token = issue_token(secret, str(bidder_id))
    assert token_subject(secret, token) == bidder_id
    assert token_subject("different-test-secret", token) is None
    payload, signature = token.split(".")
    tampered = f"{'B' if payload[0] == 'A' else 'A'}{payload[1:]}.{signature}"
    assert token_subject(secret, tampered) is None
    monkeypatch.setattr("app.auth.time.time", lambda: 123456 + 8 * 3600)
    assert token_subject(secret, token) is None


def test_synthetic_catalog_and_users_are_unique_and_deterministic():
    first_users = users()
    assert first_users == users()
    assert len({row[0] for row in first_users}) == len(first_users) >= 500
    assert len({row[2] for row in first_users}) == len(first_users)
    assert len([row for row in first_users if row[3] == "admin"]) == 1
    first_catalog = catalog()
    assert first_catalog == catalog()
    assert len({row[0] for row in first_catalog}) == len(first_catalog) >= 100


def test_extended_bidder_roster_preserves_existing_identities():
    expanded = users(1000)
    assert expanded[:500] == users()
    assert len(expanded) == len({row[0] for row in expanded}) == 1001
    assert len({row[2] for row in expanded}) == 1001
    assert expanded[-1][2:] == ("bidder_1000", "bidder")


@pytest.mark.parametrize("count", [0, -1, 1001])
def test_bidder_roster_rejects_unsupported_counts(count):
    with pytest.raises(ValueError, match="bidder_count"):
        users(count)
