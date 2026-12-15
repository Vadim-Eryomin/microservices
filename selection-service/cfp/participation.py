"""Participation and the pivot to the external Program."""

from __future__ import annotations

from typing import Any

from .db import command
from .identity import DomainError, Principal
from .workflow import Workflow


class Participation(Workflow):
    @command
    def confirm(self, actor: Principal, pid: str) -> dict[str, Any]:
        p = self.owned(pid, actor, "participation.confirm")
        if p["status"] != "accepted":
            raise DomainError(
                409,
                "Подтвердить участие можно только после публикации положительного решения",
            )
        self._check_confirmation(p)
        self._require_reservation(p)
        self._status(pid, "confirmed")
        v = self.version(pid, p["version"])
        public = {
            key: v[key]
            for key in (
                "title",
                "public_description",
                "format",
                "duration_minutes",
                "language",
            )
        }
        if not (v["format"] and v["duration_minutes"] and v["language"]):
            public["legacy"] = True
        self._event(pid, "speaker.participation_confirmed", "notifying", **public)
        return {"id": pid, "status": "confirmed"}

    @command
    def decline(self, actor: Principal, pid: str) -> dict[str, Any]:
        p = self.owned(pid, actor, "participation.decline")
        if p["status"] == "accepted":
            self._check_confirmation(p)
            status = "declined"
            self._compensate(pid, status, "speaker.declined")
        elif p["status"] == "confirmed":
            # The confirmation is the pivot. Program owns the slot from then
            # on, so retain the reservation until it acknowledges the release.
            status = "declined_after_confirmation"
            self._remove_assignment(pid)
            self._status(pid, status)
            self._event(pid, "speaker.declined_after_confirmation", "releasing_slot")
        else:
            raise DomainError(409, "Отказаться можно только от принятого доклада")
        return {"id": pid, "status": status}
