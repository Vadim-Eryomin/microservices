"""Раунды."""

from fastapi import APIRouter

from application import rounds
from application.access import Data
from application.presentation import list_rounds

from .dependencies import Ctx, Identity
from .models import (
    Days,
    RoundIn,
)

router = APIRouter(tags=["Раунды"])


@router.get("/catalog")
def editions(ctx: Ctx, user: Identity) -> list[dict[str, str]]:
    return ctx.catalog.entries()


@router.get("/session")
def session(user: Identity) -> Data:
    return {
        field: user.profile.get(field)
        for field in ("id", "email", "display_name", "permissions")
    }


@router.get("/public/rounds")
def public_rounds(ctx: Ctx) -> list[Data]:
    return rounds.public(ctx)


@router.post("/rounds", status_code=201)
def open_round(ctx: Ctx, body: RoundIn, user: Identity) -> Data:
    return rounds.open_for_edition(ctx, user, **body.model_dump())


@router.get("/rounds")
def available_rounds(ctx: Ctx, user: Identity) -> list[Data]:
    return list_rounds(ctx, user)


@router.get("/rounds/{rid}")
def get_round(ctx: Ctx, rid: str, user: Identity) -> Data:
    return rounds.get(ctx, user, rid)


@router.post("/rounds/{rid}/close")
def close_round(ctx: Ctx, rid: str, user: Identity) -> Data:
    return rounds.close(ctx, user, rid)


@router.put("/rounds/{rid}/confirmation-days")
def set_days(ctx: Ctx, rid: str, body: Days, user: Identity) -> Data:
    return rounds.set_days(ctx, user, rid, body.confirmation_days)
