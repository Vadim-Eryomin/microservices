"""Offline checks for a JWT after a cold start or cache eviction."""

import hashlib
import hmac
import json
import secrets
import time
from unittest.mock import patch

import httpx
import jwt
from fastapi import HTTPException

from tests.http_case import HTTPCase


class SnapshotTests(HTTPCase):
    def setUp(self) -> None:
        super().setUp()
        now = int(time.time())
        self.encoded = jwt.encode(
            {
                "iss": "conference-identity",
                "sub": "owner",
                "jti": "a-session",
                "iat": now,
                "exp": now + 300,
            },
            self.secret,
            algorithm="HS256",
        )
        self.headers = {"Authorization": "Bearer " + self.encoded}
        self.access = self.main.access
        assert self.access.marker is not None
        self.marker = self.access.marker
        self.snapshot = self.marker.with_name(self.marker.name + ".snapshot")
        self.outage = patch.object(
            self.access.client, "send", side_effect=httpx.ConnectError("offline")
        )
        self.outage.start()
        self.addCleanup(self.outage.stop)

    def write_snapshot(self, *revoked: str) -> None:
        epoch = secrets.token_hex(32)
        self.marker.write_text(epoch)
        content = {
            "version": 1,
            "epoch": epoch,
            "revoked": list(revoked),
            "users": {
                "owner": {"display_name": "Спикер", "permissions": self.users["owner"]}
            },
        }
        raw = json.dumps(content).encode()
        digest = hmac.new(
            self.secret.encode(), b"selection:projection:v1:" + raw, "sha256"
        ).hexdigest()
        self.snapshot.write_bytes(digest.encode() + b"\n" + raw)

    def test_outage_and_marker_rotation(self) -> None:
        self.write_snapshot()
        for delta in (0, 32):
            with patch(
                "application.access.time.time", return_value=time.time() + delta
            ):
                response = self.client.get("/session", headers=self.headers)
                self.assertEqual(200, response.status_code)
                self.assertEqual(self.users["owner"], response.json()["permissions"])
        self.users["owner"] = []
        self.write_snapshot()
        self.assertEqual(
            [], self.client.get("/session", headers=self.headers).json()["permissions"]
        )
        self.write_snapshot(hashlib.sha256(b"session:a-session").hexdigest())
        self.assertEqual(
            401, self.client.get("/session", headers=self.headers).status_code
        )
        self.write_snapshot(hashlib.sha256(self.encoded.encode()).hexdigest())
        self.assertEqual(
            401, self.client.get("/session", headers=self.headers).status_code
        )

    def test_invalid_mac_or_stale_snapshot_must_fail_closed(self) -> None:
        self.write_snapshot()
        self.snapshot.write_bytes(self.snapshot.read_bytes() + b" ")
        self.assertEqual(
            503, self.client.get("/session", headers=self.headers).status_code
        )
        self.write_snapshot()
        self.marker.write_text(secrets.token_hex(32))
        self.assertEqual(
            503, self.client.get("/session", headers=self.headers).status_code
        )

    def test_duplicate_grants_do_not_change_idempotency_across_outages(self) -> None:
        self.write_snapshot()
        rights = self.users["owner"]
        online = {"id": "owner", "permissions": [*rights, rights[0]]}
        for first in (True, False):
            responses = []
            for connected in (first, not first):
                self.access.profiles.clear()
                with patch.object(
                    self.access,
                    "directory",
                    return_value=online,
                    side_effect=None if connected else HTTPException(503),
                ):
                    response = self.client.post(
                        f"/rounds/{self.rid}/proposals",
                        json={},
                        headers={**self.headers, "Idempotency-Key": f"order-{first}"},
                    )
                self.assertEqual(response.status_code, 201, response.text)
                responses.append(response.json())
            self.assertEqual(responses[0], responses[1])
        self.assertEqual(
            2, len(self.client.get("/proposals", headers=self.headers).json())
        )
