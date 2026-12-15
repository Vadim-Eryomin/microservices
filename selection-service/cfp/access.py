"""Read and permission checks shared by selection commands."""

from __future__ import annotations

from typing import Any

from .db import Row, Store
from .identity import DomainError, Principal


class Access:
    def __init__(self, store: Store) -> None:
        self.s = store

    @staticmethod
    def _notification(row: Row) -> dict[str, Any]:
        # An imported provider may have recorded a raw error containing PII.
        public = {
            k: row[k]
            for k in ("decision_id", "status", "attempts", "sent_at", "next_attempt_at")
        }
        public["last_error"] = (
            "Почтовый сервис недоступен" if row["last_error"] else None
        )
        return public

    @staticmethod
    def require_permission(actor: Principal, permission: str, edition_id: str) -> None:
        if not isinstance(actor, Principal) or not actor.has(permission, edition_id):
            raise DomainError(403, "Недостаточно прав для этого выпуска конференции")

    def owned(
        self, pid: str, actor: Principal, permission: str = "proposal.submit"
    ) -> Row:
        p = self.s.proposal(pid)
        edition = self.round(p["round_id"])["edition_id"]
        if p["speaker_id"] != actor:
            raise DomainError(403, "Действие доступно только основному спикеру")
        self.require_permission(actor, permission, edition)
        return p

    def _committee(self, actor: Principal, pid: str, permission: str) -> Row:
        p = self.s.proposal(pid)
        self.require_permission(
            actor, permission, self.round(p["round_id"])["edition_id"]
        )
        if self.is_author(actor, pid) or self._conflict(pid, actor):
            raise DomainError(
                403,
                "Автор или участник с конфликтом интересов исключён из рассмотрения",
            )
        self._require_submitted(p)
        return p

    def _private_draft(self, p: Row) -> bool:
        return p["status"] == "draft" or (
            p["status"] == "withdrawn"
            and not self.s.get(
                """SELECT 1 FROM saga_steps WHERE proposal_id=%s AND version=%s
                   AND step IN ('talk.submitted','legacy_submitted','talk.updated',
                                'talk.revision_proposed','talk.revision_approved','talk.revision_rejected')""",
                (p["id"], p["version"]),
            )
        )

    def _require_submitted(self, p: Row) -> None:
        if self._private_draft(p):
            raise DomainError(403, "Черновик доступен только спикеру")

    def is_author(self, actor: str, pid: str) -> bool:
        p = self.s.proposal(pid)
        return bool(str(actor) == p["speaker_id"]) or bool(
            self.s.get(
                """SELECT 1 FROM versions v,
            jsonb_array_elements_text(v.authors::jsonb) AS author(value) WHERE v.proposal_id=%s AND author.value=%s""",
                (pid, str(actor)),
            )
        )

    def _conflict(self, pid: str, actor: str) -> Row | None:
        return self.s.get(
            "SELECT 1 FROM conflicts WHERE proposal_id=%s AND reviewer_id=%s",
            (pid, actor),
        )

    def assignment(self, pid: str, actor: Principal) -> None:
        p = self.s.proposal(pid)
        self.require_permission(
            actor, "review.assignment.view", self.round(p["round_id"])["edition_id"]
        )
        if self.is_author(actor, pid) or self._conflict(pid, actor):
            raise DomainError(
                403,
                "Автор или участник с конфликтом интересов исключён из рассмотрения",
            )
        if not self.s.get(
            """SELECT 1 FROM assignments WHERE proposal_id=%s
                          AND reviewer_id=%s AND status='assigned'""",
            (pid, actor),
        ):
            raise DomainError(403, "Вы не назначены рецензентом этой заявки")

    def proposal(self, pid: str) -> Row:
        return self.s.proposal(pid)

    def round(self, rid: str) -> Row:
        r = self.s.get("SELECT * FROM rounds WHERE id=%s", (rid,))
        if not r:
            raise DomainError(404, "Раунд не найден")
        return r

    def version(self, pid: str, n: int) -> Row:
        v = self.s.get(
            "SELECT * FROM versions WHERE proposal_id=%s AND version=%s", (pid, n)
        )
        if not v:
            raise DomainError(404, "Версия заявки не найдена")
        return v
