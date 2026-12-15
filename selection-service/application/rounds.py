"""Round lifecycle and catalog checks, independent of HTTP models."""

from datetime import UTC, datetime
from typing import Any

from cfp import DomainError, Principal

from .access import Data, authorize
from .idempotency import execute, replay
from .read_models import can_manage, round_info
from .runtime import Runtime
from .storage import tick_if_due


def public(ctx: Runtime) -> list[Data]:
    return ctx.shards.public()


def open_for_edition(
    ctx: Runtime,
    user: Principal,
    edition_id: str,
    title: str,
    deadline: str,
    criteria: list[str],
    min_reviews: int,
    confirmation_days: int,
) -> Data:
    authorize(user, "round.manage", edition_id)
    svc = ctx.shards.by_edition(edition_id)
    previous = replay(
        svc, user, edition_id, deadline, criteria, min_reviews, confirmation_days, title
    )
    if previous is not None:
        return previous
    resolved = ctx.catalog.title(edition_id, title)

    def start(actor: Principal, *args: Any) -> Data:
        try:
            parsed = datetime.fromisoformat(deadline)
            if parsed.tzinfo is None or parsed <= datetime.now(UTC):
                raise ValueError
        except ValueError:
            raise DomainError(400, "Укажите будущую дату с часовым поясом")
        return svc.open_round(
            actor,
            edition_id,
            deadline,
            criteria,
            min_reviews,
            confirmation_days,
            resolved,
        )

    return execute(
        svc,
        user,
        start,
        edition_id,
        deadline,
        criteria,
        min_reviews,
        confirmation_days,
        title,
    )


def get(ctx: Runtime, user: Principal, rid: str) -> Data:
    svc = ctx.shards.find("rounds", rid)
    tick_if_due(svc)
    row = svc.round(rid)
    if not can_manage(user, row["edition_id"]):
        raise DomainError(403, "Нет доступа к управлению раундом")
    missing = svc.s.one(
        "SELECT count(*) n FROM proposals WHERE round_id=%s AND status='accepted' AND confirmation_deadline IS NULL",
        (rid,),
    )["n"]
    return {
        **round_info(row),
        "pending_deadlines": missing,
    }


def close(ctx: Runtime, user: Principal, rid: str) -> Data:
    svc = ctx.shards.find("rounds", rid)
    return execute(svc, user, svc.close_round, rid)


def set_days(ctx: Runtime, user: Principal, rid: str, confirmation_days: int) -> Data:
    svc = ctx.shards.find("rounds", rid)
    return execute(svc, user, svc.set_confirmation_days, rid, confirmation_days)
