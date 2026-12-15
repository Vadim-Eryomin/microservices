"""Заявки."""

from fastapi import APIRouter

from application.access import Data
from application.commands import apply_to_proposal, create_proposal, edit_proposal
from application.presentation import proposal_detail, summaries
from cfp import CFP

from .dependencies import Ctx, Identity
from .models import Edit, ProposalIn, Revision, Role, Submit

router = APIRouter(tags=["Заявки"])


@router.post("/rounds/{rid}/proposals", status_code=201)
def create(ctx: Ctx, rid: str, body: ProposalIn, user: Identity) -> Data:
    return create_proposal(ctx, user, rid, body.model_dump(exclude_unset=True))


@router.get("/proposals/{pid}")
def proposal(ctx: Ctx, pid: str, user: Identity, role: Role | None = None) -> Data:
    return proposal_detail(ctx, pid, user, role)


@router.get("/proposals")
def proposals(ctx: Ctx, user: Identity, role: Role | None = None) -> list[Data]:
    return summaries(ctx, user, None, role)


@router.post("/proposals/{pid}/submit")
def submit(ctx: Ctx, pid: str, body: Submit, user: Identity) -> Data:
    return apply_to_proposal(
        ctx, pid, user, CFP.submit, version=body.version, status="draft"
    )


@router.put("/proposals/{pid}/content")
def edit(ctx: Ctx, pid: str, body: Edit, user: Identity) -> Data:
    return edit_proposal(
        ctx,
        pid,
        user,
        body.model_dump(
            exclude_unset=True, exclude={"base_version", "expected_status"}
        ),
        version=body.base_version,
        status=body.expected_status,
    )


@router.post("/proposals/{pid}/revision-approval")
def approve_revision(ctx: Ctx, pid: str, body: Revision, user: Identity) -> Data:
    return apply_to_proposal(
        ctx, pid, user, CFP.approve_revision, body.approved, version=body.version
    )


@router.post("/proposals/{pid}/withdraw")
def withdraw(ctx: Ctx, pid: str, user: Identity) -> Data:
    return apply_to_proposal(ctx, pid, user, CFP.withdraw)
