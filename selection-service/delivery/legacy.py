"""Import stopped provider files and recover acknowledgements predating demo tables."""

import logging
from contextlib import closing
from pathlib import Path

from psycopg import sql

from cfp import Store

from .adapters import DemoProviders, init_provider_schema
from .contracts import CONFIRMED, INVALID, _envelope, _validated

LOG = logging.getLogger(__name__)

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
        source.execute("PRAGMA trusted_schema=OFF")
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


def restore_legacy_confirmations(s: Store, demo: DemoProviders) -> None:
    # The original demo recorded acknowledgements in outbox, without
    # storing a Program table. Only restore proven, still occupied slots.
    for row in s.all(
        """SELECT o.* FROM outbox o JOIN active_acceptances a
        ON a.proposal_id=cfp_safe_json(o.payload)->>'proposal_id'
        WHERE o.kind=%s AND o.delivered_at IS NOT NULL AND o.published_at IS NULL
          AND a.status IN ('confirmed','releasing_slot')
          AND NOT EXISTS (SELECT 1 FROM program_slot_releases r
                          WHERE r.proposal_id=a.proposal_id)
          AND NOT EXISTS (
            SELECT 1 FROM active_acceptances b JOIN outbox prior
              ON b.proposal_id=cfp_safe_json(prior.payload)->>'proposal_id'
            WHERE b.round_id=a.round_id AND b.speaker_id=a.speaker_id
              AND b.proposal_id<>a.proposal_id AND b.status IN ('confirmed','releasing_slot')
              AND prior.kind=%s AND prior.delivered_at IS NOT NULL)""",
        (CONFIRMED, CONFIRMED),
    ):
        try:
            event = _envelope(s, row)
            _validated(event)
        except INVALID:
            LOG.warning("Cannot restore historical confirmation %s", row["id"])
            continue
        if event["payload"].get("legacy"):
            demo.restore_confirmed(event)
