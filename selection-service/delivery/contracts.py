"""Versioned broker contracts and explicit translation of legacy rows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from cfp import Row, Store

Event = dict[str, Any]
ASSIGNED = "talk.reviewer_assigned"
CONFIRMED = "speaker.participation_confirmed"
DECLINED = "speaker.declined_after_confirmation"
RELEASED = "program.slot_released"
ROUTES: dict[str, tuple[str, ...]] = {
    ASSIGNED: ("reviewer",),
    CONFIRMED: ("program", "crm"),
    DECLINED: ("program", "crm"),
    RELEASED: ("crm", "organizer"),
}


def _validator(name: str) -> Draft202012Validator:
    path = Path(__file__).resolve().parents[1] / "schemas" / f"{name}-v1.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


EVENT = _validator("event")
DEAD_LETTER = _validator("dead-letter")
INVALID = (ValidationError, ValueError, RecursionError)

# Only these exact shapes were emitted before the event contract was introduced.
LEGACY_FIELDS = {
    "talk.submitted": {"proposal_id", "version"},
    "talk.revision_approved": {"proposal_id", "version"},
    "talk.withdrawn": {"proposal_id"},
    "talk.decision_published": {"proposal_id", "decision_id", "outcome"},
    "speaker.confirmation_expired": {"proposal_id"},
    "speaker.declined": {"proposal_id"},
    CONFIRMED: {"proposal_id", "edition_id"},
    DECLINED: {"proposal_id"},
}


def _encode(data: Event) -> bytes:
    return json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def _key(event: Event) -> bytes:
    payload = event["payload"]
    identifier: str = payload.get("proposal_id") or payload["round_id"]
    return identifier.encode()


def _old_review(kind: object, payload: object) -> bool:
    return (
        kind
        in (
            ASSIGNED,
            "talk.reviewer_removed",
            "talk.conflict_recorded",
            "talk.reviewed",
        )
        and isinstance(payload, dict)
        and payload.keys() == {"proposal_id", "edition_id", "speaker_id", "version"}
    )


def _targets(event: Event) -> tuple[str, ...]:
    if event["kind"] == ASSIGNED and event["payload"].get("legacy"):
        return ()
    return ROUTES.get(event["kind"], ())


def _envelope(store: Store, row: Row) -> Event:
    payload = json.loads(row["payload"])
    if _old_review(row["kind"], payload):
        # Before assignment notification, the event identified no recipient.
        # Never guess who was assigned from the current assignments table.
        payload["legacy"] = True
    # The original service emitted proposal IDs without edition or speaker.
    # Recover the public snapshot for those rows without rewriting history.
    if (
        isinstance(payload, dict)
        and isinstance(payload.get("proposal_id"), str)
        and payload.keys() == LEGACY_FIELDS.get(row["kind"])
    ):
        proposal = store.get(
            """SELECT p.speaker_id,p.approved_version,r.edition_id
            FROM proposals p JOIN rounds r ON p.round_id=r.id WHERE p.id=%s""",
            (payload["proposal_id"],),
        )
        if proposal:
            payload["speaker_id"] = proposal["speaker_id"]
            payload.setdefault("edition_id", proposal["edition_id"])
            payload.setdefault("version", proposal["approved_version"])
            if isinstance(payload.get("decision_id"), str):
                decision = store.get(
                    "SELECT version FROM decisions WHERE id=%s AND proposal_id=%s",
                    (payload["decision_id"], payload["proposal_id"]),
                )
                if decision:
                    payload["version"] = decision["version"]
            if row["kind"] == CONFIRMED:
                snapshot = store.get(
                    """SELECT title,public_description,format,duration_minutes,language
                    FROM versions WHERE proposal_id=%s AND version=%s""",
                    (payload["proposal_id"], proposal["approved_version"]),
                )
                if snapshot:
                    payload.update(dict(snapshot), legacy=True)
    return {
        "schema_version": 1,
        "event_id": row["id"],
        "kind": row["kind"],
        "occurred_at": row["created_at"],
        "payload": payload,
    }


def _validated(event: Event) -> bytes:
    EVENT.validate(event)
    body = _encode(event)
    if len(body) > 950_000:
        raise ValueError("Event exceeds broker size limit")
    return body
