"""Upgrade a private snapshot for the one-way offline importer only."""

import os
import sqlite3

# Keep the original table definitions as the migration baseline.
BASELINE = """
CREATE TABLE IF NOT EXISTS rounds(
  id TEXT PRIMARY KEY, edition_id TEXT NOT NULL UNIQUE, deadline TEXT NOT NULL,
  criteria TEXT NOT NULL, min_reviews INTEGER NOT NULL CHECK(min_reviews > 0),
  status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS proposals(
  id TEXT PRIMARY KEY, round_id TEXT NOT NULL REFERENCES rounds(id), speaker_id TEXT NOT NULL,
  status TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, confirmation_deadline TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS versions(
  proposal_id TEXT NOT NULL REFERENCES proposals(id), version INTEGER NOT NULL,
  title TEXT NOT NULL, abstract TEXT NOT NULL, public_description TEXT NOT NULL,
  committee_notes TEXT NOT NULL, authors TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(proposal_id, version));
CREATE TABLE IF NOT EXISTS assignments(
  proposal_id TEXT NOT NULL REFERENCES proposals(id), reviewer_id TEXT NOT NULL,
  status TEXT NOT NULL, assigned_at TEXT NOT NULL, PRIMARY KEY(proposal_id,reviewer_id));
CREATE TABLE IF NOT EXISTS conflicts(
  proposal_id TEXT NOT NULL, reviewer_id TEXT NOT NULL, reason TEXT NOT NULL,
  PRIMARY KEY(proposal_id,reviewer_id));
CREATE TABLE IF NOT EXISTS reviews(
  proposal_id TEXT NOT NULL, reviewer_id TEXT NOT NULL, version INTEGER NOT NULL,
  scores TEXT NOT NULL, justification TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(proposal_id,reviewer_id,version));
CREATE TABLE IF NOT EXISTS messages(
  id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, version INTEGER NOT NULL,
  author_id TEXT NOT NULL, visibility TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions(
  id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, version INTEGER NOT NULL,
  outcome TEXT NOT NULL, speaker_feedback TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
  created_at TEXT NOT NULL, delivered_at TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT);
CREATE TABLE IF NOT EXISTS notifications(
  decision_id TEXT PRIMARY KEY, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT, sent_at TEXT);
CREATE TABLE IF NOT EXISTS program_slot_releases(
  event_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, released_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS organizer_notifications(
  event_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, created_at TEXT NOT NULL);
"""

ADDITIONS = {
    "rounds": {
        "title": "TEXT NOT NULL DEFAULT ''",
        "confirmation_days": "INTEGER CHECK(confirmation_days > 0)",
    },
    "versions": {
        "audience": "TEXT NOT NULL DEFAULT ''",
        "benefit": "TEXT NOT NULL DEFAULT ''",
        "format": "TEXT NOT NULL DEFAULT ''",
        "duration_minutes": "INTEGER",
        "language": "TEXT NOT NULL DEFAULT ''",
        "approval": "TEXT NOT NULL DEFAULT 'approved'",
        "base_version": "INTEGER",
        "previous_status": "TEXT",
    },
    "proposals": {"approved_version": "INTEGER NOT NULL DEFAULT 1"},
    "decisions": {"published_at": "TEXT", "previous_status": "TEXT"},
    "outbox": {
        "published_at": "TEXT",
        "next_attempt_at": "TEXT",
        "dead_lettered_at": "TEXT",
    },
    "notifications": {"next_attempt_at": "TEXT"},
}

WORKFLOW = """
CREATE TABLE IF NOT EXISTS commands(
  actor TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL, response TEXT NOT NULL,
  PRIMARY KEY(actor,key));
CREATE TABLE IF NOT EXISTS accepted_slots(
  round_id TEXT NOT NULL REFERENCES rounds(id), speaker_id TEXT NOT NULL,
  proposal_id TEXT NOT NULL UNIQUE REFERENCES proposals(id), PRIMARY KEY(round_id,speaker_id));
CREATE TABLE IF NOT EXISTS acceptance_resolutions(
  replaced_id TEXT PRIMARY KEY REFERENCES proposals(id),
  retained_id TEXT NOT NULL REFERENCES proposals(id),
  actor TEXT NOT NULL, resolved_at TEXT NOT NULL, CHECK (replaced_id<>retained_id));
CREATE TABLE IF NOT EXISTS decision_reviews(
  decision_id TEXT NOT NULL REFERENCES decisions(id), reviewer_id TEXT NOT NULL,
  scores TEXT NOT NULL, justification TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(decision_id,reviewer_id));
CREATE TABLE IF NOT EXISTS sagas(
  proposal_id TEXT PRIMARY KEY REFERENCES proposals(id), state TEXT NOT NULL,
  pivot_at TEXT, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS saga_steps(
  id INTEGER PRIMARY KEY, proposal_id TEXT NOT NULL REFERENCES sagas(proposal_id),
  version INTEGER NOT NULL, step TEXT NOT NULL, state TEXT NOT NULL,
  event_id TEXT REFERENCES outbox(id), created_at TEXT NOT NULL);
CREATE VIEW IF NOT EXISTS active_acceptances AS
  SELECT p.round_id,p.speaker_id,p.id AS proposal_id,
         CASE WHEN s.state='releasing_slot' THEN 'releasing_slot' ELSE p.status END AS status
    FROM proposals p LEFT JOIN sagas s ON s.proposal_id=p.id
   WHERE p.status IN ('accepted','confirmed') OR s.state='releasing_slot'
      OR (p.status='decision_pending' AND EXISTS (
          SELECT 1 FROM decisions d WHERE d.proposal_id=p.id
             AND d.outcome='accepted' AND d.published_at IS NULL));
CREATE INDEX IF NOT EXISTS saga_history ON saga_steps(proposal_id,id);
CREATE INDEX IF NOT EXISTS proposal_round_speaker ON proposals(round_id,speaker_id,status);
CREATE INDEX IF NOT EXISTS reviewer_assignments ON assignments(reviewer_id,status);
CREATE INDEX IF NOT EXISTS decision_history ON decisions(proposal_id,created_at);
CREATE UNIQUE INDEX IF NOT EXISTS pending_decision ON decisions(proposal_id) WHERE published_at IS NULL;
CREATE INDEX IF NOT EXISTS open_rounds ON rounds(status,deadline);
CREATE INDEX IF NOT EXISTS reminders ON proposals(status,confirmation_deadline);
CREATE INDEX IF NOT EXISTS notification_queue ON notifications(status,next_attempt_at);
CREATE INDEX IF NOT EXISTS event_queue ON outbox(delivered_at,next_attempt_at);
"""


def initialize(db: sqlite3.Connection) -> None:
    # executescript would implicitly commit the caller's transaction.
    legacy = (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sagas'"
        ).fetchone()
        is None
    )
    for statement in BASELINE.split(";"):
        if statement.strip():
            db.execute(statement)
    for table, additions in ADDITIONS.items():
        existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        for column, definition in additions.items():
            if column not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                if table == "decisions" and column == "published_at":
                    # Decisions in v1 were always immediately visible.
                    db.execute("UPDATE decisions SET published_at=created_at")
                if column == "confirmation_days":
                    old_default = os.getenv("CONFIRMATION_DAYS", "")
                    if old_default.isdigit() and 0 < int(old_default) <= 36500:
                        db.execute(
                            "UPDATE rounds SET confirmation_days=?", (int(old_default),)
                        )
                if column == "approved_version":
                    _restore_versions(db)
    for statement in WORKFLOW.split(";"):
        if statement.strip():
            db.execute(statement)
    if legacy:
        _restore_workflows(db)
    _restore_submission_evidence(db)
    # Also restore a missing reservation if an earlier release of a legacy
    # duplicate removed its pair's only slot. Never infer the winner from this
    # row. The confirmation command checks all active proposals atomically.
    db.execute("""INSERT OR IGNORE INTO accepted_slots(round_id,speaker_id,proposal_id)
        SELECT round_id,speaker_id,proposal_id FROM active_acceptances
        ORDER BY status='accepted',proposal_id""")


def _restore_submission_evidence(db: sqlite3.Connection) -> None:
    # In v1 an edit could return a submitted proposal to draft. Only an
    # explicit (proposal, version) pair proves that snapshot was submitted.
    submissions = """WITH submissions AS (
        SELECT e.rowid AS seq,e.id,e.created_at,e.kind,
               json_extract(e.payload,'$.proposal_id') AS pid,
               json_extract(e.payload,'$.version') AS version
        FROM outbox e WHERE e.kind IN ('talk.submitted','talk.revision_approved')
          AND CASE WHEN json_valid(e.payload)
            THEN json_type(e.payload,'$.proposal_id')='text'
             AND json_type(e.payload,'$.version')='integer'
             AND json_extract(e.payload,'$.version')>0 ELSE 0 END
    ) """
    # Earlier upgrades guessed the current version when an event omitted it.
    # Keep the audit trail without relying on unverified markers for access.
    db.execute(
        submissions
        + """
        UPDATE saga_steps SET step='legacy_unverified' WHERE step='legacy_submitted'
        AND NOT EXISTS (SELECT 1 FROM submissions e WHERE e.id=saga_steps.event_id
            AND e.kind='talk.submitted'
            AND e.pid=saga_steps.proposal_id AND e.version=saga_steps.version)"""
    )
    db.execute(
        submissions
        + """
        INSERT OR IGNORE INTO sagas(proposal_id,state,updated_at)
        SELECT id,'draft',updated_at FROM proposals
        WHERE status='draft' AND id IN (SELECT pid FROM submissions)"""
    )
    db.execute(
        submissions
        + """, first_events AS (
            SELECT MIN(seq) AS first_event FROM submissions GROUP BY pid,version,kind)
        INSERT INTO saga_steps(proposal_id,version,step,state,event_id,created_at)
        SELECT e.pid,e.version,
               CASE e.kind WHEN 'talk.submitted' THEN 'legacy_submitted' ELSE e.kind END,
               s.state,e.id,e.created_at
        FROM first_events x JOIN submissions e ON e.seq=x.first_event
        JOIN versions v ON v.proposal_id=e.pid AND v.version=e.version
        JOIN sagas s ON s.proposal_id=e.pid
        WHERE NOT EXISTS(SELECT 1 FROM saga_steps h
                         WHERE h.proposal_id=e.pid AND h.version=e.version
                           AND (h.step=e.kind OR (e.kind='talk.submitted' AND h.step='legacy_submitted')))
        ORDER BY e.seq"""
    )


def _restore_versions(db: sqlite3.Connection) -> None:
    # A rejected revision may have left version pointing at a different
    # rejected revision. The committee decision identifies the agreed base.
    db.execute("""UPDATE proposals SET approved_version =
        CASE WHEN status IN ('revision_pending','revision_requested')
        THEN COALESCE((SELECT d.version FROM decisions d WHERE d.proposal_id=proposals.id
                       AND d.outcome='revision_requested' ORDER BY d.version DESC LIMIT 1),
                      CASE WHEN status='revision_pending' THEN MAX(1,version-1) ELSE version END)
        ELSE version END""")
    db.execute(
        "UPDATE proposals SET version=approved_version WHERE status='revision_requested'"
    )
    db.execute("""UPDATE versions SET base_version=version-1 WHERE version>1""")
    # In v1 a post-deadline edit could only follow a revision request. An
    # intermediate snapshot that never reached another decision was rejected.
    db.execute("""UPDATE versions SET
        base_version=COALESCE(
            (SELECT MAX(d.version) FROM decisions d WHERE d.proposal_id=versions.proposal_id
             AND d.outcome='revision_requested' AND d.version<versions.version),
            (SELECT approved_version FROM proposals WHERE id=proposal_id)),
        approval=CASE WHEN EXISTS (SELECT 1 FROM proposals p WHERE p.id=versions.proposal_id
                         AND p.version=versions.version AND p.status='revision_pending')
                      THEN 'pending'
                      WHEN version=(SELECT approved_version FROM proposals WHERE id=proposal_id)
                        OR EXISTS(SELECT 1 FROM decisions d WHERE d.proposal_id=versions.proposal_id
                                  AND d.version=versions.version)
                      THEN 'approved' ELSE 'rejected' END,
        previous_status='revision_requested'
        WHERE version>(SELECT approved_version FROM proposals WHERE id=proposal_id)
           OR EXISTS(SELECT 1 FROM decisions d WHERE d.proposal_id=versions.proposal_id
                     AND d.outcome='revision_requested' AND d.version<versions.version)""")


def _restore_workflows(db: sqlite3.Connection) -> None:
    db.execute("""UPDATE assignments SET status='removed' WHERE status='assigned' AND (
        EXISTS(SELECT 1 FROM versions v,json_each(v.authors) a
               WHERE v.proposal_id=assignments.proposal_id AND a.value=assignments.reviewer_id)
        OR EXISTS(SELECT 1 FROM conflicts c WHERE c.proposal_id=assignments.proposal_id
                  AND c.reviewer_id=assignments.reviewer_id))""")
    db.execute("""UPDATE proposals SET status='submitted' WHERE status='in_review'
        AND NOT EXISTS(SELECT 1 FROM assignments a WHERE a.proposal_id=proposals.id AND a.status='assigned')""")
    # Pending integration events must resume at their retry step. In particular
    # a post-confirmation decline is not a completed slot release.
    db.execute("""WITH handoffs AS (
            SELECT json_extract(payload,'$.proposal_id') AS pid,kind,delivered_at,created_at
            FROM outbox WHERE json_valid(payload)
            AND kind IN ('speaker.participation_confirmed','speaker.declined_after_confirmation'))
        INSERT INTO sagas(proposal_id,state,pivot_at,updated_at)
        SELECT id, CASE status
            WHEN 'submitted' THEN 'awaiting_review'
            WHEN 'in_review' THEN 'reviewing'
            WHEN 'revision_requested' THEN 'awaiting_revision'
            WHEN 'revision_pending' THEN 'awaiting_revision_approval'
            WHEN 'accepted' THEN 'awaiting_confirmation'
            WHEN 'confirmed' THEN CASE WHEN id IN (SELECT pid FROM handoffs
                WHERE kind='speaker.participation_confirmed' AND delivered_at IS NULL)
                THEN 'notifying' ELSE 'completed' END
            WHEN 'declined_after_confirmation' THEN CASE WHEN id IN (SELECT pid FROM handoffs
                WHERE kind='speaker.declined_after_confirmation' AND delivered_at IS NULL)
                THEN 'releasing_slot' ELSE 'compensated' END
            ELSE 'compensated' END,
            CASE WHEN status IN ('confirmed','declined_after_confirmation') THEN COALESCE(
                (SELECT MIN(created_at) FROM handoffs WHERE pid=proposals.id
                 AND kind='speaker.participation_confirmed'),updated_at) END,
            updated_at
        FROM proposals WHERE status<>'draft'""")
    db.execute("""INSERT INTO saga_steps(proposal_id,version,step,state,created_at)
        SELECT s.proposal_id,p.version,'migration',s.state,s.updated_at
        FROM sagas s JOIN proposals p ON p.id=s.proposal_id
        WHERE NOT EXISTS (SELECT 1 FROM saga_steps WHERE proposal_id=s.proposal_id)""")
