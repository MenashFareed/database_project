"""Signed local persona tokens with database-backed roles."""

import base64
import hashlib
import hmac
import json
import time
from uuid import UUID


def _signature(secret: str, payload: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def issue_token(secret: str, user_id: str) -> str:
    data = json.dumps({"sub": str(user_id), "exp": int(time.time()) + 8 * 3600}).encode()
    payload = base64.urlsafe_b64encode(data).decode()
    return f"{payload}.{_signature(secret, payload)}"


def token_subject(secret: str, token: str) -> UUID | None:
    if len(token) > 512:
        return None
    payload, delimiter, signature = token.partition(".")
    if not delimiter or not signature.isascii() or not hmac.compare_digest(_signature(secret, payload), signature):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload))
        return UUID(data["sub"]) if int(data["exp"]) > time.time() else None
    except (ValueError, TypeError, KeyError):
        return None
