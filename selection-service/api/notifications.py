"""Уведомления."""

from fastapi import APIRouter

from application.access import Data
from application.notices import (
    delivery_status,
    mark_read,
    notifications_for,
    retry_mail,
)

from .dependencies import Ctx, Identity

router = APIRouter(tags=["Уведомления"])


@router.get("/proposals/{pid}/notifications")
def notifications(ctx: Ctx, pid: str, user: Identity) -> list[Data]:
    return delivery_status(ctx, pid, user)


@router.post("/notifications/{did}/retry")
def retry(ctx: Ctx, did: str, user: Identity) -> Data:
    return retry_mail(ctx, did, user)


@router.get("/reviewer-notifications")
def inbox(ctx: Ctx, user: Identity) -> list[Data]:
    return notifications_for(ctx, user)


@router.post("/reviewer-notifications/{event_id}/read")
def read_notice(ctx: Ctx, event_id: str, user: Identity) -> Data:
    return mark_read(ctx, user, event_id)
