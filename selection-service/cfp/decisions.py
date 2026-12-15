"""Committee decisions, single-speaker reservations, publication and mail retries."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import cfp

from .constants import REVIEWABLE
from .db import Row, command
from .identity import DomainError, Principal
from .reviews import Reviews


class Decisions(Reviews):
    @command
    def decide(
        self, actor: Principal, pid: str, outcome: str, feedback: str = ""
    ) -> dict[str, Any]:
        p = self._committee(actor, pid, "decision.manage")
        if outcome not in ("accepted", "rejected", "revision_requested"):
            raise DomainError(400, "Неизвестный вариант решения")
        if p["status"] not in REVIEWABLE:
            raise DomainError(409, "Сейчас решение по этой заявке принять нельзя")
        r = self.round(p["round_id"])
        if self._open(r):
            raise DomainError(409, "Сначала закройте приём заявок")
        self._close(r)
        counted = [review for review in self._reviews(pid) if review["counted"]]
        if len(counted) < r["min_reviews"]:
            raise DomainError(409, "Недостаточно действующих рецензий на эту версию")
        if outcome == "accepted":
            self._reserve(p)
        t, did = cfp.now(), str(uuid.uuid4())
        self.s.db.execute(
            """INSERT INTO decisions
            (id,proposal_id,version,outcome,speaker_feedback,created_at,previous_status)
            VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (did, pid, p["version"], outcome, feedback, t, p["status"]),
        )
        self.s.db.cursor().executemany(
            """INSERT INTO decision_reviews
               (decision_id,reviewer_id,scores,justification,created_at) VALUES(%s,%s,%s,%s,%s)""",
            (
                (
                    did,
                    review["reviewer_id"],
                    json.dumps(review["scores"]),
                    review["justification"],
                    review["created_at"],
                )
                for review in counted
            ),
        )
        self._status(pid, "decision_pending")
        self._event(pid, "talk.decision_made", "awaiting_publication", decision_id=did)
        return {
            "id": did,
            "proposal_id": pid,
            "version": p["version"],
            "outcome": outcome,
            "speaker_feedback": feedback,
            "created_at": t,
            "published_at": None,
        }

    def _reserve(self, p: Row) -> None:
        if (
            self._active_acceptances(p)
            or not self.s.db.execute(
                "INSERT INTO accepted_slots VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (p["round_id"], p["speaker_id"], p["id"]),
            ).rowcount
        ):
            raise DomainError(
                409, "В этом выпуске можно принять только один доклад основного спикера"
            )

    @command
    def resolve_acceptance(self, actor: Principal, pid: str) -> dict[str, Any]:
        """Retain one conflicting legacy acceptance without undoing a confirmed talk."""
        p = self._committee(actor, pid, "decision.manage")
        self.require_permission(
            actor, "proposal.manage", self.round(p["round_id"])["edition_id"]
        )
        if p["status"] not in ("accepted", "confirmed"):
            raise DomainError(
                409, "Можно оставить только принятый или подтверждённый доклад"
            )
        if p["status"] == "accepted":
            self._check_confirmation(p)
        candidates = self._active_acceptances(p)
        if len(candidates) < 2:
            raise DomainError(409, "Конфликт принятых докладов уже устранён")
        for candidate in candidates:
            self._committee(actor, candidate["id"], "decision.manage")
        replaced = [row for row in candidates if row["id"] != pid]
        if any(row["status"] != "accepted" for row in replaced):
            raise DomainError(
                409, "Сохраните подтверждённый доклад или дождитесь освобождения слота"
            )
        self.s.db.execute(
            """INSERT INTO accepted_slots(round_id,speaker_id,proposal_id) VALUES(%s,%s,%s)
               ON CONFLICT(round_id,speaker_id) DO UPDATE SET proposal_id=excluded.proposal_id""",
            (p["round_id"], p["speaker_id"], pid),
        )
        for row in replaced:
            self.s.db.execute(
                """INSERT INTO acceptance_resolutions(replaced_id,retained_id,actor,resolved_at)
                   VALUES(%s,%s,%s,%s)""",
                (row["id"], pid, actor, cfp.now()),
            )
            self._compensate(
                row["id"], "acceptance_replaced", "talk.acceptance_replaced"
            )
        self._require_reservation(p)
        return {"id": pid, "status": p["status"], "replaced_count": len(replaced)}

    @command
    def publish(self, actor: Principal, pid: str, did: str) -> dict[str, Any]:
        p = self._committee(actor, pid, "decision.manage")
        decision = self.s.get(
            "SELECT * FROM decisions WHERE id=%s AND proposal_id=%s", (did, pid)
        )
        if not decision:
            raise DomainError(404, "Решение по этой заявке не найдено")
        if decision["published_at"]:
            return dict(decision)
        if p["status"] != "decision_pending" or p["version"] != decision["version"]:
            raise DomainError(409, "Нет решения, ожидающего публикации")
        outcome = decision["outcome"]
        published, deadline = cfp.now(), None
        if outcome == "accepted":
            self._require_reservation(p)
            days = self.round(p["round_id"])["confirmation_days"]
            if not days:
                raise DomainError(
                    409, "Укажите срок подтверждения участия в настройках раунда"
                )
            deadline = (
                datetime.fromisoformat(published) + timedelta(days=days)
            ).isoformat()
            state = "awaiting_confirmation"
        else:
            self._remove_assignment(pid)
            state = (
                "awaiting_revision"
                if outcome == "revision_requested"
                else "compensated"
            )
        self.s.db.execute(
            "UPDATE decisions SET published_at=%s WHERE id=%s", (published, did)
        )
        self.s.db.execute(
            """UPDATE proposals SET status=%s,confirmation_deadline=%s,updated_at=%s
                          WHERE id=%s""",
            (outcome, deadline, published, pid),
        )
        self.s.db.execute(
            "INSERT INTO notifications(decision_id,status) VALUES(%s,'pending')", (did,)
        )
        self._event(
            pid, "talk.decision_published", state, decision_id=did, outcome=outcome
        )
        return {
            **dict(decision),
            "published_at": published,
            "email_status": "pending",
            "confirmation_deadline": deadline,
        }

    @command
    def retry_email(self, actor: Principal, did: str) -> dict[str, Any]:
        notification = self.s.get(
            """SELECT n.*,d.proposal_id FROM notifications n
            JOIN decisions d ON d.id=n.decision_id WHERE n.decision_id=%s""",
            (did,),
        )
        if not notification:
            raise DomainError(404, "Уведомление не найдено")
        self._committee(actor, notification["proposal_id"], "notification.retry")
        self.s.db.execute(
            """UPDATE notifications SET status='pending',next_attempt_at=NULL
                          WHERE decision_id=%s AND status='failed'""",
            (did,),
        )
        return self._notification(
            self.s.one("SELECT * FROM notifications WHERE decision_id=%s", (did,))
        )
