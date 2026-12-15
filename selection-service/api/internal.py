"""Health probes and operator-only recovery endpoints. Never mounted on the public proxy."""

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from application.access import Data, authorize
from application.idempotency import execute
from application.telemetry import metrics
from cfp import Principal
from delivery import replay_dead_letter

from .dependencies import Ctx, Identity
from .models import Edition

router = APIRouter(include_in_schema=False)


@router.get("/health/live")
def live() -> Data:
    return {"status": "ok"}


@router.get("/health/ready")
def ready(ctx: Ctx) -> Data:
    for service in ctx.shards.services:
        service.s.get("SELECT 1 FROM rounds LIMIT 1")
    return {"status": "ready"}


@router.get("/internal/metrics", response_class=PlainTextResponse)
def telemetry(ctx: Ctx, user: Identity) -> str:
    authorize(user, "outbox.manage", "*")
    return metrics(ctx)


@router.get("/internal/outbox/quarantine")
def quarantine(ctx: Ctx, user: Identity) -> list[Data]:
    authorize(user, "outbox.manage", "*")
    return [
        dict(row)
        for service in ctx.shards.services
        for row in service.s.all("""
         SELECT id AS event_id,kind,created_at,attempts,dead_lettered_at FROM outbox
         WHERE dead_lettered_at IS NOT NULL AND delivered_at IS NULL ORDER BY seq""")
    ]


@router.post("/internal/outbox/{event_id}/replay")
def replay(ctx: Ctx, user: Identity, event_id: str) -> Data:
    authorize(user, "outbox.manage", "*")
    service = ctx.shards.find("outbox", event_id)

    def restore(actor: Principal, uid: str) -> Data:
        return replay_dead_letter(service, uid)

    result = execute(service, user, restore, event_id)
    ctx.wake.set()
    return result


@router.post("/internal/outbox/drain", status_code=202)
def drain(ctx: Ctx, user: Identity) -> Data:
    authorize(user, "outbox.manage", "*")
    ctx.wake.set()
    return {"status": "scheduled"}


@router.post("/internal/confirmations/expire")
def expire_confirmations(ctx: Ctx, body: Edition, user: Identity) -> Data:
    svc = ctx.shards.by_edition(body.edition_id)
    return execute(svc, user, svc.expire_confirmations, body.edition_id)
