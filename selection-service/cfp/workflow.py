"""Transactions, release compensation, event sequence and deadline guards."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import cfp

from .access import Access
from .db import Row, command
from .identity import DomainError


class Workflow(Access):
    @staticmethod
    def _open(r: Row) -> bool:
        return r["status"] == "open" and datetime.fromisoformat(
            r["deadline"]
        ) > datetime.fromisoformat(cfp.now())

    def _close(self, r: Row) -> None:
        changed = self.s.db.execute(
            "UPDATE rounds SET status='closed' WHERE id=%s AND status='open'",
            (r["id"],),
        ).rowcount
        if changed:
            self.s.emit(
                "round.closed",
                {
                    "round_id": r["id"],
                    "edition_id": r["edition_id"],
                    "deadline": r["deadline"],
                },
            )

    def _remove_assignment(self, pid: str, reviewer: str | None = None) -> int:
        return self.s.db.execute(
            """UPDATE assignments SET status='removed' WHERE proposal_id=%s
            AND status='assigned' AND (%s::text IS NULL OR reviewer_id=%s)""",
            (pid, reviewer, reviewer),
        ).rowcount

    def _active_acceptances(self, p: Row) -> list[Row]:
        return self.s.all(
            """SELECT proposal_id AS id,status FROM active_acceptances
               WHERE round_id=%s AND speaker_id=%s ORDER BY proposal_id""",
            (p["round_id"], p["speaker_id"]),
        )

    def _require_reservation(self, p: Row) -> None:
        # A legacy database may contain two acceptances despite one slot row.
        # Re-read both sources under the transaction-scoped shard lock.
        active = self._active_acceptances(p)
        if (
            len(active) != 1
            or active[0]["id"] != p["id"]
            or not self.s.get(
                """SELECT 1 FROM accepted_slots
               WHERE round_id=%s AND speaker_id=%s AND proposal_id=%s""",
                (p["round_id"], p["speaker_id"], p["id"]),
            )
        ):
            raise DomainError(409, "Обратитесь в комитет для проверки резерва доклада")

    def _release_reservation(self, pid: str) -> None:
        removed = self.s.db.execute(
            "DELETE FROM accepted_slots WHERE proposal_id=%s", (pid,)
        ).rowcount
        if removed:
            # A speaker can decline one of two legacy acceptances without PC
            # intervention. Keep the remaining acceptance reserved.
            p = self.s.proposal(pid)
            self.s.db.execute(
                """INSERT INTO accepted_slots(round_id,speaker_id,proposal_id)
                   SELECT round_id,speaker_id,proposal_id FROM active_acceptances
                   WHERE round_id=%s AND speaker_id=%s
                   ORDER BY status='accepted',proposal_id LIMIT 1""",
                (p["round_id"], p["speaker_id"]),
            )

    @staticmethod
    def _check_confirmation(p: Row) -> None:
        if p["confirmation_deadline"] and datetime.fromisoformat(
            p["confirmation_deadline"]
        ) <= datetime.fromisoformat(cfp.now()):
            raise DomainError(409, "Срок подтверждения участия истёк")

    def _compensate(self, pid: str, status: str, kind: str) -> None:
        self._remove_assignment(pid)
        self._status(pid, status)
        self._event(pid, kind, "compensated")
        self._release_reservation(pid)

    def _status(self, pid: str, status: str) -> None:
        self.s.db.execute(
            "UPDATE proposals SET status=%s,updated_at=%s WHERE id=%s",
            (status, cfp.now(), pid),
        )

    def _event(self, pid: str, kind: str, state: str, **fields: Any) -> None:
        p = self.s.proposal(pid)
        payload = {
            "proposal_id": pid,
            "version": p["version"],
            "speaker_id": p["speaker_id"],
            "edition_id": self.round(p["round_id"])["edition_id"],
            **fields,
        }
        event_id = self.s.emit(kind, payload)
        self._step(pid, payload["version"], kind, state, event_id)

    def _step(
        self, pid: str, version: int, step: str, state: str, event_id: str | None = None
    ) -> None:
        t = cfp.now()
        pivot = t if step == "speaker.participation_confirmed" else None
        self.s.db.execute(
            """INSERT INTO sagas(proposal_id,state,pivot_at,updated_at) VALUES(%s,%s,%s,%s)
            ON CONFLICT(proposal_id) DO UPDATE SET state=excluded.state,
            pivot_at=COALESCE(sagas.pivot_at,excluded.pivot_at),updated_at=excluded.updated_at""",
            (pid, state, pivot, t),
        )
        self.s.db.execute(
            """INSERT INTO saga_steps(proposal_id,version,step,state,event_id,created_at)
                          VALUES(%s,%s,%s,%s,%s,%s)""",
            (pid, version, step, state, event_id, t),
        )

    @command
    def integration_completed(self, kind: str, payload: dict[str, Any]) -> None:
        """Called inside the worker transaction acknowledging all event consumers."""
        if kind not in (
            "speaker.participation_confirmed",
            "speaker.declined_after_confirmation",
            "program.slot_released",
        ):
            return
        pid = payload["proposal_id"]
        saga = self.s.get("SELECT state FROM sagas WHERE proposal_id=%s", (pid,))
        if not saga:
            return
        state = saga["state"]
        version = self.s.proposal(pid)["version"]
        if kind == "speaker.participation_confirmed" and state in (
            "notifying",
            "releasing_slot",
        ):
            # A decline may have arrived while delivery of confirmation was retried.
            if not self.s.get(
                """SELECT 1 FROM saga_steps WHERE proposal_id=%s
                              AND step='confirmation_delivered'""",
                (pid,),
            ):
                self._step(
                    pid,
                    version,
                    "confirmation_delivered",
                    "completed" if state == "notifying" else state,
                )
        elif (
            kind == "speaker.declined_after_confirmation" and state == "releasing_slot"
        ):
            self._event(pid, "program.slot_released", "notifying_release")
            self._release_reservation(pid)
        elif kind == "program.slot_released" and state == "notifying_release":
            self._step(pid, version, "slot_release_delivered", "compensated")

    def saga(self, pid: str) -> dict[str, Any]:
        row = self.s.get("SELECT * FROM sagas WHERE proposal_id=%s", (pid,))
        if not row:
            p = self.s.proposal(pid)
            return {
                "proposal_id": pid,
                "state": "draft",
                "pivot_at": None,
                "updated_at": p["updated_at"],
                "steps": [],
            }
        steps = self.s.all(
            """SELECT version,step,state,event_id,created_at FROM saga_steps
                           WHERE proposal_id=%s ORDER BY id""",
            (pid,),
        )
        return {**dict(row), "steps": [dict(step) for step in steps]}
