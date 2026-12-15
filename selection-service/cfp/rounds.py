"""Conference editions, closing deadlines and confirmation expiry."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

import cfp

from .db import command
from .identity import DomainError, Principal
from .workflow import Workflow


class Rounds(Workflow):
    @command
    def open_round(
        self,
        actor: Principal,
        edition_id: str,
        deadline: str,
        criteria: list[str],
        min_reviews: int,
        confirmation_days: int,
        title: str = "",
    ) -> dict[str, Any]:
        self.require_permission(actor, "round.manage", edition_id)
        if not edition_id.strip():
            raise DomainError(400, "Укажите выпуск конференции")
        if not criteria or any(
            not isinstance(c, str) or not c.strip() for c in criteria
        ):
            raise DomainError(400, "Укажите критерии оценки")
        criteria = [c.strip() for c in criteria]
        if len(set(criteria)) != len(criteria):
            raise DomainError(400, "Критерии оценки не должны повторяться")
        if type(min_reviews) is not int or not 1 <= min_reviews <= 2**31 - 1:
            raise DomainError(
                400, "Минимальное число рецензий должно быть положительным"
            )
        self._check_days(confirmation_days)
        try:
            parsed = datetime.fromisoformat(deadline)
            if parsed.tzinfo is None:
                raise ValueError
            deadline = parsed.astimezone(UTC).isoformat()
        except (ValueError, TypeError, OverflowError) as error:
            raise DomainError(
                400, "Укажите срок приёма в формате ISO 8601 с часовым поясом"
            ) from error
        rid = str(uuid.uuid4())
        try:
            self.s.db.execute(
                """INSERT INTO rounds
                (id,edition_id,deadline,criteria,min_reviews,status,created_at,confirmation_days,title)
                VALUES(%s,%s,%s,%s,%s,'open',%s,%s,%s)""",
                (
                    rid,
                    edition_id,
                    deadline,
                    json.dumps(criteria),
                    min_reviews,
                    cfp.now(),
                    confirmation_days,
                    title,
                ),
            )
        except psycopg.errors.UniqueViolation as error:
            raise DomainError(
                409, "Для этого выпуска уже существует раунд отбора"
            ) from error
        self.s.emit(
            "round.opened",
            {"round_id": rid, "edition_id": edition_id, "deadline": deadline},
        )
        return {**dict(self.round(rid)), "criteria": criteria}

    @staticmethod
    def _check_days(days: int) -> None:
        if type(days) is not int or days < 1:
            raise DomainError(
                400, "Срок подтверждения должен составлять хотя бы один день"
            )
        try:
            datetime.fromisoformat(cfp.now()) + timedelta(days=days)
        except OverflowError as error:
            raise DomainError(
                400, "Указан слишком большой срок подтверждения"
            ) from error

    @command
    def set_confirmation_days(
        self, actor: Principal, rid: str, days: int
    ) -> dict[str, Any]:
        r = self.round(rid)
        self.require_permission(actor, "round.manage", r["edition_id"])
        self._check_days(days)
        t = cfp.now()
        deadline = (datetime.fromisoformat(t) + timedelta(days=days)).isoformat()
        self.s.db.execute(
            "UPDATE rounds SET confirmation_days=%s WHERE id=%s", (days, rid)
        )
        assigned = self.s.db.execute(
            """UPDATE proposals SET confirmation_deadline=%s,updated_at=%s
               WHERE round_id=%s AND status='accepted' AND confirmation_deadline IS NULL""",
            (deadline, t, rid),
        ).rowcount
        return {"id": rid, "confirmation_days": days, "assigned_deadlines": assigned}

    @command
    def close_round(self, actor: Principal, rid: str) -> dict[str, Any]:
        r = self.round(rid)
        self.require_permission(actor, "round.manage", r["edition_id"])
        self._close(r)
        return {"id": rid, "status": "closed"}

    @command
    def tick(self) -> dict[str, Any]:
        t = datetime.fromisoformat(cfp.now())
        due = [
            r
            for r in self.s.all("SELECT * FROM rounds WHERE status='open'")
            if datetime.fromisoformat(r["deadline"]) <= t
        ]
        for r in due:
            self._close(r)
        return {"closed": len(due), "expired": self._expire(t)}

    @command
    def expire_confirmations(self, actor: Principal, edition_id: str) -> dict[str, Any]:
        self.require_permission(actor, "participation.expire", edition_id)
        return {"expired": self._expire(datetime.fromisoformat(cfp.now()), edition_id)}

    def _expire(self, t: datetime, edition_id: str | None = None) -> int:
        rows = self.s.all(
            """SELECT p.id,p.confirmation_deadline FROM proposals p
            JOIN rounds r ON r.id=p.round_id WHERE p.status='accepted'
            AND p.confirmation_deadline IS NOT NULL AND (%s::text IS NULL OR r.edition_id=%s)""",
            (edition_id, edition_id),
        )
        expired = 0
        for row in rows:
            if datetime.fromisoformat(row["confirmation_deadline"]) <= t:
                self._compensate(
                    row["id"], "not_confirmed", "speaker.confirmation_expired"
                )
                expired += 1
        return expired
