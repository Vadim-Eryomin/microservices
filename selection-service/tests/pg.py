"""Fresh PostgreSQL namespace per test. Database URL is mandatory to avoid production writes."""

import atexit
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo


def _drop_schema(url: str, schema: str) -> None:
    with psycopg.connect(url, autocommit=True) as db:
        for name in (schema + "_adapters", schema):
            db.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name))
            )


def test_dsn() -> str:
    """Return a DSN that remains valid when a test closes and reopens its store."""
    url = os.environ.get("CFP_TEST_DATABASE_URL")
    if not url:
        raise RuntimeError(
            "Set CFP_TEST_DATABASE_URL to an isolated PostgreSQL test database"
        )
    schema = "cfp_test_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    atexit.register(_drop_schema, url, schema)
    return make_conninfo(url, options=f"-c search_path={schema}")
