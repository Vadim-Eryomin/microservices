"""PostgreSQL projections. The selected role is always intersected with grants."""

import json

from psycopg import sql

from cfp import CFP, Principal, Row

from .access import Data

BASE = """
 SELECT p.id,p.speaker_id,p.status,p.version,p.updated_at,p.round_id,p.confirmation_deadline,
        r.edition_id, r.title AS conference, r.deadline, r.status AS intake, v.title
 FROM proposals p JOIN versions v ON (v.proposal_id=p.id AND p.version=v.version)
 JOIN rounds r ON p.round_id=r.id
"""
EXCLUDE_AUTHORS = """
 WHERE (p.status<>'withdrawn' OR EXISTS (
   SELECT 1 FROM saga_steps s WHERE s.proposal_id=p.id AND s.version=p.version
   AND s.step IN ('talk.submitted','legacy_submitted','talk.updated',
                  'talk.revision_proposed','talk.revision_approved','talk.revision_rejected')))
   AND p.status <> 'draft' AND p.speaker_id<>auth.actor AND NOT EXISTS (
   SELECT 1 FROM versions h
   WHERE h.proposal_id=p.id AND jsonb_exists(h.authors::jsonb,auth.actor))
   AND NOT EXISTS (SELECT 1 FROM conflicts cf WHERE cf.proposal_id=p.id AND cf.reviewer_id=auth.actor)
"""
# The pending decision itself and its outcome never enter the speaker view.
READ_MODELS = (
    """
CREATE OR REPLACE VIEW speaker_read_v2 AS
 SELECT b.id,b.speaker_id,b.version,b.updated_at,b.round_id,b.confirmation_deadline,
        b.edition_id,b.conference,b.deadline,b.intake,b.title,
        CASE WHEN b.status='decision_pending' THEN coalesce(d.previous_status,'in_review')
             ELSE b.status END AS status
 FROM ("""
    + BASE
    + """) b LEFT JOIN decisions d ON d.proposal_id=b.id AND d.published_at IS NULL;
CREATE OR REPLACE VIEW committee_read_v2 AS """
    + BASE
    + """;
CREATE OR REPLACE VIEW reviewer_read_v3 AS
 SELECT b.*,a.reviewer_id,r.criteria,rv.scores,rv.justification
 FROM ("""
    + BASE
    + """) b JOIN assignments a ON a.proposal_id=b.id AND a.status='assigned'
 JOIN rounds r ON r.id=b.round_id
 LEFT JOIN reviews rv ON rv.proposal_id=b.id AND rv.version=b.version AND rv.reviewer_id=a.reviewer_id
 WHERE NOT EXISTS (SELECT 1 FROM conflicts c WHERE c.proposal_id=b.id AND c.reviewer_id=a.reviewer_id);
"""
)


def round_info(row: Row) -> Data:
    return {
        **dict(row),
        "title": row["title"] or row["edition_id"],
        "criteria": json.loads(row["criteria"]),
    }


def can_manage(user: Principal, edition: str) -> bool:
    return user.has("round.manage", edition) or user.has("proposal.manage", edition)


def read(
    service: CFP, user: Principal, permissions: list[tuple[str, str]], role: str | None
) -> list[Data]:
    candidates: dict[str, Data] = {}
    views = [
        (
            "speaker",
            "proposal.submit",
            "speaker_read_v2",
            " WHERE p.speaker_id=auth.actor",
        ),
        (
            "coordinator",
            "proposal.manage",
            "committee_read_v2",
            EXCLUDE_AUTHORS,
        ),
        (
            "reviewer",
            "review.assignment.view",
            "reviewer_read_v3",
            EXCLUDE_AUTHORS + " AND p.reviewer_id=auth.actor",
        ),
    ]
    with service.s.lock:
        for kind, action, view, condition in views:
            if role and role != kind:
                continue
            editions = [
                edition for permission, edition in permissions if permission == action
            ]
            if not editions:
                continue
            if "*" not in editions:
                condition += " AND p.edition_id=ANY(auth.editions)"
            for row in service.s.all(
                sql.SQL(
                    "SELECT p.* FROM {} p CROSS JOIN (SELECT %s::text AS actor,%s::text[] AS editions) auth "
                ).format(sql.Identifier(view))
                + sql.SQL(condition),
                (str(user), editions),
            ):
                item = dict(row)
                if kind == "reviewer":
                    raw = item.pop("scores")
                    reason = item.pop("justification")
                    criteria = item.pop("criteria")
                    valid = (
                        raw is not None
                        and service._review_problem(
                            service._stored_scores(raw),
                            reason,
                            set(json.loads(criteria)),
                        )
                        is None
                    )
                    item["reviewed"] = int(valid)
                    item["invalid_review"] = raw is not None and not valid
                item.update(
                    role=kind, conference=row["conference"] or row["edition_id"]
                )
                candidates.setdefault(row["id"], item)
    return list(candidates.values())
