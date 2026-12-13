"""Conference talk selection. Every command uses the same transaction as its outbox."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Any

import domain_schema


def now() -> str:
    return datetime.now(UTC).isoformat()


class DomainError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class Principal(str):
    """Authenticated subject plus edition-scoped JWT permission claims."""

    def __new__(cls, user_id: str, permissions: list[dict]):
        instance = super().__new__(cls, user_id)
        instance.permissions = permissions
        return instance

    def has(self, permission: str, edition_id: str | None = None) -> bool:
        return any(
            p.get("name") == permission
            and (
                p.get("edition_id") == "*"
                or edition_id is None
                or p.get("edition_id") == edition_id
            )
            for p in self.permissions
        )


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or os.getenv("DATABASE_PATH", "./data/cfp.sqlite3")
        self.lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        with self.atomic():
            domain_schema.initialize(self.db)

    @contextmanager
    def atomic(self):
        """Serialize checks and writes. HTTP commands and worker acks may nest."""
        with self.lock:
            nested = self.db.in_transaction
            name = "sp_" + uuid.uuid4().hex if nested else None
            self.db.execute(f"SAVEPOINT {name}" if nested else "BEGIN IMMEDIATE")
            try:
                yield
                if nested:
                    self.db.execute(f"RELEASE {name}")
                else:
                    self.db.commit()
            except BaseException:
                if nested:
                    self.db.execute(f"ROLLBACK TO {name}")
                    self.db.execute(f"RELEASE {name}")
                else:
                    self.db.rollback()
                raise

    def get(self, sql: str, args: tuple = ()):
        with self.lock:
            return self.db.execute(sql, args).fetchone()

    def all(self, sql: str, args: tuple = ()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def emit(self, kind: str, payload: dict[str, Any]) -> str:
        event_id = str(uuid.uuid4())
        self.db.execute(
            "INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,?,?,?)",
            (event_id, kind, json.dumps(payload, ensure_ascii=False), now()),
        )
        return event_id

    def proposal(self, pid: str):
        p = self.get("SELECT * FROM proposals WHERE id=?", (pid,))
        if not p:
            raise DomainError(404, "Заявка не найдена")
        return p


def command(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.s.atomic():
            return method(self, *args, **kwargs)

    return wrapped


TEXT_FIELDS = {
    "title": "название",
    "abstract": "тезисы",
    "public_description": "публичное описание",
    "audience": "аудитория",
    "benefit": "практическая польза",
    "format": "формат",
    "language": "язык",
}
CONTENT_FIELDS = (*TEXT_FIELDS, "duration_minutes", "authors", "committee_notes")
REVIEWABLE = ("submitted", "in_review")
EDITABLE = ("draft", *REVIEWABLE, "revision_requested")
WITHDRAWABLE = (*EDITABLE, "revision_pending")


class CFP:
    def __init__(self, store: Store):
        self.s = store

    # Rounds and deadlines
    @command
    def open_round(
        self,
        actor: str,
        edition_id: str,
        deadline: str,
        criteria: list[str],
        min_reviews: int,
        confirmation_days: int,
        title: str = "",
    ):
        self.require_permission(actor, "round.manage", edition_id)
        if not edition_id.strip():
            raise DomainError(400, "Укажите выпуск конференции")
        if not criteria or any(not isinstance(c, str) or not c.strip() for c in criteria):
            raise DomainError(400, "Укажите критерии оценки")
        criteria = [c.strip() for c in criteria]
        if len(set(criteria)) != len(criteria):
            raise DomainError(400, "Критерии оценки не должны повторяться")
        if type(min_reviews) is not int or min_reviews < 1:
            raise DomainError(400, "Минимальное число рецензий должно быть положительным")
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
                VALUES(?,?,?,?,?,'open',?,?,?)""",
                (
                    rid,
                    edition_id,
                    deadline,
                    json.dumps(criteria),
                    min_reviews,
                    now(),
                    confirmation_days,
                    title,
                ),
            )
        except sqlite3.IntegrityError as error:
            raise DomainError(409, "Для этого выпуска уже существует раунд отбора") from error
        self.s.emit(
            "round.opened", {"round_id": rid, "edition_id": edition_id, "deadline": deadline}
        )
        return {**dict(self.round(rid)), "criteria": criteria}

    @staticmethod
    def _check_days(days):
        if type(days) is not int or days < 1:
            raise DomainError(400, "Срок подтверждения должен составлять хотя бы один день")
        try:
            datetime.fromisoformat(now()) + timedelta(days=days)
        except OverflowError as error:
            raise DomainError(400, "Указан слишком большой срок подтверждения") from error

    @command
    def set_confirmation_days(self, actor: str, rid: str, days: int):
        r = self.round(rid)
        self.require_permission(actor, "round.manage", r["edition_id"])
        self._check_days(days)
        t = now()
        deadline = (datetime.fromisoformat(t) + timedelta(days=days)).isoformat()
        self.s.db.execute("UPDATE rounds SET confirmation_days=? WHERE id=?", (days, rid))
        assigned = self.s.db.execute(
            """UPDATE proposals SET confirmation_deadline=?,updated_at=?
               WHERE round_id=? AND status='accepted' AND confirmation_deadline IS NULL""",
            (deadline, t, rid),
        ).rowcount
        return {"id": rid, "confirmation_days": days, "assigned_deadlines": assigned}

    @command
    def close_round(self, actor: str, rid: str):
        r = self.round(rid)
        self.require_permission(actor, "round.manage", r["edition_id"])
        self._close(r)
        return {"id": rid, "status": "closed"}

    def _close(self, r):
        changed = self.s.db.execute(
            "UPDATE rounds SET status='closed' WHERE id=? AND status='open'", (r["id"],)
        ).rowcount
        if changed:
            self.s.emit(
                "round.closed",
                {"round_id": r["id"], "edition_id": r["edition_id"], "deadline": r["deadline"]},
            )

    @staticmethod
    def _open(r):
        return r["status"] == "open" and datetime.fromisoformat(
            r["deadline"]
        ) > datetime.fromisoformat(now())

    @command
    def tick(self):
        t = datetime.fromisoformat(now())
        due = [
            r
            for r in self.s.all("SELECT * FROM rounds WHERE status='open'")
            if datetime.fromisoformat(r["deadline"]) <= t
        ]
        for r in due:
            self._close(r)
        return {"closed": len(due), "expired": self._expire(t)}

    @command
    def expire_confirmations(self, actor: str, edition_id: str):
        self.require_permission(actor, "participation.expire", edition_id)
        return {"expired": self._expire(datetime.fromisoformat(now()), edition_id)}

    def _expire(self, t, edition_id=None):
        rows = self.s.all(
            """SELECT p.id,p.confirmation_deadline FROM proposals p
            JOIN rounds r ON r.id=p.round_id WHERE p.status='accepted'
            AND p.confirmation_deadline IS NOT NULL AND (? IS NULL OR r.edition_id=?)""",
            (edition_id, edition_id),
        )
        expired = 0
        for row in rows:
            if datetime.fromisoformat(row["confirmation_deadline"]) <= t:
                self._compensate(row["id"], "not_confirmed", "speaker.confirmation_expired")
                expired += 1
        return expired

    # Submission and append-only proposal snapshots
    @command
    def create(self, actor: str, round_id: str, data: dict):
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
        pid, t = str(uuid.uuid4()), now()
        self.s.db.execute(
            """INSERT INTO proposals
            (id,round_id,speaker_id,status,version,created_at,updated_at,approved_version)
            VALUES(?,?,?,'draft',1,?,?,1)""",
            (pid, round_id, actor, t, t),
        )
        self.save_version(pid, 1, content)
        return self.detail(pid, actor, "speaker")

    @command
    def submit(self, actor: str, pid: str):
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
    def edit(self, actor: str, pid: str, data: dict):
        p = self.owned(pid, actor, "proposal.edit")
        if p["status"] not in EDITABLE:
            raise DomainError(409, "Сейчас эту заявку нельзя редактировать")
        late = not self._open(self.round(p["round_id"]))
        if late and p["status"] == "draft":
            raise DomainError(409, "Приём заявок закрыт")
        base = p["approved_version"]
        content = self._content(pid, base)
        # Omitted fields, especially hidden committee_notes, always survive a patch.
        content.update({k: data[k] for k in CONTENT_FIELDS if k in data})
        self.validate_content(content, actor, complete=p["status"] != "draft")
        v = self.s.get("SELECT MAX(version)+1 n FROM versions WHERE proposal_id=?", (pid,))["n"]
        self.save_version(pid, v, content, base, p["status"] if late else None)
        # Even a subsequently rejected snapshot creates a lasting author conflict.
        for reviewer in content["authors"]:
            self._remove_assignment(pid, reviewer)
        status = "revision_pending" if late else p["status"]
        if status == "in_review":
            status = self._review_status(pid)
        self.s.db.execute(
            """UPDATE proposals SET version=?,approved_version=?,status=?,updated_at=?
                          WHERE id=?""",
            (v, base if late else v, status, now(), pid),
        )
        if late:
            self._event(pid, "talk.revision_proposed", "awaiting_revision_approval")
        elif status != "draft":
            self._event(pid, "talk.updated", self._review_state(pid))
        return self.detail(pid, actor, "speaker")

    @command
    def approve_revision(self, actor: str, pid: str, approved: bool):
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
            "UPDATE versions SET approval=? WHERE proposal_id=? AND version=?",
            (result, pid, p["version"]),
        )
        self.s.db.execute(
            """UPDATE proposals SET version=?,approved_version=?,status=?,updated_at=?
                          WHERE id=?""",
            (version, version, status, now(), pid),
        )
        if not approved:
            state = (
                "awaiting_revision" if status == "revision_requested" else self._review_state(pid)
            )
        self._event(pid, event, state, version=p["version"])
        return {"id": pid, "status": status, "version": version}

    @command
    def withdraw(self, actor: str, pid: str):
        p = self.owned(pid, actor, "proposal.withdraw")
        if p["status"] not in WITHDRAWABLE:
            raise DomainError(
                409, "После решения заявку отозвать нельзя. Для принятого доклада выберите отказ"
            )
        self._compensate(pid, "withdrawn", "talk.withdrawn")
        return {"id": pid, "status": "withdrawn"}

    @staticmethod
    def validate_content(data: dict, actor: str, complete: bool = True):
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
            raise DomainError(400, "Длительность должна быть целым положительным числом минут")
        if complete:
            missing = [label for key, label in TEXT_FIELDS.items() if not data[key].strip()]
            if duration is None:
                missing.append("длительность")
            if actor not in authors:
                missing.append("основной спикер в списке авторов")
            if missing:
                raise DomainError(400, "Заполните обязательные поля — " + ", ".join(missing))

    def save_version(self, pid, v, data, base=None, previous_status=None):
        self.s.db.execute(
            """INSERT INTO versions
            (proposal_id,version,title,abstract,public_description,committee_notes,authors,created_at,
             audience,benefit,format,duration_minutes,language,approval,base_version,previous_status)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                pid,
                v,
                data["title"],
                data["abstract"],
                data["public_description"],
                data["committee_notes"],
                json.dumps(data["authors"]),
                now(),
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

    def _content(self, pid, version):
        v = self.version(pid, version)
        return {**{k: v[k] for k in CONTENT_FIELDS}, "authors": json.loads(v["authors"])}

    # Assignments, reviews and versioned discussion
    @command
    def assign(self, actor: str, pid: str, reviewer: str):
        p = self._committee(actor, pid, "review.assignment.manage")
        if p["status"] not in REVIEWABLE:
            raise DomainError(409, "Заявка не находится на рецензировании")
        if not reviewer.strip():
            raise DomainError(400, "Выберите рецензента")
        if self.is_author(reviewer, pid):
            raise DomainError(409, "Автор любой версии заявки не может быть её рецензентом")
        if self._conflict(pid, reviewer):
            raise DomainError(409, "Рецензент сообщил о конфликте интересов")
        changed = self.s.db.execute(
            """INSERT INTO assignments VALUES(?,?,'assigned',?)
            ON CONFLICT(proposal_id,reviewer_id) DO UPDATE SET status='assigned',assigned_at=excluded.assigned_at
            WHERE status='removed'""",
            (pid, reviewer, now()),
        ).rowcount
        if changed:
            self._status(pid, "in_review")
            self._event(pid, "talk.reviewer_assigned", self._review_state(pid))
        return {"proposal_id": pid, "reviewer_id": reviewer, "status": "assigned"}

    @command
    def unassign(self, actor: str, pid: str, reviewer: str):
        p = self._committee(actor, pid, "review.assignment.manage")
        if p["status"] not in REVIEWABLE:
            raise DomainError(409, "Назначение нельзя изменить на этом этапе")
        if not self._remove_assignment(pid, reviewer):
            raise DomainError(404, "Активное назначение не найдено")
        self._status(pid, self._review_status(pid))
        self._event(pid, "talk.reviewer_removed", self._review_state(pid))
        return {"proposal_id": pid, "reviewer_id": reviewer, "status": "removed"}

    def _remove_assignment(self, pid, reviewer=None):
        return self.s.db.execute(
            """UPDATE assignments SET status='removed' WHERE proposal_id=?
            AND status='assigned' AND (? IS NULL OR reviewer_id=?)""",
            (pid, reviewer, reviewer),
        ).rowcount

    def _review_status(self, pid):
        assigned = self.s.get(
            "SELECT 1 FROM assignments WHERE proposal_id=? AND status='assigned'", (pid,)
        )
        return "in_review" if assigned else "submitted"

    def _review_state(self, pid):
        if self._review_status(pid) == "submitted":
            return "awaiting_review"
        r = self.round(self.s.proposal(pid)["round_id"])
        return "awaiting_decision" if self._completed(pid) >= r["min_reviews"] else "reviewing"

    @command
    def conflict(self, actor: str, pid: str, reason: str):
        p = self.s.proposal(pid)
        self.require_permission(actor, "review.submit", self.round(p["round_id"])["edition_id"])
        self.assignment(pid, actor)
        if p["status"] != "in_review":
            raise DomainError(409, "Рецензирование приостановлено или завершено")
        if not reason.strip():
            raise DomainError(400, "Укажите причину самоотвода")
        self.s.db.execute("INSERT INTO conflicts VALUES(?,?,?)", (pid, actor, reason))
        self._remove_assignment(pid, actor)
        self._status(pid, self._review_status(pid))
        self._event(pid, "talk.conflict_recorded", self._review_state(pid))
        return {"status": "conflict_recorded"}

    @command
    def review(self, actor: str, pid: str, scores: dict, justification: str):
        p = self.s.proposal(pid)
        r = self.round(p["round_id"])
        self.require_permission(actor, "review.submit", r["edition_id"])
        self.assignment(pid, actor)
        if p["status"] != "in_review":
            raise DomainError(409, "Рецензирование приостановлено или завершено")
        problem = self._review_problem(scores, justification, set(json.loads(r["criteria"])))
        if problem:
            raise DomainError(400, problem)
        self.s.db.execute(
            """INSERT INTO reviews VALUES(?,?,?,?,?,?)
            ON CONFLICT(proposal_id,reviewer_id,version) DO UPDATE SET
            scores=excluded.scores,justification=excluded.justification,created_at=excluded.created_at""",
            (pid, actor, p["version"], json.dumps(scores), justification, now()),
        )
        self._event(pid, "talk.reviewed", self._review_state(pid))
        return {"proposal_id": pid, "version": p["version"], "status": "reviewed"}

    @staticmethod
    def _review_problem(scores, justification, criteria):
        if not isinstance(scores, dict) or not scores or scores.keys() != criteria:
            return "Оцените все критерии раунда"
        if any(type(value) is not int or not 1 <= value <= 5 for value in scores.values()):
            return "Оценка должна быть целым числом от 1 до 5"
        if not isinstance(justification, str) or not justification.strip():
            return "Обоснуйте оценку"
        return None

    @staticmethod
    def _stored_scores(raw):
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

    def _reviews(self, pid, reviewer=None):
        # The coordinator's counter and the decision gate must agree. Keep the
        # original assessment even after recusal or removal for the audit trail.
        rows = self.s.all(
            """SELECT r.reviewer_id,r.version,r.scores,r.justification,r.created_at,
            (r.version=p.version AND a.status='assigned' AND c.reviewer_id IS NULL
             AND r.reviewer_id<>p.speaker_id AND NOT EXISTS (
                 SELECT 1 FROM versions v,json_each(v.authors) author
                 WHERE v.proposal_id=p.id AND author.value=r.reviewer_id)) AS counted
            FROM reviews r JOIN proposals p ON p.id=r.proposal_id
            LEFT JOIN assignments a ON a.proposal_id=r.proposal_id AND a.reviewer_id=r.reviewer_id
            LEFT JOIN conflicts c ON c.proposal_id=r.proposal_id AND c.reviewer_id=r.reviewer_id
            WHERE r.proposal_id=? AND (? IS NULL OR r.reviewer_id=?) ORDER BY r.created_at""",
            (pid, reviewer, reviewer),
        )
        if not rows:
            return []
        criteria = set(json.loads(self.round(self.s.proposal(pid)["round_id"])["criteria"]))
        result = []
        for row in rows:
            scores = self._stored_scores(row["scores"])
            valid = self._review_problem(scores, row["justification"], criteria) is None
            result.append(
                {**dict(row), "scores": scores, "counted": bool(row["counted"]) and valid}
            )
        return result

    def _completed(self, pid):
        return sum(review["counted"] for review in self._reviews(pid))

    @command
    def message(self, actor: str, pid: str, body: str, visibility: str, version: int | None = None):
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
            "INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
            (mid, pid, v, actor, visibility, body, now()),
        )
        return {"id": mid, "version": v, "visibility": visibility}

    # Committee decision and publication are distinct commands.
    @command
    def decide(self, actor: str, pid: str, outcome: str, feedback: str = ""):
        p = self._committee(actor, pid, "decision.manage")
        if outcome not in ("accepted", "rejected", "revision_requested"):
            raise DomainError(400, "Неизвестный вариант решения")
        if p["status"] not in REVIEWABLE:
            raise DomainError(409, "Сейчас решение по этой заявке принять нельзя")
        r = self.round(p["round_id"])
        if self._open(r):
            raise DomainError(409, "Сначала закройте приём заявок")
        self._close(r)
        if self._completed(pid) < r["min_reviews"]:
            raise DomainError(409, "Недостаточно действующих рецензий на эту версию")
        if outcome == "accepted":
            self._reserve(p)
        t, did = now(), str(uuid.uuid4())
        self.s.db.execute(
            """INSERT INTO decisions
            (id,proposal_id,version,outcome,speaker_feedback,created_at,previous_status)
            VALUES(?,?,?,?,?,?,?)""",
            (did, pid, p["version"], outcome, feedback, t, p["status"]),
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

    def _reserve(self, p):
        # Also check legacy acceptances in case v1 had several for one speaker.
        occupied = self.s.get(
            """SELECT 1 FROM proposals p LEFT JOIN sagas s ON s.proposal_id=p.id
            WHERE p.round_id=? AND p.speaker_id=?
            AND (p.status IN ('accepted','confirmed') OR s.state='releasing_slot')""",
            (p["round_id"], p["speaker_id"]),
        )
        if (
            occupied
            or not self.s.db.execute(
                "INSERT OR IGNORE INTO accepted_slots VALUES(?,?,?)",
                (p["round_id"], p["speaker_id"], p["id"]),
            ).rowcount
        ):
            raise DomainError(
                409, "В этом выпуске можно принять только один доклад основного спикера"
            )

    @command
    def publish(self, actor: str, pid: str, did: str):
        p = self._committee(actor, pid, "decision.manage")
        decision = self.s.get("SELECT * FROM decisions WHERE id=? AND proposal_id=?", (did, pid))
        if not decision:
            raise DomainError(404, "Решение по этой заявке не найдено")
        if decision["published_at"]:
            return dict(decision)
        if p["status"] != "decision_pending" or p["version"] != decision["version"]:
            raise DomainError(409, "Нет решения, ожидающего публикации")
        outcome = decision["outcome"]
        published, deadline = now(), None
        if outcome == "accepted":
            days = self.round(p["round_id"])["confirmation_days"]
            if not days:
                raise DomainError(409, "Укажите срок подтверждения участия в настройках раунда")
            deadline = (datetime.fromisoformat(published) + timedelta(days=days)).isoformat()
            state = "awaiting_confirmation"
        else:
            self._remove_assignment(pid)
            state = "awaiting_revision" if outcome == "revision_requested" else "compensated"
        self.s.db.execute("UPDATE decisions SET published_at=? WHERE id=?", (published, did))
        self.s.db.execute(
            """UPDATE proposals SET status=?,confirmation_deadline=?,updated_at=?
                          WHERE id=?""",
            (outcome, deadline, published, pid),
        )
        self.s.db.execute(
            "INSERT INTO notifications(decision_id,status) VALUES(?,'pending')", (did,)
        )
        self._event(pid, "talk.decision_published", state, decision_id=did, outcome=outcome)
        return {
            **dict(decision),
            "published_at": published,
            "email_status": "pending",
            "confirmation_deadline": deadline,
        }

    @command
    def retry_email(self, actor: str, did: str):
        notification = self.s.get(
            """SELECT n.*,d.proposal_id FROM notifications n
            JOIN decisions d ON d.id=n.decision_id WHERE n.decision_id=?""",
            (did,),
        )
        if not notification:
            raise DomainError(404, "Уведомление не найдено")
        self._committee(actor, notification["proposal_id"], "notification.retry")
        self.s.db.execute(
            """UPDATE notifications SET status='pending',next_attempt_at=NULL
                          WHERE decision_id=? AND status='failed'""",
            (did,),
        )
        return dict(self.s.get("SELECT * FROM notifications WHERE decision_id=?", (did,)))

    # Participation and durable orchestration
    @command
    def confirm(self, actor: str, pid: str):
        p = self.owned(pid, actor, "participation.confirm")
        if p["status"] != "accepted":
            raise DomainError(
                409, "Подтвердить участие можно только после публикации положительного решения"
            )
        self._check_confirmation(p)
        self._status(pid, "confirmed")
        v = self.version(pid, p["version"])
        public = {
            key: v[key]
            for key in ("title", "public_description", "format", "duration_minutes", "language")
        }
        if not (v["format"] and v["duration_minutes"] and v["language"]):
            public["legacy"] = True
        self._event(pid, "speaker.participation_confirmed", "notifying", **public)
        return {"id": pid, "status": "confirmed"}

    @staticmethod
    def _check_confirmation(p):
        if p["confirmation_deadline"] and datetime.fromisoformat(
            p["confirmation_deadline"]
        ) <= datetime.fromisoformat(now()):
            raise DomainError(409, "Срок подтверждения участия истёк")

    @command
    def decline(self, actor: str, pid: str):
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

    def _compensate(self, pid, status, kind):
        self._remove_assignment(pid)
        self.s.db.execute("DELETE FROM accepted_slots WHERE proposal_id=?", (pid,))
        self._status(pid, status)
        self._event(pid, kind, "compensated")

    def _status(self, pid, status):
        self.s.db.execute(
            "UPDATE proposals SET status=?,updated_at=? WHERE id=?", (status, now(), pid)
        )

    def _event(self, pid, kind, state, **fields):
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

    def _step(self, pid, version, step, state, event_id=None):
        t = now()
        pivot = t if step == "speaker.participation_confirmed" else None
        self.s.db.execute(
            """INSERT INTO sagas(proposal_id,state,pivot_at,updated_at) VALUES(?,?,?,?)
            ON CONFLICT(proposal_id) DO UPDATE SET state=excluded.state,
            pivot_at=COALESCE(sagas.pivot_at,excluded.pivot_at),updated_at=excluded.updated_at""",
            (pid, state, pivot, t),
        )
        self.s.db.execute(
            """INSERT INTO saga_steps(proposal_id,version,step,state,event_id,created_at)
                          VALUES(?,?,?,?,?,?)""",
            (pid, version, step, state, event_id, t),
        )

    @command
    def integration_completed(self, kind: str, payload: dict):
        """Called inside the worker transaction acknowledging all event consumers."""
        if kind not in (
            "speaker.participation_confirmed",
            "speaker.declined_after_confirmation",
            "program.slot_released",
        ):
            return
        pid = payload["proposal_id"]
        saga = self.s.get("SELECT state FROM sagas WHERE proposal_id=?", (pid,))
        if not saga:
            return
        state = saga["state"]
        version = self.s.proposal(pid)["version"]
        if kind == "speaker.participation_confirmed" and state in ("notifying", "releasing_slot"):
            # A decline may have arrived while delivery of confirmation was retried.
            if not self.s.get(
                """SELECT 1 FROM saga_steps WHERE proposal_id=?
                              AND step='confirmation_delivered'""",
                (pid,),
            ):
                self._step(
                    pid,
                    version,
                    "confirmation_delivered",
                    "completed" if state == "notifying" else state,
                )
        elif kind == "speaker.declined_after_confirmation" and state == "releasing_slot":
            self.s.db.execute("DELETE FROM accepted_slots WHERE proposal_id=?", (pid,))
            self._event(pid, "program.slot_released", "notifying_release")
        elif kind == "program.slot_released" and state == "notifying_release":
            self._step(pid, version, "slot_release_delivered", "compensated")

    def saga(self, pid: str):
        row = self.s.get("SELECT * FROM sagas WHERE proposal_id=?", (pid,))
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
                           WHERE proposal_id=? ORDER BY id""",
            (pid,),
        )
        return {**dict(row), "steps": [dict(step) for step in steps]}

    # Views and access rules
    def _discussion_versions(self, p):
        """Only snapshots shared with the committee may be discussed.

        A legacy proposal could revert to draft between submissions. Do not
        infer visibility of intermediate snapshots from a range of numbers.
        """
        if self._private_draft(p):
            return set()
        pid = p["id"]
        rows = self.s.all(
            """SELECT version FROM saga_steps WHERE proposal_id=? AND step IN
                    ('talk.submitted','legacy_submitted','talk.updated','talk.revision_proposed',
                     'talk.revision_approved','talk.revision_rejected')
               UNION SELECT version FROM decisions WHERE proposal_id=?
               UNION SELECT version FROM versions WHERE proposal_id=? AND previous_status IS NOT NULL""",
            (pid, pid, pid),
        )
        # Older stores may lack a submission event. Keep the active proposal
        # and the agreed basis for a pending revision available for comparison.
        return {p["version"], p["approved_version"], *(row["version"] for row in rows)}

    def detail(self, pid: str, actor: str, role: str):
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

        out = {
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
        for v in self.s.all("SELECT * FROM versions WHERE proposal_id=? ORDER BY version", (pid,)):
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
            FROM messages WHERE proposal_id=? AND (visibility='speaker' OR ?<>'speaker')
            ORDER BY created_at""",
                (pid, role),
            )
            if x["version"] in shared
        ]
        if role == "speaker" and p["status"] == "decision_pending":
            pending = self.s.get(
                """SELECT previous_status FROM decisions WHERE proposal_id=?
                                 AND published_at IS NULL""",
                (pid,),
            )
            out["status"] = pending["previous_status"]
            out["changes_locked"] = True
        if role in ("speaker", "coordinator"):
            out["decisions"] = [
                dict(x)
                for x in self.s.all(
                    """SELECT id,version,outcome,speaker_feedback,
                created_at,published_at FROM decisions WHERE proposal_id=?
                AND (published_at IS NOT NULL OR ?='coordinator') ORDER BY created_at""",
                    (pid, role),
                )
            ]
        if role in ("reviewer", "coordinator"):
            reviews = self._reviews(pid, actor if role == "reviewer" else None)
            out["reviews"] = [review for review in reviews if review["version"] in shared]
        if role == "coordinator":
            out["completed_reviews"] = sum(review["counted"] for review in out["reviews"])
            out["assignments"] = [
                dict(x)
                for x in self.s.all(
                    """SELECT reviewer_id,status,assigned_at
                FROM assignments WHERE proposal_id=? ORDER BY assigned_at""",
                    (pid,),
                )
            ]
            out["conflicts"] = [
                dict(x)
                for x in self.s.all(
                    """SELECT reviewer_id,reason FROM conflicts
                WHERE proposal_id=?""",
                    (pid,),
                )
            ]
            out["notifications"] = [
                dict(x)
                for x in self.s.all(
                    """SELECT n.* FROM notifications n
                JOIN decisions d ON d.id=n.decision_id WHERE d.proposal_id=? ORDER BY d.created_at""",
                    (pid,),
                )
            ]
            out["saga"] = self.saga(pid)
        return out

    def list_for(self, actor: str, role: str):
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

    @staticmethod
    def require_permission(actor, permission, edition_id):
        if not isinstance(actor, Principal) or not actor.has(permission, edition_id):
            raise DomainError(403, "Недостаточно прав для этого выпуска конференции")

    def owned(self, pid, actor, permission="proposal.submit"):
        p = self.s.proposal(pid)
        edition = self.round(p["round_id"])["edition_id"]
        if p["speaker_id"] != actor:
            raise DomainError(403, "Действие доступно только основному спикеру")
        self.require_permission(actor, permission, edition)
        return p

    def _committee(self, actor, pid, permission):
        p = self.s.proposal(pid)
        self.require_permission(actor, permission, self.round(p["round_id"])["edition_id"])
        if self.is_author(actor, pid) or self._conflict(pid, actor):
            raise DomainError(
                403, "Автор или участник с конфликтом интересов исключён из рассмотрения"
            )
        self._require_submitted(p)
        return p

    def _private_draft(self, p):
        return p["status"] == "draft" or (
            p["status"] == "withdrawn"
            and not self.s.get(
                """SELECT 1 FROM saga_steps WHERE proposal_id=? AND version=?
                   AND step IN ('talk.submitted','legacy_submitted','talk.updated',
                                'talk.revision_proposed','talk.revision_approved','talk.revision_rejected')""",
                (p["id"], p["version"]),
            )
        )

    def _require_submitted(self, p):
        if self._private_draft(p):
            raise DomainError(403, "Черновик доступен только спикеру")

    def is_author(self, actor, pid):
        p = self.s.proposal(pid)
        return str(actor) == p["speaker_id"] or bool(
            self.s.get(
                """SELECT 1 FROM versions v,
            json_each(v.authors) author WHERE v.proposal_id=? AND author.value=?""",
                (pid, str(actor)),
            )
        )

    def _conflict(self, pid, actor):
        return self.s.get(
            "SELECT 1 FROM conflicts WHERE proposal_id=? AND reviewer_id=?", (pid, actor)
        )

    def assignment(self, pid, actor):
        p = self.s.proposal(pid)
        self.require_permission(
            actor, "review.assignment.view", self.round(p["round_id"])["edition_id"]
        )
        if self.is_author(actor, pid) or self._conflict(pid, actor):
            raise DomainError(
                403, "Автор или участник с конфликтом интересов исключён из рассмотрения"
            )
        if not self.s.get(
            """SELECT 1 FROM assignments WHERE proposal_id=?
                          AND reviewer_id=? AND status='assigned'""",
            (pid, actor),
        ):
            raise DomainError(403, "Вы не назначены рецензентом этой заявки")

    def proposal(self, pid):
        return self.s.proposal(pid)

    def round(self, rid):
        r = self.s.get("SELECT * FROM rounds WHERE id=?", (rid,))
        if not r:
            raise DomainError(404, "Раунд не найден")
        return r

    def version(self, pid, n):
        v = self.s.get("SELECT * FROM versions WHERE proposal_id=? AND version=?", (pid, n))
        if not v:
            raise DomainError(404, "Версия заявки не найдена")
        return v
