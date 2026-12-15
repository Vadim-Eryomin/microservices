"""Validate Kafka envelopes and persist consumer receipts before committing offsets."""

import json

import psycopg

from cfp import CFP, Store, now

from .contracts import EVENT, INVALID, Event, _envelope, _key, _old_review, _targets
from .quarantine import quarantine


def receive_record(
    services: list[CFP],
    consumer: str,
    key: bytes | None,
    body: bytes,
    partition: int,
    offset: int,
) -> None:
    """Persist the receipt (or rejection) before Kafka can commit this offset."""
    default = services[0].s
    try:
        event: Event = json.loads(body.decode())
        if isinstance(event, dict) and _old_review(
            event.get("kind"), event.get("payload")
        ):
            event["payload"]["legacy"] = True
        EVENT.validate(event)
        expected_key = _key(event)
    except INVALID:
        quarantine(default, "invalid_event", body, None, partition, offset)
        return
    if consumer not in _targets(event):
        return
    event_id = event["event_id"]
    unavailable: psycopg.Error | None = None
    for service in services:
        s = service.s
        try:
            row = s.get("SELECT * FROM outbox WHERE id=%s", (event_id,))
        except psycopg.Error as error:
            # A different healthy shard can still own this event.
            unavailable = error
            continue
        if row:
            # The consumers share the process. A forged Kafka payload
            # cannot overwrite the originating proposal or advance its saga.
            try:
                matches = expected_key == key and _envelope(s, row) == event
            except INVALID:
                matches = False
            if not matches:
                quarantine(s, "event_mismatch", body, event_id, partition, offset)
            elif not row["delivered_at"] and not row["dead_lettered_at"]:
                enqueue(s, consumer, event_id)
            return
    if unavailable is not None:
        # Keep the offset pending until every potential owner has replied.
        raise unavailable
    quarantine(default, "unknown_event", body, event_id, partition, offset)


def enqueue(s: Store, name: str, event_id: str) -> None:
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
