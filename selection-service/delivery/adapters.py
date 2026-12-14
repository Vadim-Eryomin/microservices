"""Durable demo providers in a separate PostgreSQL schema per selection shard."""

from __future__ import annotations

import os

import psycopg
from psycopg import sql

from cfp import Row, connect, now

from .contracts import CONFIRMED, DECLINED, RELEASED, Event


def init_provider_schema(db: psycopg.Connection[Row]) -> sql.Identifier:
    current = db.execute("SELECT current_schema()").fetchone()
    if not current or not current[0]:
        raise RuntimeError("The selection schema must exist before provider setup")
    name = f"{current[0]}_adapters"
    if len(name.encode()) > 63:
        raise ValueError("The selection schema name is too long for a provider schema")
    schema = sql.Identifier(name)
    db.execute(
        sql.SQL("""
            CREATE SCHEMA IF NOT EXISTS {sch};
            CREATE TABLE IF NOT EXISTS {sch}.processed_events(
                consumer TEXT NOT NULL, event_id TEXT NOT NULL, proposal_id TEXT NOT NULL,
                kind TEXT NOT NULL, processed_at TEXT NOT NULL, PRIMARY KEY(consumer,event_id));
            CREATE TABLE IF NOT EXISTS {sch}.program_talks(
                proposal_id TEXT PRIMARY KEY, edition_id TEXT NOT NULL, speaker_id TEXT NOT NULL,
                status TEXT NOT NULL, title TEXT, public_description TEXT,
                format TEXT, duration_minutes INTEGER, language TEXT);
            CREATE TABLE IF NOT EXISTS {sch}.crm_participations(
                proposal_id TEXT PRIMARY KEY, edition_id TEXT NOT NULL, speaker_id TEXT NOT NULL,
                status TEXT NOT NULL, slot_released INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS {sch}.sent_messages(
                decision_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, recipient_id TEXT NOT NULL,
                subject TEXT NOT NULL, body TEXT NOT NULL, sent_at TEXT NOT NULL);
        """).format(sch=schema)
    )
    return schema


def mail_message(decision: Row) -> dict[str, str]:
    labels = {
        "accepted": "принят",
        "rejected": "отклонён",
        "revision_requested": "на доработке",
    }
    return {
        "decision_id": decision["decision_id"],
        "proposal_id": decision["proposal_id"],
        "speaker_id": decision["speaker_id"],
        "subject": f"Доклад {labels[decision['outcome']]}",
        "body": decision["speaker_feedback"],
    }


class DemoProviders:
    """The provider commit is independent of the CFP transaction."""

    def __init__(self, dsn: str) -> None:
        self.db = connect(dsn)
        try:
            with self.db.transaction():
                schema = init_provider_schema(self.db)
                self.db.execute(sql.SQL("SET search_path TO {}").format(schema))
        except BaseException:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def consume(self, consumer: str, event: Event) -> bool:
        payload = event["payload"]
        kind = event["kind"]
        with self.db.transaction():
            inserted = self.db.execute(
                """
                INSERT INTO processed_events VALUES(%s,%s,%s,%s,%s)
                ON CONFLICT(consumer,event_id) DO NOTHING""",
                (consumer, event["event_id"], payload["proposal_id"], kind, now()),
            )
            if not inserted.rowcount:
                return True
            if os.getenv(f"DEMO_{consumer.upper()}_FAIL") == "1":
                raise TimeoutError
            if consumer == "program":
                self._program(kind, payload)
            elif consumer == "crm":
                self._crm(kind, payload)
            else:
                raise ValueError("Unknown provider")
        return True

    def restore_confirmed(self, event: Event) -> None:
        """Import an acknowledged confirmation from the pre-adapter demo."""
        with self.db.transaction():
            for name in ("program", "crm"):
                inserted = self.db.execute(
                    """INSERT INTO processed_events VALUES(%s,%s,%s,%s,%s) ON CONFLICT(consumer,event_id) DO NOTHING""",
                    (
                        name,
                        event["event_id"],
                        event["payload"]["proposal_id"],
                        CONFIRMED,
                        now(),
                    ),
                )
                if inserted.rowcount:
                    if name == "program":
                        self._program(CONFIRMED, event["payload"])
                    else:
                        self._crm(CONFIRMED, event["payload"])

    def _program(self, kind: str, data: Event) -> None:
        if kind == CONFIRMED:
            self.db.execute(
                """
                INSERT INTO program_talks VALUES(
                    %(proposal_id)s,%(edition_id)s,%(speaker_id)s,'confirmed',%(title)s,%(public_description)s,
                    %(format)s,%(duration_minutes)s,%(language)s)
                ON CONFLICT(proposal_id) DO NOTHING""",
                data,
            )
        elif kind == DECLINED:
            changed = self.db.execute(
                """UPDATE program_talks SET status='released'
                WHERE proposal_id=%(proposal_id)s AND speaker_id=%(speaker_id)s
                AND edition_id=%(edition_id)s AND status='confirmed'""",
                data,
            )
            if not changed.rowcount:
                raise psycopg.IntegrityError("No matching occupied program slot")
        else:
            raise ValueError("Unknown program event")

    def _crm(self, kind: str, data: Event) -> None:
        if kind == CONFIRMED:
            self.db.execute(
                """INSERT INTO crm_participations VALUES(
                %(proposal_id)s,%(edition_id)s,%(speaker_id)s,'confirmed',0)
                ON CONFLICT(proposal_id) DO NOTHING""",
                data,
            )
            return
        if kind not in (DECLINED, RELEASED):
            raise ValueError("Unknown CRM event")
        changed = self.db.execute(
            """UPDATE crm_participations
            SET status='declined_after_confirmation', slot_released=%(released)s
            WHERE proposal_id=%(proposal_id)s AND edition_id=%(edition_id)s AND speaker_id=%(speaker_id)s
            AND status=%(previous)s AND slot_released=0""",
            {
                **data,
                "released": int(kind == RELEASED),
                "previous": "confirmed"
                if kind == DECLINED
                else "declined_after_confirmation",
            },
        )
        if not changed.rowcount:
            raise psycopg.IntegrityError("No matching CRM participation")

    def send_mail(self, decision: Row) -> str:
        """Simulated mailbox addressed by Identity subject, idempotent by decision_id."""
        message = {**mail_message(decision), "sent_at": now()}
        with self.db.transaction():
            inserted = self.db.execute(
                """
                INSERT INTO sent_messages VALUES(
                    %(decision_id)s,%(proposal_id)s,%(speaker_id)s,%(subject)s,%(body)s,%(sent_at)s)
                ON CONFLICT(decision_id) DO NOTHING""",
                message,
            )
            if not inserted.rowcount:
                row = self.db.execute(
                    "SELECT sent_at FROM sent_messages WHERE decision_id=%s",
                    (decision["decision_id"],),
                ).fetchone()
                if not row:
                    raise psycopg.IntegrityError("Missing idempotent mail receipt")
                return str(row["sent_at"])
            if os.getenv("DEMO_EMAIL_FAIL") == "1":
                raise TimeoutError
        return message["sent_at"]
