"""Single-use approvals in the serialized, account-bound provider."""

import hashlib
import hmac
import json
import secrets
import time
from protonlite import _blood

TTL = 300


def check(native, operation, confirmation, review, *state):
    key = "review:" + operation
    prior = native.previews.pop(key, None)
    user = native.policy.get("user_id")
    if not user or not isinstance(confirmation, str):
        raise PermissionError()
    digest = hashlib.sha256(
        json.dumps([user, operation, review, state], sort_keys=True).encode()
    ).digest()
    if not confirmation:
        token = secrets.token_hex(32)
        native.previews[key] = (time.monotonic() + TTL, token, digest)
        return {
            **review,
            "requires_confirmation": True,
            "confirmation": token,
            "expires_in": TTL,
        }
    if _blood.available():
        if not _blood.call(
            "provider.review",
            pending=bool(prior),
            fresh=bool(prior and time.monotonic() < prior[0]),
            same_token=bool(prior and hmac.compare_digest(confirmation, prior[1])),
            same_snapshot=bool(prior and prior[2] == digest),
        ):
            raise PermissionError("Review again")
        return None
    if (
        not prior
        or time.monotonic() >= prior[0]
        or not hmac.compare_digest(confirmation, prior[1])
        or prior[2] != digest
    ):
        raise PermissionError("Review again")
    return None
