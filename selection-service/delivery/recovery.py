"""Recover quarantined records from the original command and saga journal."""

from __future__ import annotations

import json

from cfp import CFP, DomainError, Row, Store

from .contracts import (
    CONFIRMED,
    DECLINED,
    INVALID,
    RELEASED,
    Event,
    _envelope,
    _validated,
)


def _restore_event(s: Store, source: Row) -> Event:
    """Rebuild mandatory steps from the exact version, including pre-upgrade DLQ rows."""
    step = s.get(
        """SELECT h.proposal_id,h.version,h.step,p.speaker_id,r.edition_id,w.state,
                  v.title,v.public_description,v.format,v.duration_minutes,v.language
        FROM saga_steps h JOIN proposals p ON p.id=h.proposal_id
        JOIN sagas w ON w.proposal_id=p.id JOIN rounds r ON r.id=p.round_id
        JOIN versions v ON v.proposal_id=p.id AND v.version=h.version
        WHERE h.event_id=%s AND h.step=%s
          AND h.version=p.approved_version AND v.approval='approved'""",
        (source["id"], source["kind"]),
    )
    kind = source["kind"]
    if kind not in (CONFIRMED, DECLINED, RELEASED):
        return _envelope(s, source)
    if not step:
        # Legacy events may predate the step journal. Use a valid persisted
        # source only if identity and version agree with the historical slot.
        prior = _envelope(s, source)
        _validated(prior)
        payload = prior["payload"]
        step = s.get(
            """SELECT p.id AS proposal_id,v.version,p.speaker_id,r.edition_id,w.state,
                      v.title,v.public_description,v.format,v.duration_minutes,v.language
            FROM proposals p JOIN sagas w ON w.proposal_id=p.id
            JOIN rounds r ON r.id=p.round_id
            JOIN versions v ON v.proposal_id=p.id AND v.version=p.approved_version
            WHERE p.id=%s AND p.speaker_id=%s AND r.edition_id=%s AND v.version=%s
            AND v.approval='approved'
            AND EXISTS (SELECT 1 FROM saga_steps h WHERE h.proposal_id=p.id AND h.step='migration')""",
            (
                payload["proposal_id"],
                payload["speaker_id"],
                payload["edition_id"],
                payload["version"],
            ),
        )
    allowed = {
        CONFIRMED: ("notifying", "releasing_slot"),
        DECLINED: ("releasing_slot",),
        RELEASED: ("notifying_release",),
    }
    if not step or step["state"] not in allowed[kind]:
        raise DomainError(409, "Шаг уже пройден или нет подтверждённой версии заявки")
    data = {k: step[k] for k in ("proposal_id", "version", "speaker_id", "edition_id")}
    if kind == CONFIRMED:
        if s.get(
            "SELECT 1 FROM program_slot_releases WHERE proposal_id=%s",
            (step["proposal_id"],),
        ):
            raise DomainError(409, "Слот уже освобождён")
        for field in (
            "title",
            "public_description",
            "format",
            "duration_minutes",
            "language",
        ):
            data[field] = step[field]
        if not (data["format"] and data["duration_minutes"] and data["language"]):
            data["legacy"] = True
    return {
        "schema_version": 1,
        "event_id": source["id"],
        "kind": kind,
        "occurred_at": source["created_at"],
        "payload": data,
    }


def replay_dead_letter(service: CFP, event_id: str) -> dict[str, str]:
    """Operator-only command. Never accept replacement event content from HTTP."""
    s = service.s
    with s.atomic():
        row = s.get("SELECT * FROM outbox WHERE id=%s", (event_id,))
        if not row:
            raise DomainError(404, "Событие не найдено")
        if not row["dead_lettered_at"] or row["delivered_at"]:
            raise DomainError(409, "Событие не находится в карантине")
        source = s.get("SELECT * FROM delivery_sources WHERE id=%s", (event_id,)) or row
        try:
            event = _restore_event(s, source)
            _validated(event)
        except INVALID as exc:
            raise DomainError(
                409, "Не удалось восстановить событие из исходных данных"
            ) from exc
        restored = json.dumps(event["payload"], ensure_ascii=False)
        s.db.execute(
            """UPDATE outbox SET kind=%s,payload=%s,created_at=%s,dead_lettered_at=NULL,
                last_error=NULL,next_attempt_at=NULL,published_at=NULL WHERE id=%s""",
            (event["kind"], restored, event["occurred_at"], event_id),
        )
        # A pre-upgrade quarantine may lack an intact source. Keep the
        # reconstructed copy until delivery is acknowledged by all recipients.
        s.db.execute(
            """INSERT INTO delivery_sources(id,kind,payload,created_at)
               VALUES(%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET
               kind=excluded.kind,payload=excluded.payload,created_at=excluded.created_at""",
            (event_id, event["kind"], restored, event["occurred_at"]),
        )
        return {"event_id": event_id, "status": "queued"}
