"""One-way import of a legacy SQLite demo provider file, never used by workers."""

from contextlib import closing
from pathlib import Path

from psycopg import sql

from cfp import Store

from .adapters import init_provider_schema

_TABLES = {
    "processed_events": ("consumer", "event_id", "proposal_id", "kind", "processed_at"),
    "program_talks": (
        "proposal_id",
        "edition_id",
        "speaker_id",
        "status",
        "title",
        "public_description",
        "format",
        "duration_minutes",
        "language",
    ),
    "crm_participations": (
        "proposal_id",
        "edition_id",
        "speaker_id",
        "status",
        "slot_released",
    ),
    "sent_messages": (
        "decision_id",
        "proposal_id",
        "recipient_id",
        "subject",
        "body",
        "sent_at",
    ),
}


def import_demo_database(store: Store, source_path: Path) -> None:
    """Copy the complete provider snapshot in the caller's PostgreSQL transaction."""
    import sqlite3

    uri = source_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source, store.atomic():
        source.execute("BEGIN")
        schema = init_provider_schema(store.db)
        for table, columns in _TABLES.items():
            dest = sql.SQL("{}.{}").format(schema, sql.Identifier(table))
            if store.get(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(dest)):
                raise ValueError("Demo provider schema must be empty for import")
            fields = sql.SQL(",").join(map(sql.Identifier, columns))
            # Both identifiers and column lists are constants from the allowlist above.
            records = source.execute(f"SELECT {','.join(columns)} FROM {table}")
            with (
                store.db.cursor() as cursor,
                cursor.copy(
                    sql.SQL("COPY {} ({}) FROM STDIN").format(dest, fields)
                ) as copy,
            ):
                for record in records:
                    copy.write_row(record)
