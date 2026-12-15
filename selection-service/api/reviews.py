"""Рецензирование."""

from fastapi import APIRouter

from application.access import Data
from application.commands import apply_to_proposal, assign_reviewer
from cfp import CFP

from .dependencies import Ctx, Identity
from .models import Assign, Conflict, Message, Review

router = APIRouter(tags=["Рецензирование"])


@router.post("/proposals/{pid}/assignments", status_code=201)
def assign(ctx: Ctx, pid: str, body: Assign, user: Identity) -> Data:
    return assign_reviewer(ctx, pid, user, body.reviewer_id)


@router.delete("/proposals/{pid}/assignments/{reviewer_id}")
def unassign(ctx: Ctx, pid: str, reviewer_id: str, user: Identity) -> Data:
    return apply_to_proposal(ctx, pid, user, CFP.unassign, reviewer_id)


@router.post("/proposals/{pid}/conflict")
def conflict(ctx: Ctx, pid: str, body: Conflict, user: Identity) -> Data:
    return apply_to_proposal(ctx, pid, user, CFP.conflict, body.reason)


@router.post("/proposals/{pid}/reviews")
def review(ctx: Ctx, pid: str, body: Review, user: Identity) -> Data:
    return apply_to_proposal(
        ctx,
        pid,
        user,
        CFP.review,
        body.scores,
        body.justification,
        version=body.version,
    )


@router.post("/proposals/{pid}/messages", status_code=201)
def message(ctx: Ctx, pid: str, body: Message, user: Identity) -> Data:
    return apply_to_proposal(
        ctx, pid, user, CFP.message, body.body, body.visibility, body.version
    )
