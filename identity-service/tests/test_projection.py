"""Verify the Selection authorization contract from the reader's perspective."""

import hashlib
import hmac
import json
import stat
import time
from typing import TypedDict
from unittest.mock import patch

import jwt
import psycopg
from identity_case import IdentityCase

from identity.projection import Profile


class Snapshot(TypedDict):
    version: int
    epoch: str
    users: dict[str, Profile]
    revoked: list[str]


class ProjectionTests(IdentityCase):
    def setUp(self) -> None:
        super().setUp()
        marker = self.settings.epoch_path
        assert marker is not None
        self.marker = marker
        self.snapshot = marker.with_name(marker.name + ".snapshot")

    def read_snapshot(self) -> Snapshot:
        signature, raw = self.snapshot.read_bytes().split(b"\n", 1)
        expected = hmac.new(
            self.settings.jwt_secret.encode(),
            b"selection:projection:v1:" + raw,
            "sha256",
        ).hexdigest()
        self.assertEqual(expected, signature.decode("ascii"))
        payload: Snapshot = json.loads(raw.decode("utf-8"))
        self.assertEqual({"version", "epoch", "users", "revoked"}, set(payload))
        self.assertEqual(1, payload["version"])
        self.assertEqual(self.marker.read_text(), payload["epoch"])
        self.assertEqual(0o644, stat.S_IMODE(self.snapshot.stat().st_mode))
        return payload

    def test_includes_only_names_permissions_and_active_revocations(self) -> None:
        self.assertEqual({}, self.read_snapshot()["users"])
        owner = self.account(first=True)
        member = self.account("speaker")
        owner_id = self.client.get("/me", headers=owner).json()["id"]
        member_id = self.client.get("/me", headers=member).json()["id"]
        self.assertEqual(
            {
                owner_id: {
                    "display_name": "owner",
                    "permissions": [
                        {"name": "identity.groups.manage", "edition_id": "*"}
                    ],
                },
                member_id: {"display_name": "speaker", "permissions": []},
            },
            self.read_snapshot()["users"],
        )
        with self.store.transaction(access_change=True) as db:
            db.execute(
                "UPDATE users SET display_name='Спикер' WHERE id=%s", (member_id,)
            )
            db.execute(
                "INSERT INTO revoked_tokens VALUES (%s, %s)",
                ("e" * 64, int(time.time()) - 1),
            )
        self.assertEqual([], self.read_snapshot()["revoked"])
        group = self.client.post(
            "/admin/groups",
            headers=owner,
            json={
                "group_name": "team",
                "edition_id": "edition-1",
                "permissions": ["proposal.submit"],
            },
        ).json()
        url = "/admin/groups/" + group["id"] + "/members"
        self.assertEqual(
            201,
            self.client.post(
                url, headers=owner, json={"email": "speaker@example.org"}
            ).status_code,
        )
        self.assertEqual(
            {
                "display_name": "Спикер",
                "permissions": [{"name": "proposal.submit", "edition_id": "edition-1"}],
            },
            self.read_snapshot()["users"][member_id],
        )
        self.assertEqual(
            200, self.client.delete(url + "/" + member_id, headers=owner).status_code
        )
        self.assertEqual([], self.read_snapshot()["users"][member_id]["permissions"])
        claims = jwt.decode(
            member["Authorization"].split()[1],
            self.settings.jwt_secret,
            algorithms=["HS256"],
        )
        digest = hashlib.sha256(("session:" + claims["jti"]).encode()).hexdigest()
        self.assertEqual(200, self.client.post("/logout", headers=member).status_code)
        self.assertEqual([digest], self.read_snapshot()["revoked"])

    def test_commit_failure_never_publishes_changes(self) -> None:
        previous = self.read_snapshot()["epoch"]
        original = self.snapshot.read_bytes()
        with self.assertRaises(psycopg.errors.UniqueViolation):
            with self.store.transaction(access_change=True) as db:
                db.execute(
                    "INSERT INTO users (id,email,display_name,password_hash) VALUES ('u1','u1@example.org','uncommitted','unused')"
                )
                # A deferred constraint fails on COMMIT, after the marker is rotated.
                db.execute(
                    "CREATE TEMP TABLE pending (value integer UNIQUE DEFERRABLE INITIALLY DEFERRED)"
                )
                db.execute("INSERT INTO pending VALUES (1), (1)")
        self.assertNotEqual(previous, self.marker.read_text())
        self.assertEqual(original, self.snapshot.read_bytes())
        self.store.initialize()
        self.assertEqual({}, self.read_snapshot()["users"])

    def test_snapshot_failure_after_commit_preserves_logout_and_invalidates_old_data(
        self,
    ) -> None:
        admin = self.account(first=True)
        previous = self.read_snapshot()["epoch"]
        original = self.snapshot.read_bytes()
        with (
            self.assertLogs("uvicorn.error", "ERROR") as logs,
            patch(
                "identity.database.os.fsync",
                side_effect=[None, OSError("private-error-detail")],
            ),
        ):
            logout = self.client.post("/logout", headers=admin)
        self.assertEqual(200, logout.status_code)
        self.assertNotIn("private-error-detail", "".join(logs.output))
        self.assertIn("identity_snapshot_write_failed", "".join(logs.output))
        self.assertEqual(401, self.client.get("/me", headers=admin).status_code)
        self.assertNotEqual(previous, self.marker.read_text())
        self.assertEqual(original, self.snapshot.read_bytes())
        self.assertCountEqual(
            [self.snapshot, self.marker], list(self.marker.parent.iterdir())
        )
        self.store.initialize()
        self.assertEqual(1, len(self.read_snapshot()["revoked"]))
