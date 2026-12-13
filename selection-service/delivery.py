"""Transactional outbox publisher, durable inboxes and independent mail queue."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from cfp import CFP, DomainError, Store, now
from delivery_adapters import CONFIRMED, DECLINED, ROUTES, DemoProviders
from delivery_https import GatewayError, HTTPSProviders
from delivery_kafka import KafkaBus

LOG = logging.getLogger(__name__)


def _validator(name: str) -> Draft202012Validator:
    path = Path(__file__).with_name("schemas") / f"{name}-v1.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


EVENT = _validator("event")
DEAD_LETTER = _validator("dead-letter")
INVALID = (ValidationError, ValueError, RecursionError)

# Only these exact shapes were emitted before the event contract was introduced.
LEGACY_FIELDS = {
    "talk.submitted": {"proposal_id", "version"},
    "talk.revision_approved": {"proposal_id", "version"},
    "talk.withdrawn": {"proposal_id"},
    "talk.decision_published": {"proposal_id", "decision_id", "outcome"},
    "speaker.confirmation_expired": {"proposal_id"},
    "speaker.declined": {"proposal_id"},
    CONFIRMED: {"proposal_id", "edition_id"},
    DECLINED: {"proposal_id"},
}


def _encode(data: dict) -> bytes:
    return json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def _key(event: dict) -> bytes:
    payload = event["payload"]
    return (payload.get("proposal_id") or payload["round_id"]).encode()


def _retry(attempts: int) -> str:
    delay = min(60, 2 ** min(attempts, 6))
    return (datetime.fromisoformat(now()) + timedelta(seconds=delay)).isoformat()


def _envelope(store: Store, row: sqlite3.Row) -> dict:
    payload = json.loads(row["payload"])
    # The original service emitted proposal IDs without edition or speaker.
    # Recover the public snapshot for those rows without rewriting history.
    if (
        isinstance(payload, dict)
        and isinstance(payload.get("proposal_id"), str)
        and payload.keys() == LEGACY_FIELDS.get(row["kind"])
    ):
        proposal = store.get(
            """SELECT p.speaker_id,p.approved_version,r.edition_id
            FROM proposals p JOIN rounds r ON p.round_id=r.id WHERE p.id=?""",
            (payload["proposal_id"],),
        )
        if proposal:
            payload["speaker_id"] = proposal["speaker_id"]
            payload.setdefault("edition_id", proposal["edition_id"])
            payload.setdefault("version", proposal["approved_version"])
            if isinstance(payload.get("decision_id"), str):
                decision = store.get(
                    "SELECT version FROM decisions WHERE id=? AND proposal_id=?",
                    (payload["decision_id"], payload["proposal_id"]),
                )
                if decision:
                    payload["version"] = decision["version"]
            if row["kind"] == CONFIRMED:
                snapshot = store.get(
                    """SELECT title,public_description,format,duration_minutes,language
                    FROM versions WHERE proposal_id=? AND version=?""",
                    (payload["proposal_id"], proposal["approved_version"]),
                )
                if snapshot:
                    payload.update(dict(snapshot), legacy=True)
    return {
        "schema_version": 1,
        "event_id": row["id"],
        "kind": row["kind"],
        "occurred_at": row["created_at"],
        "payload": payload,
    }


# Use insertion order even for identical timestamps. An event in backoff
# keeps subsequent events for that same proposal behind it, not other talks.
DUE = """
    SELECT * FROM outbox WHERE rowid IN (
        SELECT MIN(rowid) FROM outbox WHERE delivered_at IS NULL AND dead_lettered_at IS NULL
        GROUP BY CASE WHEN json_valid(payload)
            THEN COALESCE(json_extract(payload,'$.proposal_id'),json_extract(payload,'$.round_id'),id)
            ELSE id END)
    AND (next_attempt_at IS NULL OR next_attempt_at<=?)
    ORDER BY rowid LIMIT ?
"""


class Delivery:
    """One worker per selection process, shared by every shard."""

    def __init__(
        self, services: list[CFP], *, prefix: str = "cfp", http_transport=None
    ):
        self.services = services
        self.providers = {}
        self.inflight = set()
        env = os.getenv("APP_ENV", "development")
        if env not in {"development", "production"}:
            raise RuntimeError("APP_ENV must be development or production")
        self.gateway = HTTPSProviders(http_transport) if env == "production" else None
        for service in services:
            s = service.s
            self.providers[s] = self.gateway or DemoProviders(s.path)
            with s.atomic():
                s.db.execute("""CREATE TABLE IF NOT EXISTS delivery_inbox(
                    event_id TEXT NOT NULL REFERENCES outbox(id), consumer TEXT NOT NULL,
                    received_at TEXT NOT NULL, completed_at TEXT,
                    PRIMARY KEY(event_id, consumer))""")
                s.db.execute("""CREATE TABLE IF NOT EXISTS dead_letters(
                    failure_id TEXT PRIMARY KEY, message TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT, published_at TEXT)""")
        servers = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "").strip()
        self.bus = KafkaBus(servers, prefix) if servers else None
        LOG.info(
            "CFP transport %s, %s providers on %d shard(s)",
            "Kafka" if self.bus else "local",
            "HTTPS" if self.gateway else "demo",
            len(services),
        )

    def close(self) -> None:
        if self.bus:
            self.bus.close()
        if self.gateway:
            self.gateway.close()
        else:
            for provider in self.providers.values():
                provider.close()

    def run_once(self, limit: int = 100) -> list[dict]:
        if self.bus:
            self.bus.poll(self.receive, limit)
        result = []
        cutoff = now()
        for service in self.services:
            s = service.s
            self._mail(s, cutoff, limit)
            remaining = limit
            while remaining > 0:
                rows = s.all(DUE, (cutoff, remaining))
                if not rows:
                    break
                for row in rows:
                    status = self._event(service, row)
                    result.append({"event_id": row["id"], "status": status})
                remaining -= len(rows)
                if self.bus or self.gateway:
                    break  # Async acknowledgements arrive in the next poll.
            self._publish_dead_letters(s, cutoff, limit)
        return result

    def _mail(self, s: Store, cutoff: str, limit: int) -> None:
        rows = s.all(
            """SELECT n.decision_id,n.attempts,d.proposal_id,d.outcome,d.speaker_feedback,p.speaker_id
            FROM notifications n JOIN decisions d ON d.id=n.decision_id
            JOIN proposals p ON p.id=d.proposal_id WHERE d.published_at IS NOT NULL
            AND n.status IN ('failed','pending') AND (n.next_attempt_at IS NULL OR n.next_attempt_at<=?)
            ORDER BY n.rowid LIMIT ?""",
            (cutoff, limit),
        )
        for row in rows:
            try:
                sent_at = self.providers[s].send_mail(row)
                if sent_at is None:
                    continue
            except (GatewayError, TimeoutError, sqlite3.Error) as error:
                LOG.warning("Mail delivery failed (%s)", type(error).__name__)
                values = (
                    "failed",
                    None,
                    "Почтовый сервис недоступен",
                    _retry(row["attempts"]),
                )
            else:
                values = ("sent", sent_at, None, None)
            with s.atomic():
                s.db.execute(
                    """UPDATE notifications SET attempts=attempts+1,status=?,sent_at=?,
                    last_error=?,next_attempt_at=? WHERE decision_id=? AND status<>'sent'""",
                    (*values, row["decision_id"]),
                )

    def _event(self, service: CFP, row: sqlite3.Row) -> str:
        s, event_id = service.s, row["id"]
        if event_id in self.inflight:
            return "pending"
        try:
            event = _envelope(s, row)
            EVENT.validate(event)
            body = _encode(event)
            if len(body) > 950_000:
                raise ValueError("Event exceeds broker size limit")
        except INVALID:
            self._quarantine(s, "invalid_event", row["payload"].encode(), event_id)
            return "dead_letter"

        if row["published_at"] is None:
            if self.bus:
                self.inflight.add(event_id)
                self.bus.send(_key(event), body, lambda ok: self._ack(s, event, ok))
                return "pending"
            for name in ROUTES.get(event["kind"], ()):
                self._enqueue(s, name, event_id)
            self._ack(s, event, True)
            if event["kind"] not in ROUTES:
                return "delivered"
        return self._dispatch(service, row, event)

    def _ack(self, s: Store, event: dict, success: bool) -> None:
        event_id = event["event_id"]
        self.inflight.discard(event_id)
        if not success:
            self._failed(s, event_id, "Kafka")
            return
        delivered = None if event["kind"] in ROUTES else now()
        with s.atomic():
            s.db.execute(
                """UPDATE outbox SET published_at=?,delivered_at=?,attempts=attempts+1,
                last_error=NULL,next_attempt_at=NULL WHERE id=? AND delivered_at IS NULL""",
                (now(), delivered, event_id),
            )

    @staticmethod
    def _failed(s: Store, event_id: str, component: str) -> None:
        LOG.warning("%s delivery failed for event %s", component, event_id)
        with s.atomic():
            attempts = s.get("SELECT attempts FROM outbox WHERE id=?", (event_id,))[0]
            s.db.execute(
                """UPDATE outbox SET attempts=attempts+1,last_error=?,next_attempt_at=?
                WHERE id=? AND delivered_at IS NULL""",
                (f"{component} unavailable", _retry(attempts), event_id),
            )

    def receive(
        self, consumer: str, key: bytes | None, body: bytes, partition: int, offset: int
    ) -> None:
        """Persist the receipt (or rejection) before Kafka can commit this offset."""
        default = self.services[0].s
        try:
            event = json.loads(body.decode())
            EVENT.validate(event)
            expected_key = _key(event)
        except INVALID:
            self._quarantine(default, "invalid_event", body, None, partition, offset)
            return
        if consumer not in ROUTES.get(event["kind"], ()):
            return
        event_id = event["event_id"]
        for service in self.services:
            s = service.s
            row = s.get("SELECT * FROM outbox WHERE id=?", (event_id,))
            if row:
                # The consumers share the process. A forged Kafka payload
                # cannot overwrite the originating proposal or advance its saga.
                try:
                    matches = expected_key == key and _envelope(s, row) == event
                except INVALID:
                    matches = False
                if not matches:
                    self._quarantine(
                        s, "event_mismatch", body, event_id, partition, offset
                    )
                elif not row["delivered_at"] and not row["dead_lettered_at"]:
                    self._enqueue(s, consumer, event_id)
                return
        self._quarantine(default, "unknown_event", body, event_id, partition, offset)

    @staticmethod
    def _enqueue(s: Store, name: str, event_id: str) -> None:
        with s.atomic():
            inserted = s.db.execute(
                """INSERT INTO delivery_inbox(event_id,consumer,received_at)
                VALUES(?,?,?) ON CONFLICT(event_id,consumer) DO NOTHING""",
                (event_id, name, now()),
            )
            if inserted.rowcount:
                s.db.execute(
                    "UPDATE outbox SET next_attempt_at=NULL WHERE id=? AND last_error IS NULL",
                    (event_id,),
                )

    def _dispatch(self, service: CFP, row: sqlite3.Row, event: dict) -> str:
        s, event_id = service.s, row["id"]
        targets = ROUTES[event["kind"]]
        receipts = s.all(
            "SELECT consumer FROM delivery_inbox WHERE event_id=? AND completed_at IS NULL",
            (event_id,),
        )
        failed = []
        waiting = False
        for receipt in receipts:
            name = receipt["consumer"]
            try:
                if name != "organizer" and not self.providers[s].consume(name, event):
                    waiting = True
                    continue
                with s.atomic():
                    pid, t = event["payload"]["proposal_id"], now()
                    if name == "program" and event["kind"] == DECLINED:
                        s.db.execute(
                            "INSERT OR IGNORE INTO program_slot_releases VALUES(?,?,?)",
                            (event_id, pid, t),
                        )
                    if name == "organizer":
                        s.db.execute(
                            "INSERT OR IGNORE INTO organizer_notifications VALUES(?,?,?)",
                            (event_id, pid, t),
                        )
                    s.db.execute(
                        "UPDATE delivery_inbox SET completed_at=? WHERE event_id=? AND consumer=?",
                        (t, event_id, name),
                    )
                    done = s.get(
                        """SELECT COUNT(*) FROM delivery_inbox
                        WHERE event_id=? AND completed_at IS NOT NULL""",
                        (event_id,),
                    )[0]
                    if done == len(targets):
                        s.db.execute(
                            """UPDATE outbox SET delivered_at=?,last_error=NULL,next_attempt_at=NULL
                            WHERE id=?""",
                            (t, event_id),
                        )
                        service.integration_completed(event["kind"], event["payload"])
                        return "delivered"
            except (GatewayError, TimeoutError, sqlite3.Error, DomainError) as error:
                LOG.warning("Inbox %s failed (%s)", name, type(error).__name__)
                failed.append(name)
        if failed:
            self._failed(s, event_id, ", ".join(failed))
        elif not waiting:
            # Missing receipt (e.g. retention elapsed while a consumer was offline).
            # Retry publication after a grace period, preserving the original ID.
            retry = (
                datetime.fromisoformat(row["published_at"]) + timedelta(seconds=60)
            ).isoformat()
            with s.atomic():
                s.db.execute(
                    """UPDATE outbox SET published_at=CASE WHEN ? <= ? THEN NULL ELSE published_at END,
                    next_attempt_at=?,last_error=NULL WHERE id=?""",
                    (retry, now(), retry, event_id),
                )
        return "pending"

    @staticmethod
    def _quarantine(
        s: Store,
        reason: str,
        body: bytes,
        event_id: str | None,
        partition: int | None = None,
        offset: int | None = None,
    ) -> None:
        source = "outbox" if partition is None else "consumer"
        digest = hashlib.sha256(body).hexdigest()
        identity = f"{source}/{event_id}/{partition}/{offset}/{digest}"
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, identity))
        message = {
            "schema_version": 1,
            "failure_id": uid,
            "source": source,
            "reason": reason,
            "occurred_at": now(),
            "sha256": digest,
        }
        if event_id and FormatChecker().conforms(event_id, "uuid"):
            message["event_id"] = event_id
        if partition is not None:
            message.update(partition=partition, offset=offset)
        DEAD_LETTER.validate(message)
        with s.atomic():
            inserted = s.db.execute(
                "INSERT OR IGNORE INTO dead_letters(failure_id,message) VALUES(?,?)",
                (uid, json.dumps(message)),
            )
            if source == "outbox":
                s.db.execute(
                    "UPDATE outbox SET dead_lettered_at=?,last_error=? WHERE id=?",
                    (now(), reason, event_id),
                )
        if inserted.rowcount:
            LOG.warning("Rejected %s event (%s), failure_id=%s", source, reason, uid)

    def _publish_dead_letters(self, s: Store, cutoff: str, limit: int) -> None:
        rows = s.all(
            """SELECT * FROM dead_letters WHERE published_at IS NULL
            AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY rowid LIMIT ?""",
            (cutoff, limit),
        )
        for row in rows:
            uid = row["failure_id"]
            if uid in self.inflight:
                continue

            def ack(ok: bool, failure_id=uid, attempts=row["attempts"]):
                self.inflight.discard(failure_id)
                if not ok:
                    LOG.warning(
                        "Kafka dead letter delivery failed for failure_id=%s",
                        failure_id,
                    )
                with s.atomic():
                    s.db.execute(
                        """UPDATE dead_letters SET attempts=attempts+1,published_at=?,
                        next_attempt_at=? WHERE failure_id=?""",
                        (
                            now() if ok else None,
                            None if ok else _retry(attempts),
                            failure_id,
                        ),
                    )

            if self.bus:
                self.inflight.add(uid)
                self.bus.send(
                    uid.encode(), row["message"].encode(), ack, dead_letter=True
                )
            else:
                ack(True)
