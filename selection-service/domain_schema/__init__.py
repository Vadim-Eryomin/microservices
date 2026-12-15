"""Ordered PostgreSQL migrations. The caller holds the shard-wide transaction lock."""

from __future__ import annotations

from typing import Any

from psycopg import Connection, sql

from .tables import SELECTION
from .workflow import WORKFLOW


def _initial(db: Connection[Any]) -> None:
    db.execute(SELECTION)
    db.execute(WORKFLOW)
    for table in (
        "rounds",
        "proposals",
        "assignments",
        "conflicts",
        "reviews",
        "decisions",
    ):
        db.execute(
            sql.SQL("""
            CREATE TRIGGER cfp_projection_changed AFTER INSERT OR UPDATE OR DELETE ON {}
            FOR EACH STATEMENT EXECUTE FUNCTION cfp_change_revision()
        """).format(sql.Identifier(table))
        )


def initialize(db: Connection[Any]) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS selection_migrations(
        version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
    migrations = (_initial,)
    applied = {row[0] for row in db.execute("SELECT version FROM selection_migrations")}
    if applied - set(range(1, len(migrations) + 1)):
        raise RuntimeError(
            "The selection database requires a newer application version"
        )
    for version, migration in enumerate(migrations, start=1):
        if version not in applied:
            migration(db)
            db.execute(
                "INSERT INTO selection_migrations(version) VALUES (%s)", (version,)
            )
