"""Append-only proposal versions and speaker lifecycle."""

from __future__ import annotations

import json
import uuid
from typing import Any

import cfp

from .constants import CONTENT_FIELDS, EDITABLE, TEXT_FIELDS, WITHDRAWABLE
from .db import command
from .identity import DomainError, Principal
from .views import ProposalViews


class Proposals(ProposalViews):
    @command
    def create(
        self, actor: Principal, round_id: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        r = self.round(round_id)
        self.require_permission(actor, "proposal.submit", r["edition_id"])
        if not self._open(r):
            raise DomainError(409, "Приём заявок закрыт")
        content = {
            **{k: "" for k in TEXT_FIELDS},
            "committee_notes": "",
            "authors": [str(actor)],
            "duration_minutes": None,
            **data,
        }
        self.validate_content(content, actor, complete=False)
        pid, t = str(uuid.uuid4()), cfp.now()
        self.s.db.execute(
            """INSERT INTO proposals
            (id,round_id,speaker_id,status,version,created_at,updated_at,approved_version)
            VALUES(%s,%s,%s,'draft',1,%s,%s,1)""",
            (pid, round_id, actor, t, t),
        )
        self.save_version(pid, 1, content)
        self._event(pid, "talk.draft_saved", "draft")
        return self.detail(pid, actor, "speaker")

    @command
    def submit(self, actor: Principal, pid: str) -> dict[str, Any]:
        p = self.owned(pid, actor)
        if p["status"] != "draft":
            raise DomainError(409, "Подать можно только черновик")
        if not self._open(self.round(p["round_id"])):
            raise DomainError(409, "Приём заявок закрыт")
        self.validate_content(self._content(pid, p["version"]), actor)
        self._status(pid, "submitted")
        self._event(pid, "talk.submitted", "awaiting_review")
        return {"id": pid, "status": "submitted"}

    @command
    def edit(self, actor: Principal, pid: str, data: dict[str, Any]) -> dict[str, Any]:
        p = self.owned(pid, actor, "proposal.edit")
        if p["status"] not in EDITABLE:
            raise DomainError(409, "Сейчас эту заявку нельзя редактировать")
        late = not self._open(self.round(p["round_id"]))
        if late and p["status"] == "draft":
            raise DomainError(409, "Приём заявок закрыт")
        base = p["approved_version"]
        previous = self._content(pid, base)
        # Omitted fields, especially hidden committee_notes, always survive a patch.
        content = {**previous, **{k: data[k] for k in CONTENT_FIELDS if k in data}}
        unchanged = content == previous
        self.validate_content(
            content, actor, complete=not unchanged and p["status"] != "draft"
        )
        if unchanged:
            return {**self.detail(pid, actor, "speaker"), "unchanged": True}
        v = self.s.one(
            "SELECT MAX(version)+1 n FROM versions WHERE proposal_id=%s", (pid,)
        )["n"]
        self.save_version(pid, v, content, base, p["status"] if late else None)
        # Even a subsequently rejected snapshot creates a lasting author conflict.
        for reviewer in content["authors"]:
            self._remove_assignment(pid, reviewer)
        status = "revision_pending" if late else p["status"]
        if status == "in_review":
            status = self._review_status(pid)
        self.s.db.execute(
            """UPDATE proposals SET version=%s,approved_version=%s,status=%s,updated_at=%s
                          WHERE id=%s""",
            (v, base if late else v, status, cfp.now(), pid),
        )
        if late:
            self._event(pid, "talk.revision_proposed", "awaiting_revision_approval")
        elif status == "draft":
            self._event(pid, "talk.draft_saved", "draft")
        else:
            self._event(pid, "talk.updated", self._review_state(pid))
        return self.detail(pid, actor, "speaker")

    @command
    def approve_revision(
        self, actor: Principal, pid: str, approved: bool
    ) -> dict[str, Any]:
        p = self._committee(actor, pid, "decision.manage")
        if p["status"] != "revision_pending":
            raise DomainError(409, "Нет версии, ожидающей согласования")
        proposed = self.version(pid, p["version"])
        if approved:
            self._remove_assignment(pid)
            version, status, state = p["version"], "submitted", "awaiting_review"
            event, result = "talk.revision_approved", "approved"
        else:
            version, status = p["approved_version"], proposed["previous_status"]
            if status == "in_review":
                status = self._review_status(pid)
            event, result = "talk.revision_rejected", "rejected"
        self.s.db.execute(
            "UPDATE versions SET approval=%s WHERE proposal_id=%s AND version=%s",
            (result, pid, p["version"]),
        )
        self.s.db.execute(
            """UPDATE proposals SET version=%s,approved_version=%s,status=%s,updated_at=%s
                          WHERE id=%s""",
            (version, version, status, cfp.now(), pid),
        )
        if not approved:
            state = (
                "awaiting_revision"
                if status == "revision_requested"
                else self._review_state(pid)
            )
        self._event(pid, event, state, version=p["version"])
        return {"id": pid, "status": status, "version": version}

    @command
    def withdraw(self, actor: Principal, pid: str) -> dict[str, Any]:
        p = self.owned(pid, actor, "proposal.withdraw")
        if p["status"] not in WITHDRAWABLE:
            raise DomainError(
                409,
                "После решения заявку отозвать нельзя. Для принятого доклада выберите отказ",
            )
        self._compensate(pid, "withdrawn", "talk.withdrawn")
        return {"id": pid, "status": "withdrawn"}

    @staticmethod
    def validate_content(
        data: dict[str, Any], actor: Principal, complete: bool = True
    ) -> None:
        for key in (*TEXT_FIELDS, "committee_notes"):
            if not isinstance(data[key], str):
                raise DomainError(400, "Текстовые поля должны содержать строки")
        authors = data["authors"]
        if not isinstance(authors, list) or any(
            not isinstance(a, str) or not a.strip() for a in authors
        ):
            raise DomainError(400, "Некорректный список авторов")
        if len(set(authors)) != len(authors):
            raise DomainError(400, "Автор не должен повторяться")
        duration = data["duration_minutes"]
        if duration is not None and (
            type(duration) is not int or duration < 1 or duration > 2**63 - 1
        ):
            raise DomainError(
                400, "Длительность должна быть целым положительным числом минут"
            )
        if complete:
            missing = [
                label for key, label in TEXT_FIELDS.items() if not data[key].strip()
            ]
            if duration is None:
                missing.append("длительность")
            if actor not in authors:
                missing.append("основной спикер в списке авторов")
            if missing:
                raise DomainError(
                    400, "Заполните обязательные поля — " + ", ".join(missing)
                )

    def save_version(
        self,
        pid: str,
        v: int,
        data: dict[str, Any],
        base: int | None = None,
        previous_status: str | None = None,
    ) -> None:
        self.s.db.execute(
            """INSERT INTO versions
            (proposal_id,version,title,abstract,public_description,committee_notes,authors,created_at,
             audience,benefit,format,duration_minutes,language,approval,base_version,previous_status)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                pid,
                v,
                data["title"],
                data["abstract"],
                data["public_description"],
                data["committee_notes"],
                json.dumps(data["authors"]),
                cfp.now(),
                data["audience"],
                data["benefit"],
                data["format"],
                data["duration_minutes"],
                data["language"],
                "pending" if previous_status else "approved",
                base,
                previous_status,
            ),
        )

    def _content(self, pid: str, version: int) -> dict[str, Any]:
        v = self.version(pid, version)
        return {
            **{k: v[k] for k in CONTENT_FIELDS},
            "authors": json.loads(v["authors"]),
        }
