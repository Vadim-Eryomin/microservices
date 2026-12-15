"""Reviewer inbox restricted to current assignments and live edition grants."""

from cfp import CFP, DomainError, Principal, now

from .access import Data
from .idempotency import execute
from .presentation import view_role
from .runtime import Runtime


def visible(svc: CFP, user: Principal, event_id: str | None = None) -> list[Data]:
    rows = svc.s.all(
        """SELECT n.event_id,n.proposal_id,n.version,v.title,r.title AS conference,
        r.edition_id,n.assigned_at,n.created_at,n.read_at
        FROM reviewer_notifications n JOIN assignments a
          ON a.proposal_id=n.proposal_id AND a.reviewer_id=n.reviewer_id
          AND a.assigned_at=n.assigned_at AND a.status='assigned'
        JOIN proposals p ON p.id=n.proposal_id
        JOIN versions v ON v.proposal_id=p.id AND v.version=n.version
        JOIN rounds r ON r.id=p.round_id
        WHERE n.reviewer_id=%s AND (%s::text IS NULL OR n.event_id=%s)
          AND p.speaker_id<>n.reviewer_id AND p.status NOT IN ('draft','withdrawn')
          AND NOT EXISTS (SELECT FROM conflicts c WHERE c.proposal_id=p.id AND c.reviewer_id=n.reviewer_id)
          AND NOT EXISTS (SELECT FROM versions h WHERE h.proposal_id=p.id
                            AND jsonb_exists(h.authors::jsonb,n.reviewer_id))""",
        (user, event_id, event_id),
    )
    return [
        {k: v for k, v in row.items() if k != "edition_id"}
        for row in rows
        if user.has("review.assignment.view", row["edition_id"])
    ]


def notifications_for(ctx: Runtime, user: Principal) -> list[Data]:
    items = [item for svc in ctx.shards.services for item in visible(svc, user)]
    return sorted(items, key=lambda row: row["created_at"], reverse=True)


def mark_read(ctx: Runtime, user: Principal, event_id: str) -> Data:
    svc = ctx.shards.find("reviewer_notifications", event_id)

    def update(actor: Principal, uid: str) -> Data:
        if not visible(svc, actor, uid):
            raise DomainError(404, "Уведомление не найдено")
        return dict(
            svc.s.one(
                """UPDATE reviewer_notifications SET read_at=COALESCE(read_at,%s)
          WHERE event_id=%s AND reviewer_id=%s RETURNING event_id,read_at""",
                (now(), uid, actor),
            )
        )

    return execute(svc, user, update, event_id)


def delivery_status(ctx: Runtime, pid: str, user: Principal) -> list[Data]:
    svc = ctx.shards.find("proposals", pid)
    with svc.s.lock:
        if view_role(svc, pid, user) != "coordinator":
            raise DomainError(403, "Статус доставки доступен только организатору")
        items: list[Data] = svc.detail(pid, user, "coordinator")["notifications"]
        return items


def retry_mail(ctx: Runtime, did: str, user: Principal) -> Data:
    svc = ctx.shards.find("decisions", did)
    result = execute(svc, user, svc.retry_email, did)
    ctx.wake.set()
    return result
