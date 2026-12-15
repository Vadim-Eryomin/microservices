"""Offline one-way import of a stopped Selection shard into empty PostgreSQL tables."""

from __future__ import annotations

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import sql

from cfp import Store
from delivery import import_demo_database, init_delivery_schema
from domain_schema import legacy

# Foreign key order, including optional tables introduced after the first release.
_TABLES = (
    "rounds",
    "proposals",
    "versions",
    "assignments",
    "conflicts",
    "reviews",
    "messages",
    "decisions",
    "decision_reviews",
    "accepted_slots",
    "acceptance_resolutions",
    "commands",
    "outbox",
    "notifications",
    "program_slot_releases",
    "organizer_notifications",
    "sagas",
    "saga_steps",
    "delivery_inbox",
    "reviewer_notifications",
    "dead_letters",
    "delivery_sources",
)


def _tables(db: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _copy_table(store: Store, source: sqlite3.Connection, table: str) -> None:
    # SQL identifiers on the source come exclusively from the allowlist above.
    rows = source.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
    columns = [field[0] for field in rows.description]
    fields = sql.SQL(",").join(map(sql.Identifier, columns))
    with store.db.cursor() as cursor:
        if table == "delivery_sources":
            # The outbox trigger already captured the current payload. Preserve
            # the original copy for recovery of damaged, undelivered events.
            cursor.executemany(
                sql.SQL("""INSERT INTO delivery_sources ({}) VALUES ({})
                        ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,
                        payload=excluded.payload,created_at=excluded.created_at""").format(
                    fields, sql.SQL(",").join(sql.Placeholder() for _ in columns)
                ),
                (tuple(row) for row in rows),
            )
            return
        with cursor.copy(
            sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier(table), fields)
        ) as sink:
            for row in rows:
                sink.write_row(tuple(row))


def _restore(source: sqlite3.Connection, store: Store, adapters: Path) -> None:
    available = _tables(source)
    with closing(store.db), store.atomic():
        init_delivery_schema(store)
        for table in _TABLES:
            if store.get(
                sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))
            ):
                raise ValueError("Selection destination must be empty")
        for table in _TABLES:
            if table in available:
                _copy_table(store, source, table)
        # Preserve step ids. The other sequences are assigned in SQLite row order.
        next_id = store.one("SELECT coalesce(max(id),0)+1 FROM saga_steps")[0]
        store.db.execute(
            sql.SQL("ALTER SEQUENCE saga_steps_id_seq RESTART WITH {}").format(
                sql.Literal(next_id)
            )
        )
        if adapters.exists():
            import_demo_database(store, adapters)


def import_database(source_path: Path, target_dsn: str) -> None:
    """Migrate the source snapshot and its demo providers without changing either file."""
    path = source_path.resolve(strict=True)
    uri = path.as_uri() + "?mode=ro"
    # Empty filename requests a private temporary SQLite file. Its size may be
    # large on installations which retained full command response histories.
    with closing(sqlite3.connect("")) as snapshot:
        with closing(sqlite3.connect(uri, uri=True)) as source:
            source.backup(snapshot)
        tables = _tables(snapshot)
        if not {"rounds", "proposals", "versions"} <= tables or tables - set(_TABLES):
            raise ValueError("Unsupported Selection snapshot")
        snapshot.row_factory = sqlite3.Row
        snapshot.execute("PRAGMA trusted_schema = OFF")
        legacy.initialize(snapshot)
        _restore(snapshot, Store(target_dsn), Path(str(path) + ".adapters.sqlite3"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--shard", type=int, choices=(0, 1), required=True)
    args = parser.parse_args()
    variable = "DATABASE_URL" if args.shard == 0 else "SHARD_1_URL"
    dsn = os.getenv(variable)
    if not dsn:
        parser.error(f"Configure {variable} before importing")
    try:
        import_database(args.source, dsn)
    except (OSError, sqlite3.Error, psycopg.Error, ValueError, RuntimeError) as error:
        # Never echo a connection string, source row or provider payload.
        parser.exit(
            1,
            f"Import failed ({type(error).__name__}). Check the source, schema and empty destination.\n",
        )
    print(f"Imported Selection shard {args.shard}")


if __name__ == "__main__":
    main()
