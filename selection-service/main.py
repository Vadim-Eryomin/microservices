"""HTTP API and lifecycle for the selection service."""

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints

from cfp import DomainError
from gateways import Catalog, Identity, authorize, directory, execute, names
from projections import Shards, can_manage, round_info

log = logging.getLogger("uvicorn.error")
shards = Shards()
catalog = Catalog()
metrics = Counter()
wake = threading.Event()


def background(stop, action, signal, interval):
    while not stop.is_set():
        try:
            action()
        except Exception as error:  # noqa: BLE001 - supervise and retry the durable queue
            log.error(
                json.dumps(
                    {"worker": action.__name__, "exception": type(error).__name__}
                )
            )
            metrics["worker_errors"] += 1
        signal.wait(interval)
        if signal is not stop:
            signal.clear()


def deadlines():
    for service in shards.services:
        service.tick()


@asynccontextmanager
async def lifespan(app):
    from delivery import Delivery

    delivery = Delivery(shards.services)
    stop = threading.Event()
    workers = [
        threading.Thread(
            daemon=True, target=background, args=(stop, fn, signal, interval)
        )
        for fn, signal, interval in (
            (deadlines, stop, 5),
            (delivery.run_once, wake, 0.35),
        )
    ]
    for worker in workers:
        worker.start()
    try:
        yield
    finally:
        stop.set()
        wake.set()
        for worker in workers:
            worker.join(timeout=12)
        if not workers[-1].is_alive():
            delivery.close()


app = FastAPI(
    title="Секция · отбор докладов",
    version="2.0.0",
    docs_url=None,
    servers=[{"url": "."}],
    lifespan=lifespan,
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    request.state.request_id = uuid.uuid4().hex
    start = time.monotonic()
    response = await call_next(request)
    route = request.scope.get("route")
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    metrics["http_" + str(response.status_code)] += 1
    log.info(
        json.dumps(
            {
                "request_id": request.state.request_id,
                "endpoint": route.path if route else "unknown",
                "status": response.status_code,
                "ms": round((time.monotonic() - start) * 1000),
            }
        )
    )
    return response


@app.exception_handler(DomainError)
async def domain_error(request, error):
    return JSONResponse({"detail": error.message}, error.status)


@app.exception_handler(sqlite3.Error)
async def db_error(request, error):
    log.error(
        json.dumps(
            {"request_id": request.state.request_id, "db_error": type(error).__name__}
        )
    )
    return JSONResponse({"detail": "Хранилище временно недоступно"}, 503)


@app.exception_handler(RequestValidationError)
async def invalid(request, error):
    return JSONResponse(
        {
            "detail": "Проверьте обязательные поля, типы и допустимые значения.",
            "fields": [list(item["loc"][1:]) for item in error.errors()],
        },
        422,
    )


@app.get("/docs", include_in_schema=False)
def docs():
    return get_swagger_ui_html(
        openapi_url="openapi.json", swagger_favicon_url="data:,", title="Секция · API"
    )


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    for service in shards.services:
        service.s.get("SELECT 1 FROM rounds LIMIT 1")
    return {"status": "ready"}


@app.get("/metrics", response_class=PlainTextResponse)
def telemetry(user: Identity):
    authorize(user, "outbox.manage", "*")
    lines = [f"cfp_{key}_total {count}" for key, count in metrics.copy().items()]
    for i, service in enumerate(shards.services):
        count = service.s.get(
            "SELECT count(*) n FROM outbox WHERE delivered_at IS NULL AND dead_lettered_at IS NULL"
        )["n"]
        dead = service.s.get(
            "SELECT count(*) n FROM outbox WHERE dead_lettered_at IS NOT NULL"
        )["n"]
        lines.append(f'cfp_dead_letters{{shard="{i}"}} {dead}')
        lines.append(f'cfp_pending{{shard="{i}"}} {count}')
    return "\n".join(lines) + "\n"


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Code = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^*]+$"
    ),
]
Text = Annotated[str, StringConstraints(max_length=12000)]
Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class Edition(Body):
    edition_id: Code


class Days(Body):
    confirmation_days: int = Field(ge=1, le=36500)


class RoundIn(Edition, Days):
    title: str = Field(default="", max_length=180)
    deadline: str
    criteria: list[Short] = Field(min_length=1, max_length=40)
    min_reviews: int = Field(ge=1, le=100)


class ProposalIn(Body):
    title: str = Field(default="", max_length=300)
    abstract: Text = ""
    public_description: Text = ""
    committee_notes: Text = ""
    audience: Text = ""
    benefit: Text = ""
    format: str = Field(default="", max_length=120)
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    language: str = Field(default="", max_length=120)
    authors: list[Short] = Field(default_factory=list, max_length=50)


class Edit(ProposalIn):
    base_version: int | None = Field(default=None, ge=1)


class Assign(Body):
    reviewer_id: Short


class Review(Body):
    scores: dict[str, StrictInt]
    justification: Text
    version: int | None = Field(default=None, ge=1)


class Message(Body):
    body: Text
    visibility: Literal["internal", "speaker"] = "speaker"
    version: int | None = Field(default=None, ge=1)


class Decision(Body):
    outcome: Literal["accepted", "rejected", "revision_requested"]
    speaker_feedback: Text = ""
    version: int | None = Field(default=None, ge=1)


class Conflict(Body):
    reason: Text


class Revision(Body):
    approved: bool
    version: int | None = Field(default=None, ge=1)


@app.get("/catalog")
def editions(user: Identity):
    return [
        {**item, "shard": shards.locate(item["edition_id"])}
        for item in catalog.entries()
    ]


@app.get("/public/rounds")
def public_rounds():
    return shards.public()


@app.get("/shards/{index}/public/rounds")
def shard_public_rounds(index: int):
    return shards.public(index)


@app.post("/rounds", status_code=201)
def open_round(body: RoundIn, user: Identity):
    authorize(user, "round.manage", body.edition_id)
    svc = shards.by_edition(body.edition_id)
    title = catalog.title(body.edition_id, body.title)

    def start(actor, *args):
        try:
            parsed = datetime.fromisoformat(body.deadline)
            if parsed.tzinfo is None or parsed <= datetime.now(UTC):
                raise ValueError
        except ValueError:
            raise DomainError(400, "Укажите будущую дату с часовым поясом")
        return svc.open_round(actor, *args)

    return execute(
        svc,
        user,
        start,
        body.edition_id,
        body.deadline,
        body.criteria,
        body.min_reviews,
        body.confirmation_days,
        title,
    )


def list_rounds(user, index=None):
    rows = []
    for i in shards.indices(index):
        svc = shards.services[i]
        svc.tick()
        rows.extend(
            {**round_info(row), "shard": i}
            for row in svc.s.all("""SELECT r.*, (SELECT count(*) FROM proposals p WHERE p.round_id=r.id
                AND status='accepted' AND confirmation_deadline IS NULL) AS pending_deadlines FROM rounds r""")
            if can_manage(user, row["edition_id"])
        )
    return sorted(rows, key=lambda x: x["created_at"], reverse=True)


@app.get("/rounds")
def rounds(user: Identity):
    return list_rounds(user)


@app.get("/shards/{index}/rounds")
def shard_rounds(index: int, user: Identity):
    return list_rounds(user, index)


@app.get("/rounds/{rid}")
def get_round(rid: str, user: Identity):
    svc = shards.find("rounds", rid)
    svc.tick()
    row = svc.round(rid)
    if not can_manage(user, row["edition_id"]):
        raise DomainError(403, "Нет доступа к управлению раундом")
    missing = svc.s.get(
        "SELECT count(*) n FROM proposals WHERE round_id=? AND status='accepted' AND confirmation_deadline IS NULL",
        (rid,),
    )["n"]
    return {
        **round_info(row),
        "shard": shards.locate(row["edition_id"]),
        "pending_deadlines": missing,
    }


@app.post("/rounds/{rid}/close")
def close_round(rid: str, user: Identity):
    svc = shards.find("rounds", rid)
    return execute(svc, user, svc.close_round, rid)


@app.put("/rounds/{rid}/confirmation-days")
def set_days(rid: str, body: Days, user: Identity):
    svc = shards.find("rounds", rid)
    return execute(svc, user, svc.set_confirmation_days, rid, body.confirmation_days)


def validate_coauthors(user, authors):
    coauthors = set(authors) - {str(user)}
    if coauthors and coauthors.difference(names(coauthors)):
        raise DomainError(
            400, "Проверьте соавторов. Каждый соавтор должен зарегистрироваться."
        )


@app.post("/rounds/{rid}/proposals", status_code=201)
def create(rid: str, body: ProposalIn, user: Identity):
    svc = shards.find("rounds", rid)
    authorize(user, "proposal.submit", svc.round(rid)["edition_id"])
    validate_coauthors(user, body.authors)
    data = body.model_dump(exclude_unset=True)
    return execute(svc, user, svc.create, rid, data)


Role = Literal["coordinator", "speaker", "reviewer"]


def summaries(user, index, role):
    items = shards.proposals(user, index, role)
    speakers = names([item["speaker_id"] for item in items])
    return [
        {**item, "speaker_name": speakers.get(item["speaker_id"], "Спикер")}
        for item in items
    ]


@app.get("/proposals")
def proposals(user: Identity, role: Role | None = None):
    return summaries(user, None, role)


@app.get("/shards/{index}/proposals")
def shard_proposals(index: int, user: Identity, role: Role | None = None):
    return summaries(user, index, role)


def view_role(svc, pid, user, requested=None):
    p = svc.s.proposal(pid)
    edition = svc.round(p["round_id"])["edition_id"]
    if p["speaker_id"] == user and user.has("proposal.submit", edition):
        return "speaker"
    if p["status"] != "draft" and not svc.is_author(user, pid):
        if requested != "reviewer" and user.has("proposal.manage", edition):
            return "coordinator"
        if user.has("review.assignment.view", edition):
            svc.assignment(pid, user)
            return "reviewer"
    raise DomainError(403, "Нет доступа к этой заявке")


@app.get("/proposals/{pid}")
def proposal(pid: str, user: Identity, role: Role | None = None):
    svc = shards.find("proposals", pid)
    svc.tick()
    with svc.s.lock:
        kind = view_role(svc, pid, user, role)
        data = svc.detail(pid, user, kind)
        data["round"] = round_info(svc.round(data["round_id"]))
        data["role"] = kind
        data["delivery_mode"] = os.getenv("APP_ENV", "development")
        if kind == "coordinator":
            data["organizer_notifications"] = [
                dict(row)
                for row in svc.s.all(
                    "SELECT * FROM organizer_notifications WHERE proposal_id=? ORDER BY created_at",
                    (pid,),
                )
            ]
    ids = {data["speaker_id"]}
    for item in data.get("versions", []):
        ids.update(item["authors"])
    for collection in ("reviews", "assignments", "conflicts", "messages"):
        for item in data.get(collection, []):
            ids.add(
                item["author_id"] if collection == "messages" else item["reviewer_id"]
            )
    data["names"] = names(ids)
    return data


def apply_to_proposal(pid, user, action, *args, version=None):
    svc = shards.find("proposals", pid)
    svc.tick()
    method = getattr(svc, action)

    def checked(actor, proposal_id, expected, *rest):
        if expected is not None:
            # Treat version metadata as private, even for stale submissions.
            if action == "edit":
                current = svc.owned(proposal_id, actor, "proposal.edit")
            elif action == "review":
                current = svc.s.proposal(proposal_id)
                edition = svc.round(current["round_id"])["edition_id"]
                authorize(actor, "review.assignment.view", edition)
                authorize(actor, "review.submit", edition)
                svc.assignment(proposal_id, actor)
            else:
                current = svc._committee(actor, proposal_id, "decision.manage")
            if current["version"] != expected:
                raise DomainError(
                    409,
                    "Заявку уже изменили. Обновите страницу и проверьте новую версию.",
                )
        return method(actor, proposal_id, *rest)

    return execute(svc, user, checked, pid, version, *args)


@app.post("/proposals/{pid}/submit")
def submit(pid: str, user: Identity):
    return apply_to_proposal(pid, user, "submit")


@app.put("/proposals/{pid}/content")
def edit(pid: str, body: Edit, user: Identity):
    if body.authors:
        shards.find("proposals", pid).owned(pid, user, "proposal.edit")
        validate_coauthors(user, body.authors)
    return apply_to_proposal(
        pid,
        user,
        "edit",
        body.model_dump(exclude_unset=True, exclude={"base_version"}),
        version=body.base_version,
    )


@app.post("/proposals/{pid}/revision-approval")
def approve_revision(pid: str, body: Revision, user: Identity):
    return apply_to_proposal(
        pid, user, "approve_revision", body.approved, version=body.version
    )


@app.post("/proposals/{pid}/withdraw")
def withdraw(pid: str, user: Identity):
    return apply_to_proposal(pid, user, "withdraw")


@app.post("/proposals/{pid}/assignments", status_code=201)
def assign(pid: str, body: Assign, user: Identity):
    svc = shards.find("proposals", pid)
    edition = svc.round(svc.s.proposal(pid)["round_id"])["edition_id"]
    authorize(user, "review.assignment.manage", edition)
    reviewers = directory("/reviewers?" + urlencode({"edition_id": edition}), user)
    if not any(r["id"] == body.reviewer_id for r in reviewers):
        raise DomainError(
            400, "Участник не зарегистрирован как рецензент этого выпуска"
        )
    return apply_to_proposal(pid, user, "assign", body.reviewer_id)


@app.delete("/proposals/{pid}/assignments/{reviewer_id}")
def unassign(pid: str, reviewer_id: str, user: Identity):
    return apply_to_proposal(pid, user, "unassign", reviewer_id)


@app.post("/proposals/{pid}/conflict")
def conflict(pid: str, body: Conflict, user: Identity):
    return apply_to_proposal(pid, user, "conflict", body.reason)


@app.post("/proposals/{pid}/reviews")
def review(pid: str, body: Review, user: Identity):
    return apply_to_proposal(
        pid, user, "review", body.scores, body.justification, version=body.version
    )


@app.post("/proposals/{pid}/messages", status_code=201)
def message(pid: str, body: Message, user: Identity):
    return apply_to_proposal(
        pid, user, "message", body.body, body.visibility, body.version
    )


@app.post("/proposals/{pid}/decisions", status_code=201)
def decide(pid: str, body: Decision, user: Identity):
    return apply_to_proposal(
        pid, user, "decide", body.outcome, body.speaker_feedback, version=body.version
    )


@app.post("/proposals/{pid}/decisions/{did}/publish")
def publish(pid: str, did: str, user: Identity):
    result = apply_to_proposal(pid, user, "publish", did)
    wake.set()
    return result


@app.post("/proposals/{pid}/confirm")
def confirm(pid: str, user: Identity):
    return apply_to_proposal(pid, user, "confirm")


@app.post("/proposals/{pid}/decline")
def decline(pid: str, user: Identity):
    return apply_to_proposal(pid, user, "decline")


@app.get("/proposals/{pid}/notifications")
def notifications(pid: str, user: Identity):
    svc = shards.find("proposals", pid)
    with svc.s.lock:
        if view_role(svc, pid, user) != "coordinator":
            raise DomainError(403, "Статус доставки доступен только организатору")
        return svc.detail(pid, user, "coordinator")["notifications"]


@app.post("/notifications/{did}/retry")
def retry(did: str, user: Identity):
    svc = shards.find("decisions", did)
    result = execute(svc, user, svc.retry_email, did)
    wake.set()
    return result


@app.post("/outbox/drain", status_code=202)
def drain(user: Identity):
    authorize(user, "outbox.manage", "*")
    wake.set()
    return {"status": "scheduled"}


@app.post("/confirmations/expire")
def expire_confirmations(body: Edition, user: Identity):
    svc = shards.by_edition(body.edition_id)
    return execute(svc, user, svc.expire_confirmations, body.edition_id)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "8000")))
