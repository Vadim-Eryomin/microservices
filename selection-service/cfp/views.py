"""Private and committee proposal views with historical decisions."""

from __future__ import annotations

import json
from typing import Any

from .constants import TEXT_FIELDS
from .db import Row
from .identity import DomainError, Principal
from .reviews import Reviews


class ProposalViews(Reviews):
    def _accepted_conflicts(
        self, p: Row, actor: Principal, role: str
    ) -> dict[str, Any]:
        if p["status"] not in ("accepted", "confirmed"):
            return {"acceptance_conflict": False}
        active = self._active_acceptances(p)
        if len(active) <= 1:
            return {"acceptance_conflict": False}
        result = {"acceptance_conflict": True}
        edition = self.round(p["round_id"])["edition_id"]
        if role != "coordinator" or not actor.has("decision.manage", edition):
            return result
        # A committee member with a conflict on one talk must not receive its
        # title or identifier as a side effect of viewing a different talk.
        if any(
            self.is_author(actor, row["id"]) or self._conflict(row["id"], actor)
            for row in active
        ):
            return result
        candidates = []
        for row in active:
            proposal = self.s.proposal(row["id"])
            title = self.version(row["id"], proposal["version"])["title"]
            candidates.append({**dict(row), "title": title})
        return {**result, "acceptance_candidates": candidates}

    def _decision_snapshots(self, pid: str) -> dict[str, list[dict[str, Any]]]:
        snapshots: dict[str, list[dict[str, Any]]] = {}
        for row in self.s.all(
            """SELECT dr.*, d.version FROM decision_reviews dr JOIN decisions d ON d.id=dr.decision_id
               WHERE d.proposal_id=%s ORDER BY dr.created_at,dr.reviewer_id""",
            (pid,),
        ):
            review = dict(row)
            review["scores"] = json.loads(row["scores"])
            key = review.pop("decision_id")
            snapshots.setdefault(key, []).append(review)
        return snapshots

    def detail(self, pid: str, actor: Principal, role: str) -> dict[str, Any]:
        p = self.s.proposal(pid)
        r = self.round(p["round_id"])
        if role == "speaker":
            self.owned(pid, actor)
        elif role == "reviewer":
            self.assignment(pid, actor)
            self._require_submitted(p)
        elif role == "coordinator":
            self._committee(actor, pid, "proposal.manage")
        else:
            raise DomainError(403, "Нет доступа к заявке")

        out: dict[str, Any] = {
            **dict(p),
            "edition_id": r["edition_id"],
            "role": role,
            "round_status": r["status"],
            "deadline": r["deadline"],
            "criteria": json.loads(r["criteria"]),
            "min_reviews": r["min_reviews"],
        }
        shared = self._discussion_versions(p)
        out["versions"] = []
        for v in self.s.all(
            "SELECT * FROM versions WHERE proposal_id=%s ORDER BY version", (pid,)
        ):
            if role != "speaker" and v["version"] not in shared:
                continue
            fields = (
                *TEXT_FIELDS,
                "version",
                "created_at",
                "duration_minutes",
                "approval",
                "base_version",
            )
            item = {**{k: v[k] for k in fields}, "authors": json.loads(v["authors"])}
            item["discussion_allowed"] = v["version"] in shared
            if role != "speaker":
                item["committee_notes"] = v["committee_notes"]
                if item["base_version"] not in shared:
                    item["base_version"] = None
            out["versions"].append(item)
            if v["version"] == p["version"]:
                out["current_version"] = item
        out["messages"] = [
            dict(x)
            for x in self.s.all(
                """SELECT version,author_id,visibility,body,created_at
            FROM messages WHERE proposal_id=%s AND (visibility='speaker' OR %s<>'speaker')
            ORDER BY created_at""",
                (pid, role),
            )
            if x["version"] in shared
        ]
        if role == "speaker" and p["status"] == "decision_pending":
            pending = self.s.one(
                """SELECT previous_status FROM decisions WHERE proposal_id=%s
                                 AND published_at IS NULL""",
                (pid,),
            )
            out["status"] = pending["previous_status"]
            out["changes_locked"] = True
        if role in ("speaker", "coordinator"):
            out.update(self._accepted_conflicts(p, actor, role))
            out["decisions"] = [
                dict(x)
                for x in self.s.all(
                    """SELECT id,version,outcome,speaker_feedback,
                created_at,published_at FROM decisions WHERE proposal_id=%s
                AND (published_at IS NOT NULL OR %s='coordinator') ORDER BY created_at""",
                    (pid, role),
                )
            ]
        if role in ("reviewer", "coordinator"):
            reviews = self._reviews(pid, actor if role == "reviewer" else None)
            out["reviews"] = [
                review for review in reviews if review["version"] in shared
            ]
        if role == "coordinator":
            snapshots = self._decision_snapshots(pid)
            for decision in out["decisions"]:
                # Existing decisions may predate immutable review snapshots.
                decision["counted_reviews"] = snapshots.get(decision["id"])
            out["completed_reviews"] = sum(
                review["counted"] for review in out["reviews"]
            )
            out["assignments"] = [
                dict(x)
                for x in self.s.all(
                    """SELECT reviewer_id,status,assigned_at
                FROM assignments WHERE proposal_id=%s ORDER BY assigned_at""",
                    (pid,),
                )
            ]
            out["conflicts"] = [
                dict(x)
                for x in self.s.all(
                    """SELECT reviewer_id,reason FROM conflicts
                WHERE proposal_id=%s""",
                    (pid,),
                )
            ]
            out["notifications"] = [
                self._notification(x)
                for x in self.s.all(
                    """SELECT n.* FROM notifications n
                JOIN decisions d ON d.id=n.decision_id WHERE d.proposal_id=%s ORDER BY d.created_at""",
                    (pid,),
                )
            ]
            out["saga"] = self.saga(pid)
        return out

    def list_for(self, actor: Principal, role: str) -> list[dict[str, Any]]:
        if role not in ("speaker", "reviewer", "coordinator"):
            raise DomainError(403, "Нет доступа к заявкам")
        visible = []
        for p in self.s.all("SELECT id FROM proposals ORDER BY created_at DESC"):
            try:
                visible.append(self.detail(p["id"], actor, role))
            except DomainError as error:
                if error.status != 403:
                    raise
        return visible
