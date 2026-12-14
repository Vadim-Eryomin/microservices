"""Each suite gets a dedicated PostgreSQL schema, with no lookup in public."""

import os
import secrets
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar

import psycopg
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.sql import SQL, Identifier

from identity.app import create_app
from identity.database import Store
from identity.settings import Settings


@contextmanager
def isolated_dsn() -> Iterator[str]:
    dsn = os.getenv("CFP_TEST_DATABASE_URL")
    if not dsn:
        raise RuntimeError("Set CFP_TEST_DATABASE_URL to an isolated PostgreSQL server")
    name = "identity_test_" + secrets.token_hex(12)
    schema = Identifier(name)
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(SQL("CREATE SCHEMA {}").format(schema))
        try:
            yield make_conninfo(dsn, options=f"-csearch_path={name}")
        finally:
            admin.execute(SQL("DROP SCHEMA {} CASCADE").format(schema))


class IdentityCase(unittest.TestCase):
    settings: ClassVar[Settings]
    store: ClassVar[Store]
    client: ClassVar[TestClient]

    @classmethod
    def setUpClass(cls) -> None:
        dsn = cls.enterClassContext(isolated_dsn())
        directory = Path(cls.enterClassContext(TemporaryDirectory()))
        cls.settings = Settings(
            dsn, secrets.token_hex(32), secrets.token_hex(32), 30, directory / "epoch"
        )
        app = create_app(cls.settings)
        cls.store = app.state.store
        cls.client = cls.enterClassContext(TestClient(app))

    def setUp(self) -> None:
        with self.store.transaction(access_change=True) as db:
            db.execute(
                "TRUNCATE access_requests, memberships, groups, users, revoked_tokens"
            )

    def account(self, name: str = "owner", first: bool = False) -> dict[str, str]:
        body = {
            "display_name": name,
            "email": name + "@example.org",
            "password": secrets.token_urlsafe(30),
        }
        if first:
            body["bootstrap_token"] = self.settings.bootstrap_token
        response = self.client.post("/register", json=body)
        self.assertEqual(response.status_code, 201)
        return {"Authorization": "Bearer " + response.json()["access_token"]}
