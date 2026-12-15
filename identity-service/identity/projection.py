"""Build the signed, minimal authorization view consumed by Selection."""

import hmac
import json
import time
from typing import TypedDict

import psycopg
from psycopg.rows import DictRow


class Profile(TypedDict):
    display_name: str
    permissions: list[dict[str, str]]


def signed_snapshot(db: psycopg.Connection[DictRow], epoch: str, secret: str) -> bytes:
    """Read the exact transaction state, including accounts without group membership."""
    users: dict[str, Profile] = {
        row["id"]: {"display_name": row["display_name"], "permissions": []}
        for row in db.execute("SELECT id, display_name FROM users ORDER BY id")
    }
    for grant in db.execute(
        """SELECT DISTINCT m.user_id, g.edition_id, unnest(g.permissions) AS name
           FROM memberships m JOIN groups g ON g.id=m.group_id
           ORDER BY m.user_id, g.edition_id, name"""
    ):
        users[grant["user_id"]]["permissions"].append(
            {"name": grant["name"], "edition_id": grant["edition_id"]}
        )
    revoked = [
        row["digest"]
        for row in db.execute(
            "SELECT digest FROM revoked_tokens WHERE expires_at>%s ORDER BY digest",
            (int(time.time()),),
        )
    ]
    content = json.dumps(
        {"version": 1, "epoch": epoch, "users": users, "revoked": revoked},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    signer = hmac.new(secret.encode(), b"selection:projection:v1:", "sha256")
    signer.update(content)
    return signer.hexdigest().encode("ascii") + b"\n" + content
