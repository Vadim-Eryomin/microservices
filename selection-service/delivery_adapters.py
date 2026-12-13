"""Durable demo providers. Each shard has a separate provider database."""

from __future__ import annotations

import os
import sqlite3

from cfp import now

CONFIRMED = "speaker.participation_confirmed"
DECLINED = "speaker.declined_after_confirmation"
RELEASED = "program.slot_released"
ROUTES = {
    CONFIRMED: ("program", "crm"),
    DECLINED: ("program", "crm"),
    RELEASED: ("crm", "organizer"),
}


def mail_message(decision: sqlite3.Row) -> dict:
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

    def __init__(self, path: str):
        filename = ":memory:" if path == ":memory:" else f"{path}.adapters.sqlite3"
        self.db = sqlite3.connect(filename, timeout=1.0, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS processed_events(
                consumer TEXT NOT NULL, event_id TEXT NOT NULL, proposal_id TEXT NOT NULL,
                kind TEXT NOT NULL, processed_at TEXT NOT NULL, PRIMARY KEY(consumer,event_id));
            CREATE TABLE IF NOT EXISTS program_talks(
                proposal_id TEXT PRIMARY KEY, edition_id TEXT NOT NULL, speaker_id TEXT NOT NULL,
                status TEXT NOT NULL, title TEXT, public_description TEXT,
                format TEXT, duration_minutes INTEGER, language TEXT);
            CREATE TABLE IF NOT EXISTS crm_participations(
                proposal_id TEXT PRIMARY KEY, edition_id TEXT NOT NULL, speaker_id TEXT NOT NULL,
                status TEXT NOT NULL, slot_released INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS sent_messages(
                decision_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, recipient_id TEXT NOT NULL,
                subject TEXT NOT NULL, body TEXT NOT NULL, sent_at TEXT NOT NULL);
        """)

    def close(self) -> None:
        self.db.close()

    def consume(self, consumer: str, event: dict) -> bool:
        payload = event["payload"]
        kind = event["kind"]
        with self.db:
            inserted = self.db.execute(
                """
                INSERT INTO processed_events VALUES(?,?,?,?,?)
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

    def _program(self, kind: str, data: dict) -> None:
        if kind == CONFIRMED:
            self.db.execute(
                """
                INSERT INTO program_talks VALUES(
                    :proposal_id,:edition_id,:speaker_id,'confirmed',:title,:public_description,
                    :format,:duration_minutes,:language)
                ON CONFLICT(proposal_id) DO NOTHING""",
                data,
            )
        elif kind == DECLINED:
            # A pre-migration confirmation may have no corresponding program row.
            self.db.execute(
                """
                INSERT INTO program_talks(proposal_id,edition_id,speaker_id,status)
                VALUES(:proposal_id,:edition_id,:speaker_id,'released')
                ON CONFLICT(proposal_id) DO UPDATE SET status='released'""",
                data,
            )
        else:
            raise ValueError("Unknown program event")

    def _crm(self, kind: str, data: dict) -> None:
        status = "confirmed" if kind == CONFIRMED else "declined_after_confirmation"
        self.db.execute(
            """
            INSERT INTO crm_participations VALUES(:proposal_id,:edition_id,:speaker_id,:status,:released)
            ON CONFLICT(proposal_id) DO UPDATE SET
                status=excluded.status, slot_released=MAX(slot_released,excluded.slot_released)
            WHERE excluded.status <> 'confirmed'""",
            {**data, "status": status, "released": int(kind == RELEASED)},
        )

    def send_mail(self, decision: sqlite3.Row) -> str:
        """Simulated mailbox addressed by Identity subject, idempotent by decision_id."""
        message = {**mail_message(decision), "sent_at": now()}
        with self.db:
            inserted = self.db.execute(
                """
                INSERT INTO sent_messages VALUES(
                    :decision_id,:proposal_id,:speaker_id,:subject,:body,:sent_at)
                ON CONFLICT(decision_id) DO NOTHING""",
                message,
            )
            if not inserted.rowcount:
                return self.db.execute(
                    "SELECT sent_at FROM sent_messages WHERE decision_id=?",
                    (decision["decision_id"],),
                ).fetchone()[0]
            if os.getenv("DEMO_EMAIL_FAIL") == "1":
                raise TimeoutError
        return message["sent_at"]
