"""Transactional outbox publisher, durable inboxes and independent mail queue."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timedelta

import httpx
import psycopg
from jsonschema import FormatChecker

from cfp import CFP, DomainError, Row, Store, now

from .adapters import DemoProviders
from .contracts import (
    CONFIRMED,
    DEAD_LETTER,
    DECLINED,
    EVENT,
    INVALID,
    RELEASED,
    Event,
    _envelope,
    _key,
    _old_review,
    _targets,
    _validated,
)
from .https import GatewayError, HTTPSProviders
from .kafka import KafkaBus
from .storage import DUE, init_delivery_schema

LOG = logging.getLogger(__name__)


def _retry(attempts: int) -> str:
    delay = min(60, 2 ** min(attempts, 6))
    return (datetime.fromisoformat(now()) + timedelta(seconds=delay)).isoformat()


class Delivery:
    """One worker per selection process, shared by every shard."""

    def __init__(
        self,
        services: list[CFP],
        *,
        prefix: str = "cfp",
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.services = services
        self.providers: dict[Store, DemoProviders | HTTPSProviders] = {}
        self.inflight: set[str] = set()
        env = os.getenv("APP_ENV", "development")
        if env not in {"development", "production"}:
            raise RuntimeError("APP_ENV must be development or production")
        self.gateway = HTTPSProviders(http_transport) if env == "production" else None
        for service in services:
            s = service.s
            init_delivery_schema(s)
            if self.gateway:
                self.providers[s] = self.gateway
            else:
                demo = DemoProviders(s.path)
                self.providers[s] = demo
                self._import_legacy_confirmations(s, demo)
        servers = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "").strip()
        self.bus = KafkaBus(servers, prefix) if servers else None
        LOG.info(
            "CFP transport %s, %s providers on %d shard(s)",
            "Kafka" if self.bus else "local",
            "HTTPS" if self.gateway else "demo",
            len(services),
        )

    @staticmethod
    def _import_legacy_confirmations(s: Store, demo: DemoProviders) -> None:
        # The original demo recorded acknowledgements in outbox, without
        # storing a Program table. Only restore proven, still occupied slots.
        for row in s.all(
            """SELECT o.* FROM outbox o JOIN active_acceptances a
            ON a.proposal_id=cfp_safe_json(o.payload)->>'proposal_id'
            WHERE o.kind=%s AND o.delivered_at IS NOT NULL AND o.published_at IS NULL
              AND a.status IN ('confirmed','releasing_slot')
              AND NOT EXISTS (SELECT 1 FROM program_slot_releases r
                              WHERE r.proposal_id=a.proposal_id)
              AND NOT EXISTS (SELECT 1 FROM active_acceptances b
                WHERE b.round_id=a.round_id AND b.speaker_id=a.speaker_id
                AND b.proposal_id<>a.proposal_id AND b.status IN ('confirmed','releasing_slot'))""",
            (CONFIRMED,),
        ):
            try:
                event = _envelope(s, row)
                _validated(event)
            except INVALID:
                LOG.warning("Cannot restore historical confirmation %s", row["id"])
                continue
            if event["payload"].get("legacy"):
                demo.restore_confirmed(event)

    def close(self) -> None:
        if self.bus:
            self.bus.close()
        if self.gateway:
            self.gateway.close()
        else:
            for provider in self.providers.values():
                provider.close()

    def run_once(self, limit: int = 100) -> list[dict[str, str]]:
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
            AND n.status IN ('failed','pending') AND (n.next_attempt_at IS NULL OR n.next_attempt_at<=%s)
            ORDER BY n.seq LIMIT %s""",
            (cutoff, limit),
        )
        for row in rows:
            values: tuple[str, str | None, str | None, str | None]
            try:
                sent_at = self.providers[s].send_mail(row)
                if sent_at is None:
                    continue
            except (GatewayError, TimeoutError, psycopg.Error) as error:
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
                    """UPDATE notifications SET attempts=attempts+1,status=%s,sent_at=%s,
                    last_error=%s,next_attempt_at=%s WHERE decision_id=%s AND status<>'sent'""",
                    (*values, row["decision_id"]),
                )

    def _event(self, service: CFP, row: Row) -> str:
        s, event_id = service.s, row["id"]
        if event_id in self.inflight:
            return "pending"
        try:
            if row["altered"]:
                raise ValueError("Outbox no longer matches the original event")
            event = _envelope(s, row)
            body = _validated(event)
        except INVALID:
            self._quarantine(s, "invalid_event", row["payload"].encode(), event_id)
            return "dead_letter"

        if row["published_at"] is None:
            if self.bus:
                self.inflight.add(event_id)
                self.bus.send(_key(event), body, lambda ok: self._ack(s, event, ok))
                return "pending"
            for name in _targets(event):
                self._enqueue(s, name, event_id)
            self._ack(s, event, True)
            if not _targets(event):
                return "delivered"
        return self._dispatch(service, row, event)

    def _ack(self, s: Store, event: Event, success: bool) -> None:
        event_id = event["event_id"]
        self.inflight.discard(event_id)
        if not success:
            self._failed(s, event_id, "Kafka")
            return
        delivered = None if _targets(event) else now()
        with s.atomic():
            s.db.execute(
                """UPDATE outbox SET published_at=%s,delivered_at=%s,attempts=attempts+1,
                last_error=NULL,next_attempt_at=NULL WHERE id=%s AND delivered_at IS NULL""",
                (now(), delivered, event_id),
            )

    @staticmethod
    def _failed(s: Store, event_id: str, component: str) -> None:
        LOG.warning("%s delivery failed for event %s", component, event_id)
        with s.atomic():
            record = s.get("SELECT attempts FROM outbox WHERE id=%s", (event_id,))
            if record is None:
                raise RuntimeError("Missing outbox record during delivery")
            attempts = record["attempts"]
            s.db.execute(
                """UPDATE outbox SET attempts=attempts+1,last_error=%s,next_attempt_at=%s
                WHERE id=%s AND delivered_at IS NULL""",
                (f"{component} unavailable", _retry(attempts), event_id),
            )

    def receive(
        self, consumer: str, key: bytes | None, body: bytes, partition: int, offset: int
    ) -> None:
        """Persist the receipt (or rejection) before Kafka can commit this offset."""
        default = self.services[0].s
        try:
            event: Event = json.loads(body.decode())
            if isinstance(event, dict) and _old_review(
                event.get("kind"), event.get("payload")
            ):
                event["payload"]["legacy"] = True
            EVENT.validate(event)
            expected_key = _key(event)
        except INVALID:
            self._quarantine(default, "invalid_event", body, None, partition, offset)
            return
        if consumer not in _targets(event):
            return
        event_id = event["event_id"]
        for service in self.services:
            s = service.s
            row = s.get("SELECT * FROM outbox WHERE id=%s", (event_id,))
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
                VALUES(%s,%s,%s) ON CONFLICT(event_id,consumer) DO NOTHING""",
                (event_id, name, now()),
            )
            if inserted.rowcount:
                s.db.execute(
                    "UPDATE outbox SET next_attempt_at=NULL WHERE id=%s AND last_error IS NULL",
                    (event_id,),
                )

    def _dispatch(self, service: CFP, row: Row, event: Event) -> str:
        s, event_id = service.s, row["id"]
        targets = _targets(event)
        receipts = s.all(
            "SELECT consumer FROM delivery_inbox WHERE event_id=%s AND completed_at IS NULL",
            (event_id,),
        )
        failed = []
        waiting = False
        for receipt in receipts:
            name = receipt["consumer"]
            try:
                if name in ("program", "crm") and not self.providers[s].consume(
                    name, event
                ):
                    waiting = True
                    continue
                with s.atomic():
                    pid, t = event["payload"]["proposal_id"], now()
                    if name == "program" and event["kind"] == DECLINED:
                        s.db.execute(
                            "INSERT INTO program_slot_releases(event_id,proposal_id,released_at) VALUES(%s,%s,%s) ON CONFLICT(event_id) DO NOTHING",
                            (event_id, pid, t),
                        )
                    if name == "reviewer":
                        payload = event["payload"]
                        s.db.execute(
                            """INSERT INTO reviewer_notifications
                            (event_id,proposal_id,reviewer_id,version,assigned_at,created_at)
                            SELECT %s,proposal_id,reviewer_id,%s,assigned_at,%s
                            FROM assignments WHERE proposal_id=%s AND reviewer_id=%s
                            AND assigned_at=%s AND status='assigned'
                            ON CONFLICT(event_id) DO NOTHING""",
                            (
                                event_id,
                                payload["version"],
                                t,
                                pid,
                                payload["reviewer_id"],
                                payload["assigned_at"],
                            ),
                        )
                    if name == "organizer":
                        s.db.execute(
                            "INSERT INTO organizer_notifications(event_id,proposal_id,created_at) VALUES(%s,%s,%s) ON CONFLICT(event_id) DO NOTHING",
                            (event_id, pid, t),
                        )
                    s.db.execute(
                        "UPDATE delivery_inbox SET completed_at=%s WHERE event_id=%s AND consumer=%s",
                        (t, event_id, name),
                    )
                    done = s.get(
                        """SELECT COUNT(*) FROM delivery_inbox
                        WHERE event_id=%s AND completed_at IS NOT NULL""",
                        (event_id,),
                    )
                    if done and done[0] == len(targets):
                        s.db.execute(
                            """UPDATE outbox SET delivered_at=%s,last_error=NULL,next_attempt_at=NULL
                            WHERE id=%s""",
                            (t, event_id),
                        )
                        if event["kind"] in (CONFIRMED, DECLINED, RELEASED):
                            service.integration_completed(
                                event["kind"], event["payload"]
                            )
                        return "delivered"
            except (GatewayError, TimeoutError, psycopg.Error, DomainError) as error:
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
                    """UPDATE outbox SET published_at=CASE WHEN %s <= %s THEN NULL ELSE published_at END,
                    next_attempt_at=%s,last_error=NULL WHERE id=%s""",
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
        message: Event = {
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
                "INSERT INTO dead_letters(failure_id,message) VALUES(%s,%s) ON CONFLICT(failure_id) DO NOTHING",
                (uid, json.dumps(message)),
            )
            if source == "outbox":
                s.db.execute(
                    "UPDATE outbox SET dead_lettered_at=%s,last_error=%s WHERE id=%s",
                    (now(), reason, event_id),
                )
        if inserted.rowcount:
            LOG.warning("Rejected %s event (%s), failure_id=%s", source, reason, uid)

    def _publish_dead_letters(self, s: Store, cutoff: str, limit: int) -> None:
        rows = s.all(
            """SELECT * FROM dead_letters WHERE published_at IS NULL
            AND (next_attempt_at IS NULL OR next_attempt_at<=%s) ORDER BY seq LIMIT %s""",
            (cutoff, limit),
        )
        for row in rows:
            uid = row["failure_id"]
            if uid in self.inflight:
                continue

            def ack(
                ok: bool, failure_id: str = uid, attempts: int = row["attempts"]
            ) -> None:
                self.inflight.discard(failure_id)
                if not ok:
                    LOG.warning(
                        "Kafka dead letter delivery failed for failure_id=%s",
                        failure_id,
                    )
                with s.atomic():
                    s.db.execute(
                        """UPDATE dead_letters SET attempts=attempts+1,published_at=%s,
                        next_attempt_at=%s WHERE failure_id=%s""",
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
