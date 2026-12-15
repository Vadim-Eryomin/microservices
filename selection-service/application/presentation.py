"""Assemble business responses, excluding delivery internals and private identities."""

import os

from cfp import CFP, DomainError, Principal

from .access import Data
from .read_models import can_manage, round_info
from .runtime import Runtime
from .storage import tick_if_due


def list_rounds(ctx: Runtime, user: Principal, index: int | None = None) -> list[Data]:
    rows: list[Data] = []
    for i in ctx.shards.indices(index):
        svc = ctx.shards.services[i]
        tick_if_due(svc)
        rows.extend(
            round_info(row)
            for row in svc.s.all("""SELECT r.*, (SELECT count(*) FROM proposals p WHERE p.round_id=r.id
                AND status='accepted' AND confirmation_deadline IS NULL) AS pending_deadlines FROM rounds r""")
            if can_manage(user, row["edition_id"])
        )
    return sorted(rows, key=lambda x: x["created_at"], reverse=True)


def summaries(
    ctx: Runtime, user: Principal, index: int | None, role: str | None
) -> list[Data]:
    items = ctx.shards.proposals(user, index, role)
    speakers = ctx.access.names([item["speaker_id"] for item in items])
    return [
        {**item, "speaker_name": speakers.get(item["speaker_id"], "Спикер")}
        for item in items
    ]


def view_role(svc: CFP, pid: str, user: Principal, requested: str | None = None) -> str:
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


def proposal_detail(ctx: Runtime, pid: str, user: Principal, role: str | None) -> Data:
    svc = ctx.shards.find("proposals", pid)
    tick_if_due(svc)
    with svc.s.lock:
        kind = view_role(svc, pid, user, role)
        data = svc.detail(pid, user, kind)
        data["round"] = round_info(svc.round(data["round_id"]))
        data["role"] = kind
        data["demo_delivery"] = os.getenv("APP_ENV", "development") == "development"
        if kind == "coordinator":
            progress = data.pop("saga")
            data["participation"] = {
                key: progress[key] for key in ("state", "updated_at")
            }
            data["organizer_notifications"] = [
                dict(row)
                for row in svc.s.all(
                    "SELECT proposal_id,created_at FROM organizer_notifications WHERE proposal_id=%s ORDER BY created_at",
                    (pid,),
                )
            ]
    ids = {data["speaker_id"]}
    for item in data.get("versions", []):
        ids.update(item["authors"])
    for collection in ("reviews", "assignments", "conflicts"):
        for item in data.get(collection, []):
            ids.add(item["reviewer_id"])
    for decision in data.get("decisions", []):
        ids.update(r["reviewer_id"] for r in decision.get("counted_reviews") or [])
    for msg in data["messages"]:
        if kind == "speaker" and msg["author_id"] != user:
            msg["author_id"] = None
        else:
            ids.add(msg["author_id"])
    data["names"] = ctx.access.names(ids)
    return data
