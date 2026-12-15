"""Offline upgrades retain user IDs, password hashes, groups and revoked sessions."""

import hashlib
import secrets
import sqlite3
import time
import unittest
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import jwt
import psycopg
from fastapi.testclient import TestClient
from identity_case import isolated_dsn

from identity.app import create_app
from identity.database import Store
from identity.import_legacy import MigrationError, import_accounts
from identity.security import ISSUER, password_hash
from identity.settings import Settings


class IdentityMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        dsn = self.enterContext(isolated_dsn())
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.source = directory / "старые данные.sqlite3"
        self.marker = directory / "epoch"
        self.settings = Settings(
            dsn, secrets.token_hex(32), secrets.token_hex(32), 30, self.marker
        )
        self.store = Store(dsn, self.marker)
        self.addCleanup(self.store.close)
        self.password = secrets.token_urlsafe(24)
        now = int(time.time())
        self.revoked = jwt.encode(
            {"iss": ISSUER, "sub": "u1", "iat": now, "exp": now + 1800},
            self.settings.jwt_secret,
            algorithm="HS256",
        )
        created = datetime.now(UTC).isoformat()
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript("""
                CREATE TABLE users(id, email, display_name, password_hash, created_at);
                CREATE TABLE groups(id, group_name, edition_id, permissions, created_by, created_at);
                CREATE TABLE memberships(group_id, user_id, added_by, created_at);
                CREATE TABLE revoked_tokens(digest, expires_at);
                CREATE TABLE access_requests(user_id, edition_id, created_at);
            """)
            db.execute(
                "INSERT INTO users VALUES('u1','member@example.org','Участник',?,?)",
                (password_hash(self.password), created),
            )
            db.execute(
                "INSERT INTO groups VALUES('g1', 'team', 'conf-a', ?, 'u1', ?)",
                ('["proposal.submit"]', created),
            )
            db.execute(
                "INSERT INTO memberships VALUES('g1', 'u1', 'u1', ?)", (created,)
            )
            db.execute(
                "INSERT INTO revoked_tokens VALUES(?, ?)",
                (hashlib.sha256(self.revoked.encode()).hexdigest(), now + 1800),
            )
            db.executemany(
                "INSERT INTO access_requests VALUES('u1', ?, ?)",
                [("conf-a", created), ("conf-b", created)],
            )
            db.commit()

    def test_import_preserves_login_memberships_and_revocations_and_repairs_queue(
        self,
    ) -> None:
        original = self.source.read_bytes()
        counts = import_accounts(self.source, self.store)
        self.assertEqual(1, counts["users"])
        self.assertEqual(2, counts["access_requests"])
        self.assertEqual(original, self.source.read_bytes())
        initial = self.marker.read_text()
        snapshot = self.marker.with_name(self.marker.name + ".snapshot")
        self.assertFalse(snapshot.exists())
        with self.assertRaises(MigrationError):
            import_accounts(self.source, self.store)
        self.assertEqual(initial, self.marker.read_text())

        with TestClient(create_app(self.settings)) as client:
            self.assertNotEqual(initial, self.marker.read_text())
            self.assertTrue(snapshot.is_file())
            self.assertEqual(
                401,
                client.get(
                    "/me", headers={"Authorization": "Bearer " + self.revoked}
                ).status_code,
            )
            login = client.post(
                "/login",
                json={"email": "member@example.org", "password": self.password},
            )
            self.assertEqual(200, login.status_code)
            headers = {"Authorization": "Bearer " + login.json()["access_token"]}
            profile = client.get("/me", headers=headers).json()
            self.assertEqual("u1", profile["id"])
            self.assertEqual("Участник", profile["display_name"])
            self.assertEqual("g1", profile["groups"][0]["id"])
            self.assertEqual("proposal.submit", profile["permissions"][0]["name"])
            self.assertEqual(
                ["conf-b"], client.get("/access-requests", headers=headers).json()
            )

    def test_bad_membership_rolls_back_whole_import(self) -> None:
        self.store.initialize()
        previous = self.marker.read_text()
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("UPDATE memberships SET user_id='missing'")
            db.commit()
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            import_accounts(self.source, self.store)
        self.assertEqual(previous, self.marker.read_text())
        with self.store.transaction() as connection:
            self.assertIsNone(connection.execute("SELECT id FROM users").fetchone())
            self.assertIsNone(connection.execute("SELECT id FROM groups").fetchone())

    def test_modified_migration_blocks_restart(self) -> None:
        self.store.initialize()
        with self.store.transaction(write=True) as db:
            db.execute("UPDATE identity_migrations SET sha256='invalid'")
        with self.assertRaisesRegex(RuntimeError, "Changed Identity migration"):
            self.store.initialize()
