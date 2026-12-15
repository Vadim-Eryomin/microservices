"""Aggregate durable queue failures without exporting event bodies or recipients."""

from .runtime import Runtime

QUERY = """
SELECT * FROM (
    SELECT count(*) FILTER(WHERE dead_lettered_at IS NOT NULL) AS outbox_quarantined,
      count(*) FILTER(WHERE dead_lettered_at IS NULL) AS pending,
      count(*) FILTER(WHERE last_error IS NOT NULL AND dead_lettered_at IS NULL) AS outbox_retrying,
      COALESCE(GREATEST(0,EXTRACT(epoch FROM now()-min(created_at::timestamptz))),0)::bigint AS oldest_pending_seconds
    FROM outbox WHERE delivered_at IS NULL
) o CROSS JOIN (
    SELECT count(*) AS dead_letters,
        count(*) FILTER(WHERE cfp_safe_json(message)->>'source'='consumer') AS consumer_rejections,
        count(*) FILTER(WHERE published_at IS NULL) AS dlq_unpublished
    FROM dead_letters
) d CROSS JOIN (
    SELECT count(*) FILTER(WHERE status='failed') AS mail_failed,
        count(*) FILTER(WHERE status='pending') AS mail_pending,
        count(*) FILTER(WHERE status='sent') AS mail_sent FROM notifications
) n
"""


def metrics(ctx: Runtime) -> str:
    lines = [f"cfp_{key}_total {count}" for key, count in ctx.metrics.copy().items()]
    for index, service in enumerate(ctx.shards.services):
        for label, count in service.s.one(QUERY).items():
            lines.append(f'cfp_{label}{{shard="{index}"}} {count}')
    return "\n".join(lines) + "\n"
