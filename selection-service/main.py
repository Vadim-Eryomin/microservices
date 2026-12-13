import json
import os
from datetime import datetime, timezone
from typing import Annotated

import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel, Field

from cfp import CFP, DomainError, Principal, Store

JWT_SECRET = os.getenv("JWT_SECRET", "")
if len(JWT_SECRET) < 32 or JWT_SECRET.startswith("replace-"):
    raise RuntimeError("Set JWT_SECRET to a random value with at least 32 characters")
JWT_ISSUER = "conference-identity"
app = FastAPI(title="Conference Talk Selection", version="1.0.0", docs_url=None, servers=[{"url": "/api"}])

@app.get("/docs", include_in_schema=False)
def docs():
    return get_swagger_ui_html(openapi_url="openapi.json", title="Conference Talk Selection API")
store = Store()
service = CFP(store)


class RoundIn(BaseModel):
    edition_id: str
    deadline: str
    criteria: list[str]
    min_reviews: int = Field(ge=1)

class ProposalIn(BaseModel):
    title: str
    abstract: str
    public_description: str
    committee_notes: str = ""
    authors: list[str]

class AssignIn(BaseModel): reviewer_id: str
class ReviewIn(BaseModel): scores: dict[str, float]; justification: str
class MessageIn(BaseModel): body: str; visibility: str = "speaker"; version: int | None = None
class DecisionIn(BaseModel): outcome: str; speaker_feedback: str = ""
class ConflictIn(BaseModel): reason: str
class RevisionApproval(BaseModel): approved: bool
class ExpireIn(BaseModel): edition_id: str


bearer_scheme = HTTPBearer(auto_error=False)

def current_principal(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None) -> Principal:
    if not credentials:
        raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = jwt.decode(credentials.credentials, JWT_SECRET, algorithms=["HS256"], issuer=JWT_ISSUER)
        return Principal(claims["sub"], claims.get("permissions", []))
    except jwt.ExpiredSignatureError as error:
        raise HTTPException(401, "Token expired", headers={"WWW-Authenticate": "Bearer"}) from error
    except (jwt.InvalidTokenError, KeyError) as error:
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"}) from error


Identity = Annotated[Principal, Depends(current_principal)]


def authorize(user: Principal, permission: str, edition_id: str | None = None) -> None:
    if not user.has(permission, edition_id): raise HTTPException(403, f"Missing permission: {permission}")


def invoke(fn, *args, **kwargs):
    try:
        with store.lock: return fn(*args, **kwargs)
    except DomainError as error:
        raise HTTPException(error.status, error.message) from error


def proposal_edition(pid: str) -> tuple[object, object]:
    proposal = invoke(store.proposal, pid)
    selection_round = invoke(service.round, proposal["round_id"])
    return proposal, selection_round


def proposal_view_role(user: Principal, pid: str) -> str:
    proposal, selection_round = proposal_edition(pid)
    edition = selection_round["edition_id"]
    is_author = invoke(service.is_author, user, pid)
    if is_author:
        if proposal["speaker_id"] == user and user.has("proposal.submit", edition): return "speaker"
        raise HTTPException(403, "Authors cannot access committee review of this proposal")
    if user.has("proposal.manage", edition): return "coordinator"
    if user.has("review.assignment.view", edition):
        assigned = store.get("SELECT 1 FROM assignments WHERE proposal_id=? AND reviewer_id=? AND status='assigned'", (pid, str(user)))
        if assigned: return "reviewer"
    raise HTTPException(403, "You cannot access this proposal")


def proposals_for(user: Principal) -> list[dict]:
    rows = store.all("SELECT id FROM proposals ORDER BY created_at DESC")
    result, seen = [], set()
    for row in rows:
        pid = row["id"]
        try: role = proposal_view_role(user, pid)
        except HTTPException as error:
            if error.status_code == 403: continue
            raise
        item = invoke(service.detail, pid, user, role)
        result.append(item); seen.add(pid)
    return result


@app.get("/health/live")
def live(): return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with store.lock: store.get("SELECT 1")
    except Exception as error: raise HTTPException(503, "Selection database unavailable") from error
    return {"status": "ready"}


@app.get("/public/rounds")
def public_rounds():
    with store.lock:
        rows = store.all("SELECT id,edition_id,deadline,criteria,status FROM rounds WHERE status='open' ORDER BY deadline")
        return [{**dict(row), "criteria": json.loads(row["criteria"])} for row in rows if datetime.fromisoformat(row["deadline"]) > datetime.now(timezone.utc)]


@app.post("/rounds", status_code=201)
def open_round(body: RoundIn, user: Identity):
    authorize(user, "round.manage", body.edition_id)
    return invoke(service.open_round, user, **body.model_dump())


@app.get("/rounds")
def list_rounds(user: Identity):
    with store.lock:
        rows = store.all("SELECT * FROM rounds ORDER BY created_at DESC")
        return [{**dict(row), "criteria": json.loads(row["criteria"])} for row in rows
                if user.has("round.manage", row["edition_id"]) or user.has("proposal.manage", row["edition_id"])]


@app.get("/rounds/{rid}")
def get_round(rid: str, user: Identity):
    row = invoke(service.round, rid)
    if not (user.has("round.manage", row["edition_id"]) or user.has("proposal.manage", row["edition_id"])):
        raise HTTPException(403, "Missing permission: round.manage or proposal.manage")
    with store.lock: return {**dict(row), "criteria": json.loads(row["criteria"])}


@app.post("/rounds/{rid}/close")
def close_round(rid: str, user: Identity):
    row = invoke(service.round, rid); authorize(user, "round.manage", row["edition_id"])
    return invoke(service.close_round, user, rid)


@app.post("/rounds/{rid}/proposals", status_code=201)
def create_proposal(rid: str, body: ProposalIn, user: Identity):
    selection_round = invoke(service.round, rid); authorize(user, "proposal.submit", selection_round["edition_id"])
    return invoke(service.create, user, rid, body.model_dump())


@app.get("/proposals")
def list_proposals(user: Identity): return invoke(proposals_for, user)


@app.get("/proposals/{pid}")
def proposal(pid: str, user: Identity):
    role = proposal_view_role(user, pid)
    return invoke(service.detail, pid, user, role)


@app.post("/proposals/{pid}/submit")
def submit(pid: str, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "proposal.submit", round_["edition_id"])
    return invoke(service.submit, user, pid)


@app.put("/proposals/{pid}/content")
def edit(pid: str, body: ProposalIn, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "proposal.edit", round_["edition_id"])
    return invoke(service.edit, user, pid, body.model_dump())


@app.post("/proposals/{pid}/revision-approval")
def approve_revision(pid: str, body: RevisionApproval, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "decision.manage", round_["edition_id"])
    if invoke(service.is_author, user, pid): raise HTTPException(403, "Authors are recused from committee actions on their proposal")
    return invoke(service.approve_revision, user, pid, body.approved)


@app.post("/proposals/{pid}/withdraw")
def withdraw(pid: str, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "proposal.withdraw", round_["edition_id"])
    return invoke(service.withdraw, user, pid)


@app.post("/proposals/{pid}/assignments", status_code=201)
def assign(pid: str, body: AssignIn, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "review.assignment.manage", round_["edition_id"])
    if invoke(service.is_author, user, pid): raise HTTPException(403, "Authors are recused from committee actions on their proposal")
    return invoke(service.assign, user, pid, body.reviewer_id)


@app.delete("/proposals/{pid}/assignments/{reviewer_id}")
def unassign(pid: str, reviewer_id: str, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "review.assignment.manage", round_["edition_id"])
    if invoke(service.is_author, user, pid): raise HTTPException(403, "Authors are recused from committee actions on their proposal")
    return invoke(service.unassign, user, pid, reviewer_id)


@app.post("/proposals/{pid}/conflict")
def conflict(pid: str, body: ConflictIn, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "review.submit", round_["edition_id"])
    return invoke(service.conflict, user, pid, body.reason)


@app.post("/proposals/{pid}/reviews")
def review(pid: str, body: ReviewIn, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "review.submit", round_["edition_id"])
    return invoke(service.review, user, pid, body.scores, body.justification)


@app.post("/proposals/{pid}/messages", status_code=201)
def message(pid: str, body: MessageIn, user: Identity):
    proposal_, round_ = proposal_edition(pid)
    if invoke(service.is_author, user, pid) and proposal_["speaker_id"] != user:
        raise HTTPException(403, "Coauthors cannot access committee discussion through this MVP")
    permission = "discussion.speaker" if proposal_["speaker_id"] == user else "discussion.internal"
    authorize(user, permission, round_["edition_id"])
    return invoke(service.message, user, pid, body.body, body.visibility, body.version)


@app.post("/proposals/{pid}/decisions", status_code=201)
def decide(pid: str, body: DecisionIn, user: Identity):
    _, round_ = proposal_edition(pid); authorize(user, "decision.manage", round_["edition_id"])
    if invoke(service.is_author, user, pid): raise HTTPException(403, "Authors are recused from committee actions on their proposal")
    return invoke(service.decide, user, pid, body.outcome, body.speaker_feedback)


@app.post("/proposals/{pid}/confirm")
def confirm(pid: str, user: Identity):
    proposal_, round_ = proposal_edition(pid); authorize(user, "participation.confirm", round_["edition_id"])
    if proposal_["speaker_id"] != user: raise HTTPException(403, "Only the proposal owner may confirm")
    return invoke(service.confirm, user, pid)


@app.post("/proposals/{pid}/decline")
def decline(pid: str, user: Identity):
    proposal_, round_ = proposal_edition(pid); authorize(user, "participation.decline", round_["edition_id"])
    if proposal_["speaker_id"] != user: raise HTTPException(403, "Only the proposal owner may decline")
    return invoke(service.decline, user, pid)


@app.post("/notifications/{did}/retry")
def retry(did: str, user: Identity):
    decision = store.get("SELECT proposal_id FROM decisions WHERE id=?", (did,))
    if not decision: raise HTTPException(404, "Decision not found")
    _, round_ = proposal_edition(decision["proposal_id"]); authorize(user, "notification.retry", round_["edition_id"])
    return invoke(service.retry_email, user, did)


@app.post("/outbox/drain")
def drain(user: Identity):
    authorize(user, "outbox.manage", "*")
    with store.lock: return service.drain_outbox()


@app.post("/confirmations/expire")
def expire_confirmations(body: ExpireIn, user: Identity):
    authorize(user, "participation.expire", body.edition_id)
    return invoke(service.expire_confirmations, user, body.edition_id)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
