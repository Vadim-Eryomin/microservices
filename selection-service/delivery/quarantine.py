"""Redacted dead-letter records and idempotent publication to the DLQ."""

import hashlib
import json
import logging
import uuid

from jsonschema import FormatChecker

from cfp import Store, now

from .contracts import DEAD_LETTER, Event
from .kafka import KafkaBus
from .retry import retry_at

LOG = logging.getLogger(__name__)


def quarantine(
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
                "UPDATE outbox SET dead_lettered_at=%s,last_error=%s WHERE id=%s AND delivered_at IS NULL",
                (now(), reason, event_id),
            )
    if inserted.rowcount:
        LOG.warning("Rejected %s event (%s), failure_id=%s", source, reason, uid)


def publish_dead_letters(
    s: Store, bus: KafkaBus | None, inflight: set[str], cutoff: str, limit: int
) -> None:
    rows = s.all(
        """SELECT * FROM dead_letters WHERE published_at IS NULL
        AND (next_attempt_at IS NULL OR next_attempt_at<=%s) ORDER BY seq LIMIT %s""",
        (cutoff, limit),
    )
    for row in rows:
        uid = row["failure_id"]
        if uid in inflight:
            continue

        def ack(
            ok: bool, failure_id: str = uid, attempts: int = row["attempts"]
        ) -> None:
            inflight.discard(failure_id)
            if not ok:
                LOG.warning(
                    "Kafka dead letter delivery failed for failure_id=%s",
                    failure_id,
                )
            with s.atomic():
                s.db.execute(
                    """UPDATE dead_letters SET attempts=attempts+1,published_at=%s,
                    next_attempt_at=%s WHERE failure_id=%s AND published_at IS NULL""",
                    (
                        now() if ok else None,
                        None if ok else retry_at(attempts, now()),
                        failure_id,
                    ),
                )

        if bus:
            inflight.add(uid)
            bus.send(uid.encode(), row["message"].encode(), ack, dead_letter=True)
        else:
            ack(True)
