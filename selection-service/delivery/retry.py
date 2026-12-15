"""Bounded backoff and stable-id republication when a consumer is missing."""

import logging
from datetime import datetime, timedelta

from cfp import Row, Store

LOG = logging.getLogger(__name__)


def retry_at(attempts: int, timestamp: str) -> str:
    delay = min(60, 2 ** min(attempts, 6))
    return (datetime.fromisoformat(timestamp) + timedelta(seconds=delay)).isoformat()


def delivery_failed(s: Store, event_id: str, component: str, timestamp: str) -> None:
    LOG.warning("%s delivery failed for event %s", component, event_id)
    with s.atomic():
        attempts = s.one("SELECT attempts FROM outbox WHERE id=%s", (event_id,))[
            "attempts"
        ]
        s.db.execute(
            """UPDATE outbox SET attempts=attempts+1,last_error=%s,next_attempt_at=%s
               WHERE id=%s AND delivered_at IS NULL AND dead_lettered_at IS NULL""",
            (f"{component} unavailable", retry_at(attempts, timestamp), event_id),
        )


def await_missing_receipt(
    s: Store, row: Row, cutoff: str, recipients: list[str]
) -> None:
    # A missing receipt may mean that the broker record expired while a
    # consumer was offline. Republish after 60s with exactly the same ID.
    since = row["published_at"] or cutoff
    retry = (datetime.fromisoformat(since) + timedelta(seconds=60)).isoformat()
    with s.atomic():
        s.db.execute(
            """UPDATE outbox SET published_at=CASE WHEN %s <= %s THEN NULL ELSE published_at END,
                next_attempt_at=%s,last_error=NULL
                WHERE id=%s AND delivered_at IS NULL AND dead_lettered_at IS NULL
                AND NOT EXISTS (SELECT 1 FROM delivery_inbox i
                    WHERE i.event_id=outbox.id AND i.consumer=ANY(%s) AND i.completed_at IS NULL)""",
            (retry, cutoff, retry, row["id"], recipients),
        )
