"""Role-specific SQLite read models. Redis only holds short-lived derived lists."""

import hashlib
import json
import logging
import os
import uuid
from datetime import UTC, datetime

import redis

from cfp import CFP, DomainError, Principal, Store

log = logging.getLogger("uvicorn.error")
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
   AND p.status <> 'draft' AND p.speaker_id<>:actor AND NOT EXISTS (
   SELECT 1 FROM versions h, json_each(h.authors) a
   WHERE h.proposal_id=p.id AND a.value=:actor)
   AND NOT EXISTS (SELECT 1 FROM conflicts cf WHERE cf.proposal_id=p.id AND cf.reviewer_id=:actor)
"""
# The pending decision itself and its outcome never enter the speaker view.
READ_MODELS = (
    """
CREATE VIEW IF NOT EXISTS speaker_read_v2 AS
 SELECT b.id,b.speaker_id,b.version,b.updated_at,b.round_id,b.confirmation_deadline,
        b.edition_id,b.conference,b.deadline,b.intake,b.title,
        CASE WHEN b.status='decision_pending' THEN coalesce(d.previous_status,'in_review')
             ELSE b.status END AS status
 FROM ("""
    + BASE
    + """) b LEFT JOIN decisions d ON d.proposal_id=b.id AND d.published_at IS NULL;
CREATE VIEW IF NOT EXISTS committee_read_v2 AS """
    + BASE
    + """;
CREATE VIEW IF NOT EXISTS reviewer_read_v3 AS
 SELECT b.*,a.reviewer_id,r.criteria,rv.scores,rv.justification
 FROM ("""
    + BASE
    + """) b JOIN assignments a ON a.proposal_id=b.id AND a.status='assigned'
 JOIN rounds r ON r.id=b.round_id
 LEFT JOIN reviews rv ON rv.proposal_id=b.id AND rv.version=b.version AND rv.reviewer_id=a.reviewer_id
 WHERE NOT EXISTS (SELECT 1 FROM conflicts c WHERE c.proposal_id=b.id AND c.reviewer_id=a.reviewer_id);
"""
)


def round_info(row):
    return {
        **dict(row),
        "title": row["title"] or row["edition_id"],
        "criteria": json.loads(row["criteria"]),
    }


def can_manage(user, edition):
    return user.has("round.manage", edition) or user.has("proposal.manage", edition)


class Shards:
    """Fixed two-way placement. Existing editions stay in their original file."""

    def __init__(self):
        primary = os.getenv("DATABASE_PATH", "./data/cfp.sqlite3")
        secondary = os.getenv(
            "SHARD_1_PATH", primary + ".1" if primary != ":memory:" else primary
        )
        if primary != ":memory:" and os.path.realpath(primary) == os.path.realpath(
            secondary
        ):
            raise RuntimeError("Shards must have distinct paths")
        self.services = [CFP(Store(path)) for path in (primary, secondary)]
        self.locations = {}
        for index, service in enumerate(self.services):
            service.s.db.executescript(READ_MODELS)
            for row in service.s.all("SELECT edition_id FROM rounds"):
                if row["edition_id"] in self.locations:
                    raise RuntimeError("Duplicate conference edition across shards")
                self.locations[row["edition_id"]] = index
        self.generation = uuid.uuid4().hex
        self.redis = None
        if os.getenv("REDIS_URL"):
            self.redis = redis.Redis.from_url(
                os.environ["REDIS_URL"],
                socket_timeout=0.15,
                socket_connect_timeout=0.15,
                decode_responses=True,
                retry_on_timeout=False,
            )

    def locate(self, edition):
        return self.locations.get(
            edition, hashlib.sha256(edition.encode()).digest()[0] % 2
        )

    def by_edition(self, edition):
        return self.services[self.locate(edition)]

    def find(self, table, uid):
        if table not in ("rounds", "proposals", "decisions"):
            raise ValueError(table)
        for service in self.services:
            if service.s.get(f"SELECT 1 FROM {table} WHERE id=?", (uid,)):
                return service
        raise DomainError(404, "Запись не найдена")

    def indices(self, index):
        if index is None:
            return range(len(self.services))
        if index not in range(len(self.services)):
            raise DomainError(404, "Раздел не найден")
        return [index]

    def cached(self, index, scope, build):
        service = self.services[index]
        service.tick()
        if self.redis is None:
            return build(service)
        with service.s.lock:
            rev = service.s.db.total_changes
        key = (
            f"cfp:{self.generation}:{index}:{rev}:"
            + hashlib.sha256(scope.encode()).hexdigest()
        )
        try:
            hit = self.redis.get(key)
            if hit is not None:
                return json.loads(hit)
        except (redis.RedisError, ValueError):
            log.warning('{"event":"cache_read_failed"}')
            return build(service)
        data = build(service)
        try:
            self.redis.setex(key, 30, json.dumps(data))
        except redis.RedisError:
            log.warning('{"event":"cache_write_failed"}')
        return data

    def public(self, index=None):
        def read(service):
            return [
                round_info(row)
                for row in service.s.all(
                    """SELECT id,edition_id,title,deadline,criteria,status,confirmation_days,min_reviews
                   FROM rounds WHERE status='open'"""
                )
            ]

        rows = [
            row
            for i in self.indices(index)
            for row in self.cached(i, "public", read)
            if datetime.fromisoformat(row["deadline"]) > datetime.now(UTC)
        ]
        return sorted(rows, key=lambda x: x["deadline"])

    def proposals(self, user: Principal, index=None, role=None):
        permissions = sorted((p["name"], p["edition_id"]) for p in user.permissions)
        scope = json.dumps([user, permissions, role])

        def read(service):
            candidates = {}
            views = [
                (
                    "speaker",
                    "proposal.submit",
                    "speaker_read_v2",
                    " WHERE p.speaker_id=:actor",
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
                    EXCLUDE_AUTHORS + " AND p.reviewer_id=:actor",
                ),
            ]
            with service.s.lock:
                for kind, action, view, condition in views:
                    if role and role != kind:
                        continue
                    editions = [
                        edition
                        for permission, edition in permissions
                        if permission == action
                    ]
                    if not editions:
                        continue
                    if "*" not in editions:
                        condition += " AND p.edition_id IN (SELECT value FROM json_each(:editions))"
                    for row in service.s.all(
                        f"SELECT p.* FROM {view} p" + condition,
                        {"actor": str(user), "editions": json.dumps(editions)},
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

        rows = [row for i in self.indices(index) for row in self.cached(i, scope, read)]
        return sorted(rows, key=lambda x: x["updated_at"], reverse=True)
