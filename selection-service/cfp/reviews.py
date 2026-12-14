"""Assignments, reviews, conflicts and versioned messages."""

from __future__ import annotations

import json
import math
import uuid
from typing import Any

import cfp

from .constants import REVIEWABLE
from .db import Row, command
from .identity import DomainError, Principal
from .workflow import Workflow


class Reviews(Workflow):
    @command
    def assign(self, actor: Principal, pid: str, reviewer: str) -> dict[str, Any]:
        p = self._committee(actor, pid, "review.assignment.manage")
        if p["status"] not in REVIEWABLE:
            raise DomainError(409, "Заявка не находится на рецензировании")
        if not reviewer.strip():
            raise DomainError(400, "Выберите рецензента")
        if self.is_author(reviewer, pid):
            raise DomainError(
                409, "Автор любой версии заявки не может быть её рецензентом"
            )
        if self._conflict(pid, reviewer):
            raise DomainError(409, "Рецензент сообщил о конфликте интересов")
        assigned_at = cfp.now()
        changed = self.s.db.execute(
            """INSERT INTO assignments VALUES(%s,%s,'assigned',%s)
            ON CONFLICT(proposal_id,reviewer_id) DO UPDATE SET status='assigned',assigned_at=excluded.assigned_at
            WHERE assignments.status='removed'""",
            (pid, reviewer, assigned_at),
        ).rowcount
        if changed:
            self._status(pid, "in_review")
            self._event(
                pid,
                "talk.reviewer_assigned",
                self._review_state(pid),
                reviewer_id=reviewer,
                assigned_at=assigned_at,
            )
        return {"proposal_id": pid, "reviewer_id": reviewer, "status": "assigned"}

    @command
    def unassign(self, actor: Principal, pid: str, reviewer: str) -> dict[str, Any]:
        p = self._committee(actor, pid, "review.assignment.manage")
        if p["status"] not in REVIEWABLE:
            raise DomainError(409, "Назначение нельзя изменить на этом этапе")
        if not self._remove_assignment(pid, reviewer):
            raise DomainError(404, "Активное назначение не найдено")
        self._status(pid, self._review_status(pid))
        self._event(
            pid, "talk.reviewer_removed", self._review_state(pid), reviewer_id=reviewer
        )
        return {"proposal_id": pid, "reviewer_id": reviewer, "status": "removed"}

    def _review_status(self, pid: str) -> str:
        assigned = self.s.get(
            "SELECT 1 FROM assignments WHERE proposal_id=%s AND status='assigned'",
            (pid,),
        )
        return "in_review" if assigned else "submitted"

    def _review_state(self, pid: str) -> str:
        if self._review_status(pid) == "submitted":
            return "awaiting_review"
        r = self.round(self.s.proposal(pid)["round_id"])
        return (
            "awaiting_decision"
            if self._completed(pid) >= r["min_reviews"]
            else "reviewing"
        )

    @command
    def conflict(self, actor: Principal, pid: str, reason: str) -> dict[str, Any]:
        p = self.s.proposal(pid)
        self.require_permission(
            actor, "review.submit", self.round(p["round_id"])["edition_id"]
        )
        self.assignment(pid, actor)
        if p["status"] not in ("in_review", "revision_pending"):
            raise DomainError(409, "Рецензирование завершено")
        if not reason.strip():
            raise DomainError(400, "Укажите причину самоотвода")
        self.s.db.execute(
            "INSERT INTO conflicts VALUES(%s,%s,%s)", (pid, actor, reason)
        )
        self._remove_assignment(pid, actor)
        if p["status"] == "revision_pending":
            # A recusal invalidates the previous assessment, not the revision.
            state = "awaiting_revision_approval"
        else:
            self._status(pid, self._review_status(pid))
            state = self._review_state(pid)
        self._event(pid, "talk.conflict_recorded", state, reviewer_id=str(actor))
        return {"status": "conflict_recorded"}

    @command
    def review(
        self, actor: Principal, pid: str, scores: dict[str, Any], justification: str
    ) -> dict[str, Any]:
        p = self.s.proposal(pid)
        r = self.round(p["round_id"])
        self.require_permission(actor, "review.submit", r["edition_id"])
        self.assignment(pid, actor)
        if p["status"] != "in_review":
            raise DomainError(409, "Рецензирование приостановлено или завершено")
        problem = self._review_problem(
            scores, justification, set(json.loads(r["criteria"]))
        )
        if problem:
            raise DomainError(400, problem)
        self.s.db.execute(
            """INSERT INTO reviews VALUES(%s,%s,%s,%s,%s,%s)
            ON CONFLICT(proposal_id,reviewer_id,version) DO UPDATE SET
            scores=excluded.scores,justification=excluded.justification,created_at=excluded.created_at""",
            (pid, actor, p["version"], json.dumps(scores), justification, cfp.now()),
        )
        self._event(
            pid, "talk.reviewed", self._review_state(pid), reviewer_id=str(actor)
        )
        return {"proposal_id": pid, "version": p["version"], "status": "reviewed"}

    @staticmethod
    def _review_problem(
        scores: dict[str, Any], justification: str, criteria: set[str]
    ) -> str | None:
        if not isinstance(scores, dict) or not scores or scores.keys() != criteria:
            return "Оцените все критерии раунда"
        if any(
            type(value) is not int or not 1 <= value <= 5 for value in scores.values()
        ):
            return "Оценка должна быть целым числом от 1 до 5"
        if not isinstance(justification, str) or not justification.strip():
            return "Обоснуйте оценку"
        return None

    @staticmethod
    def _stored_scores(raw: str) -> dict[str, Any]:
        # The v1 HTTP model converted integral scores to floats. Normalize those
        # for validation without overwriting the original record.
        try:
            scores = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return {}
        if not isinstance(scores, dict):
            return {}
        for key, value in scores.items():
            if type(value) is float:
                if not math.isfinite(value):
                    return {}
                if 1 <= value <= 5 and value.is_integer():
                    scores[key] = int(value)
            elif type(value) not in (bool, int, str):
                return {}
        return scores

    def _reviews(self, pid: str, reviewer: str | None = None) -> list[dict[str, Any]]:
        # The coordinator's counter and the decision gate must agree. Keep the
        # original assessment even after recusal or removal for the audit trail.
        rows = self.s.all(
            """SELECT r.reviewer_id,r.version,r.scores,r.justification,r.created_at,
            (r.version=p.version AND a.status='assigned' AND c.reviewer_id IS NULL
             AND r.reviewer_id<>p.speaker_id AND NOT EXISTS (
                 SELECT 1 FROM versions v,jsonb_array_elements_text(v.authors::jsonb) AS author(value)
                 WHERE v.proposal_id=p.id AND author.value=r.reviewer_id)) AS counted
            FROM reviews r JOIN proposals p ON p.id=r.proposal_id
            LEFT JOIN assignments a ON a.proposal_id=r.proposal_id AND a.reviewer_id=r.reviewer_id
            LEFT JOIN conflicts c ON c.proposal_id=r.proposal_id AND c.reviewer_id=r.reviewer_id
            WHERE r.proposal_id=%s AND (%s::text IS NULL OR r.reviewer_id=%s) ORDER BY r.created_at""",
            (pid, reviewer, reviewer),
        )
        if not rows:
            return []
        criteria = set(
            json.loads(self.round(self.s.proposal(pid)["round_id"])["criteria"])
        )
        result = []
        for row in rows:
            scores = self._stored_scores(row["scores"])
            valid = self._review_problem(scores, row["justification"], criteria) is None
            result.append(
                {
                    **dict(row),
                    "scores": scores,
                    "counted": bool(row["counted"]) and valid,
                }
            )
        return result

    def _completed(self, pid: str) -> int:
        return sum(review["counted"] for review in self._reviews(pid))

    def _discussion_versions(self, p: Row) -> set[int]:
        """Only snapshots shared with the committee may be discussed.

        A legacy proposal could revert to draft between submissions. Do not
        infer visibility of intermediate snapshots from a range of numbers.
        """
        if self._private_draft(p):
            return set()
        pid = p["id"]
        rows = self.s.all(
            """SELECT version FROM saga_steps WHERE proposal_id=%s AND step IN
                    ('talk.submitted','legacy_submitted','talk.updated','talk.revision_proposed',
                     'talk.revision_approved','talk.revision_rejected')
               UNION SELECT version FROM decisions WHERE proposal_id=%s
               UNION SELECT version FROM versions WHERE proposal_id=%s AND previous_status IS NOT NULL""",
            (pid, pid, pid),
        )
        # Older stores may lack a submission event. Keep the active proposal
        # and the agreed basis for a pending revision available for comparison.
        return {p["version"], p["approved_version"], *(row["version"] for row in rows)}

    @command
    def message(
        self,
        actor: Principal,
        pid: str,
        body: str,
        visibility: str,
        version: int | None = None,
    ) -> dict[str, Any]:
        p = self.s.proposal(pid)
        edition = self.round(p["round_id"])["edition_id"]
        if visibility not in ("internal", "speaker"):
            raise DomainError(400, "Выберите адресата сообщения")
        if not body.strip():
            raise DomainError(400, "Введите текст сообщения")
        if p["speaker_id"] == actor:
            self.require_permission(actor, "discussion.speaker", edition)
            if visibility != "speaker":
                raise DomainError(
                    403, "Внутреннее обсуждение доступно только программному комитету"
                )
        else:
            self._committee(actor, pid, "discussion.internal")
            if not actor.has("proposal.manage", edition):
                self.assignment(pid, actor)
        if p["status"] == "draft":
            raise DomainError(409, "Обсуждение доступно после подачи заявки")
        v = p["version"] if version is None else version
        if v not in self._discussion_versions(p):
            raise DomainError(404, "Версия заявки не найдена")
        self.version(pid, v)
        mid = str(uuid.uuid4())
        self.s.db.execute(
            "INSERT INTO messages VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (mid, pid, v, actor, visibility, body, cfp.now()),
        )
        state = self.s.one("SELECT state FROM sagas WHERE proposal_id=%s", (pid,))[
            "state"
        ]
        self._event(
            pid,
            "talk.message_posted",
            state,
            message_id=mid,
            version=v,
            visibility=visibility,
        )
        return {"id": mid, "version": v, "visibility": visibility}
