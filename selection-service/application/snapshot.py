"""Read the last committed authorization projection only for the current Identity epoch."""

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

from fastapi import HTTPException


def fallback_profile(
    marker: Path, epoch: str, secret: str, uid: str, encoded: str, jti: str | None
) -> dict[str, Any] | None:
    try:
        envelope = marker.with_name(marker.name + ".snapshot").read_bytes()
        signature, sep, payload = envelope.partition(b"\n")
        expected = (
            hmac.new(secret.encode(), b"selection:projection:v1:" + payload, "sha256")
            .hexdigest()
            .encode()
        )
        if not sep or not hmac.compare_digest(signature, expected):
            return None
        snapshot = json.loads(payload)
        if snapshot["version"] != 1 or snapshot["epoch"] != epoch:
            return None
        original = hashlib.sha256(encoded.encode()).hexdigest()
        session = (
            hashlib.sha256(("session:" + jti).encode()).hexdigest() if jti else original
        )
        if original in snapshot["revoked"] or session in snapshot["revoked"]:
            raise HTTPException(401, "Сеанс завершён")
        profile = snapshot["users"].get(uid)
        if profile is None:
            raise HTTPException(401, "Аккаунт недоступен")
        permissions = profile["permissions"]
        if not isinstance(permissions, list) or not all(
            isinstance(p["name"], str) and isinstance(p["edition_id"], str)
            for p in permissions
        ):
            return None
        return {
            "id": uid,
            "email": "",
            "display_name": profile["display_name"],
            "permissions": permissions,
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
