"""Transactional commands with small idempotency receipts and optimistic edits."""

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from cfp import CFP, DomainError, Principal

from .access import Data, authorize
from .idempotency import execute, replay
from .runtime import Runtime
from .storage import tick_if_due


def receipt(result: Data) -> Data:
    return {
        key: result[key]
        for key in ("id", "version", "status", "unchanged")
        if key in result
    }


def create_proposal(ctx: Runtime, user: Principal, rid: str, data: Data) -> Data:
    svc = ctx.shards.find("rounds", rid)
    authorize(user, "proposal.submit", svc.round(rid)["edition_id"])
    previous = replay(svc, user, rid, data)
    if previous is not None:
        return receipt(previous)
    ctx.access.validate_authors(user, data.get("authors", []))

    def create(actor: Principal, round_id: str, content: Data) -> Data:
        return receipt(svc.create(actor, round_id, content))

    return execute(svc, user, create, rid, data)


def apply_to_proposal(
    ctx: Runtime,
    pid: str,
    user: Principal,
    action: Callable[..., Data],
    *args: Any,
    version: int | None = None,
    status: str | None = None,
) -> Data:
    svc = ctx.shards.find("proposals", pid)
    tick_if_due(svc)

    def checked(
        actor: Principal,
        proposal_id: str,
        expected: int | None,
        stage: str | None,
        *rest: Any,
    ) -> Data:
        if expected is not None:
            # Treat version metadata as private, even for stale submissions.
            if action is CFP.edit:
                current = svc.owned(proposal_id, actor, "proposal.edit")
            elif action is CFP.submit:
                current = svc.owned(proposal_id, actor)
            elif action is CFP.review:
                current = svc.s.proposal(proposal_id)
                edition = svc.round(current["round_id"])["edition_id"]
                authorize(actor, "review.assignment.view", edition)
                authorize(actor, "review.submit", edition)
                svc.assignment(proposal_id, actor)
            else:
                current = svc._committee(actor, proposal_id, "decision.manage")
            if current["version"] != expected or (stage and current["status"] != stage):
                raise DomainError(
                    409,
                    "Заявку уже изменили. Обновите страницу и проверьте новую версию.",
                )
        result: Data = action(svc, actor, proposal_id, *rest)
        return receipt(result) if action is CFP.edit else result

    result = execute(svc, user, checked, pid, version, status, *args)
    ctx.wake.set()
    return result


def edit_proposal(
    ctx: Runtime, pid: str, user: Principal, content: Data, version: int, status: str
) -> Data:
    if content.get("authors"):
        svc = ctx.shards.find("proposals", pid)
        svc.owned(pid, user, "proposal.edit")
        previous = replay(svc, user, pid, version, status, content)
        if previous is not None:
            return receipt(previous)
        ctx.access.validate_authors(user, content["authors"])
    return apply_to_proposal(
        ctx, pid, user, CFP.edit, content, version=version, status=status
    )


def assign_reviewer(ctx: Runtime, pid: str, user: Principal, reviewer_id: str) -> Data:
    svc = ctx.shards.find("proposals", pid)
    edition = svc.round(svc.s.proposal(pid)["round_id"])["edition_id"]
    authorize(user, "review.assignment.manage", edition)
    previous = replay(svc, user, pid, None, None, reviewer_id)
    if previous is not None:
        return previous
    reviewers = ctx.access.directory(
        "/reviewers?" + urlencode({"edition_id": edition}), user
    )
    if not any(r["id"] == reviewer_id for r in reviewers):
        raise DomainError(
            400, "Участник не зарегистрирован как рецензент этого выпуска"
        )
    return apply_to_proposal(ctx, pid, user, CFP.assign, reviewer_id)
