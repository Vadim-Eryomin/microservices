"""Apply assigned recipients and acknowledge each local effect in its shard."""

import logging

import psycopg

from cfp import CFP, DomainError, Row, Store, now

from .adapters import DemoProviders
from .contracts import CONFIRMED, DECLINED, RELEASED, Event, _targets
from .https import GatewayError, HTTPSProviders
from .retry import await_missing_receipt, delivery_failed

LOG = logging.getLogger(__name__)


def _local_effect(s: Store, name: str, event: Event, timestamp: str) -> None:
    payload = event["payload"]
    pid, event_id = payload["proposal_id"], event["event_id"]
    if name == "program" and event["kind"] == DECLINED:
        s.db.execute(
            """INSERT INTO program_slot_releases(event_id,proposal_id,released_at)
               VALUES(%s,%s,%s) ON CONFLICT(event_id) DO NOTHING""",
            (event_id, pid, timestamp),
        )
    elif name == "reviewer":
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
                timestamp,
                pid,
                payload["reviewer_id"],
                payload["assigned_at"],
            ),
        )
    elif name == "organizer":
        s.db.execute(
            """INSERT INTO organizer_notifications(event_id,proposal_id,created_at)
               VALUES(%s,%s,%s) ON CONFLICT(event_id) DO NOTHING""",
            (event_id, pid, timestamp),
        )


def _complete(service: CFP, event: Event, timestamp: str) -> bool:
    """Only the transaction completing the last required receipt advances the saga."""
    recipients = list(_targets(event))
    result = service.s.db.execute(
        """UPDATE outbox SET delivered_at=%s,last_error=NULL,next_attempt_at=NULL
           WHERE id=%s AND delivered_at IS NULL AND dead_lettered_at IS NULL
             AND (SELECT count(*) FROM delivery_inbox
                  WHERE event_id=outbox.id AND consumer=ANY(%s)
                    AND completed_at IS NOT NULL)=%s""",
        (timestamp, event["event_id"], recipients, len(recipients)),
    )
    if not result.rowcount:
        return False
    if event["kind"] in (CONFIRMED, DECLINED, RELEASED):
        service.integration_completed(event["kind"], event["payload"])
    return True


def _acknowledge(service: CFP, name: str, event: Event) -> bool:
    s = service.s
    with s.atomic():
        timestamp = now()
        updated = s.db.execute(
            """UPDATE delivery_inbox SET completed_at=%s
               WHERE event_id=%s AND consumer=%s AND completed_at IS NULL""",
            (timestamp, event["event_id"], name),
        )
        if updated.rowcount:
            _local_effect(s, name, event, timestamp)
        return _complete(service, event, timestamp)


def dispatch(
    service: CFP,
    provider: DemoProviders | HTTPSProviders,
    row: Row,
    event: Event,
    cutoff: str,
) -> str:
    s, event_id = service.s, row["id"]
    recipients = list(_targets(event))
    receipts = s.all(
        """SELECT consumer FROM delivery_inbox
           WHERE event_id=%s AND consumer=ANY(%s) AND completed_at IS NULL""",
        (event_id, recipients),
    )
    failed: list[str] = []
    waiting = False
    for receipt in receipts:
        name = receipt["consumer"]
        try:
            # Provider commits are independent. Retrying preserves event_id
            # even if the local transaction failed after a successful call.
            if name in ("program", "crm") and not provider.consume(name, event):
                waiting = True
                continue
            if _acknowledge(service, name, event):
                return "delivered"
        except (GatewayError, TimeoutError, psycopg.Error, DomainError) as error:
            LOG.warning("Inbox %s failed (%s)", name, type(error).__name__)
            failed.append(name)
    if failed:
        delivery_failed(s, event_id, ", ".join(failed), cutoff)
    elif not waiting:
        # Imported data can already contain all the completed receipts.
        if not receipts:
            with s.atomic():
                if _complete(service, event, now()):
                    return "delivered"
        await_missing_receipt(s, row, cutoff, recipients)
    return "pending"
