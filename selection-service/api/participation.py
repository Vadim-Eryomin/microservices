"""Решения и участие."""

from fastapi import APIRouter

from application.access import Data
from application.commands import apply_to_proposal
from cfp import CFP

from .dependencies import Ctx, Identity
from .models import Decision

router = APIRouter(tags=["Решения и участие"])


@router.post("/proposals/{pid}/decisions", status_code=201)
def decide(ctx: Ctx, pid: str, body: Decision, user: Identity) -> Data:
    return apply_to_proposal(
        ctx,
        pid,
        user,
        CFP.decide,
        body.outcome,
        body.speaker_feedback,
        version=body.version,
    )


@router.post("/proposals/{pid}/decisions/{did}/publish")
def publish(ctx: Ctx, pid: str, did: str, user: Identity) -> Data:
    return apply_to_proposal(ctx, pid, user, CFP.publish, did)


@router.post("/proposals/{pid}/confirm")
def confirm(ctx: Ctx, pid: str, user: Identity) -> Data:
    return apply_to_proposal(ctx, pid, user, CFP.confirm)


@router.post("/proposals/{pid}/decline")
def decline(ctx: Ctx, pid: str, user: Identity) -> Data:
    return apply_to_proposal(ctx, pid, user, CFP.decline)


@router.post("/proposals/{pid}/resolve-acceptance")
def resolve_acceptance(ctx: Ctx, pid: str, user: Identity) -> Data:
    return apply_to_proposal(ctx, pid, user, CFP.resolve_acceptance)
