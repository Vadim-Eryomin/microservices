"""Deliver published decisions through an independent, retryable mail queue."""

import logging

import psycopg

from cfp import Store

from .adapters import DemoProviders
from .https import GatewayError, HTTPSProviders
from .retry import retry_at

LOG = logging.getLogger(__name__)


def deliver_mail(
    s: Store, provider: DemoProviders | HTTPSProviders, cutoff: str, limit: int
) -> None:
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
            sent_at = provider.send_mail(row)
            if sent_at is None:
                continue
        except (GatewayError, TimeoutError, psycopg.Error) as error:
            LOG.warning("Mail delivery failed (%s)", type(error).__name__)
            values = (
                "failed",
                None,
                "Почтовый сервис недоступен",
                retry_at(row["attempts"], cutoff),
            )
        else:
            values = ("sent", sent_at, None, None)
        with s.atomic():
            s.db.execute(
                """UPDATE notifications SET attempts=attempts+1,status=%s,sent_at=%s,
                last_error=%s,next_attempt_at=%s WHERE decision_id=%s AND status<>'sent'""",
                (*values, row["decision_id"]),
            )
