"""Old SQLite fixtures are upgraded offline before use with the PostgreSQL domain."""

import json
import sqlite3
import tempfile
import unittest
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from cfp import CFP, DomainError, Store
from domain_schema import legacy
from domain_schema.legacy import BASELINE
from import_sqlite import import_database
from tests.pg import test_dsn
from tests.test_cfp import COORDINATOR, REVIEWER, SPEAKER, principal


class LegacyFixture:
    """A previous release that only recorded part of the submission history."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def emit(self, kind: str, payload: dict[str, Any]) -> str:
        eid = str(uuid4())
        self.db.execute(
            "INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,?,?,?)",
            (eid, kind, json.dumps(payload), datetime.now(UTC).isoformat()),
        )
        return eid


@contextmanager
def previous_release(path: str) -> Iterator[LegacyFixture]:
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        legacy.initialize(db)
        yield LegacyFixture(db)


class ImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.coord = principal("coord", *COORDINATOR)
        self.speaker = principal("speaker", *SPEAKER)
        self.reviewer = principal("reviewer", *REVIEWER)
        self.deadline = datetime.now(UTC) + timedelta(days=1)

    def fails(
        self, code: int, fn: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> str:
        with self.assertRaises(DomainError) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.status, code, error.exception.message)
        return error.exception.message

    def import_snapshot(self, path: str) -> str:
        dsn = test_dsn()
        import_database(Path(path), dsn)
        return dsn

    def test_legacy_unproven_versions_stay_private_without_a_submission_event(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "legacy-history.db")
            t = self.deadline.isoformat()
            with closing(sqlite3.connect(path)) as old, old:
                old.executescript(BASELINE)
                old.execute(
                    """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""",
                    (t, t),
                )
                old.execute(
                    "INSERT INTO proposals VALUES('p','r','speaker','revision_pending',4,NULL,?,?)",
                    (t, t),
                )
                for v in range(1, 5):
                    old.execute(
                        """INSERT INTO versions VALUES('p',?,'title','text','public',?,'["speaker"]',?)""",
                        (v, f"Note {v}", t),
                    )
                old.execute(
                    "INSERT INTO decisions VALUES('d','p',3,'revision_requested','feedback',?)",
                    (t,),
                )
                old.execute(
                    """INSERT INTO messages VALUES('m','p',2,'speaker','speaker','draft message',?)""",
                    (t,),
                )
            dsn = self.import_snapshot(path)
            migrated = Store(dsn)
            with closing(migrated.db):
                app = CFP(migrated)
                view = app.detail("p", self.coord, "coordinator")
                self.assertEqual([3, 4], [v["version"] for v in view["versions"]])
                self.assertEqual(
                    [None, 3], [v["base_version"] for v in view["versions"]]
                )
                self.assertEqual([], view["messages"])
                self.fails(404, app.message, self.coord, "p", "Question", "speaker", 2)
                app.message(self.coord, "p", "Question", "speaker", 3)

    def test_old_schema_migrates_without_losing_versions_notes_or_notifications(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "old.db")
            old = sqlite3.connect(path)
            old.executescript(BASELINE)
            t = self.deadline.isoformat()
            old.execute(
                """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""",
                (t, t),
            )
            old.execute(
                "INSERT INTO proposals VALUES('p','r','speaker','revision_pending',5,NULL,?,?)",
                (t, t),
            )
            for v in (1, 2, 3, 4, 5):
                old.execute(
                    """INSERT INTO versions VALUES('p',?,'title','text','public','private','["speaker"]',?)""",
                    (v, t),
                )
            old.execute(
                "INSERT INTO decisions VALUES('d','p',1,'revision_requested','feedback',?)",
                (t,),
            )
            old.execute(
                "INSERT INTO decisions VALUES('d2','p',3,'revision_requested','feedback',?)",
                (t,),
            )
            old.execute("INSERT INTO notifications VALUES('d','failed',2,'error',NULL)")
            old.commit()
            old.close()
            dsn = self.import_snapshot(path)
            migrated = Store(dsn)
            try:
                app = CFP(migrated)
                view = app.detail("p", self.coord, "coordinator")
                self.assertEqual(3, view["approved_version"])
                self.assertEqual(
                    ["approved", "rejected", "approved", "rejected", "pending"],
                    [v["approval"] for v in view["versions"]],
                )
                self.assertEqual(
                    [None, 1, 1, 3, 3], [v["base_version"] for v in view["versions"]]
                )
                self.assertEqual("private", view["current_version"]["committee_notes"])
                self.assertEqual(t, view["decisions"][0]["published_at"])
                self.assertEqual(2, view["notifications"][0]["attempts"])
                self.assertEqual(
                    3, app.approve_revision(self.coord, "p", False)["version"]
                )
                self.assertEqual(
                    "feedback",
                    app.detail("p", self.speaker, "speaker")["decisions"][0][
                        "speaker_feedback"
                    ],
                )
                app.set_confirmation_days(self.coord, "r", 4)
                self.assertEqual(4, app.round("r")["confirmation_days"])
            finally:
                migrated.db.close()

    def test_legacy_withdrawal_requires_submission_evidence_even_after_prior_migration(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "withdrawals.db")
            t = self.deadline.isoformat()
            with closing(sqlite3.connect(path)) as old, old:
                old.executescript(BASELINE)
                old.execute(
                    """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""",
                    (t, t),
                )
                for pid in ("private", "submitted", "prior"):
                    old.execute(
                        "INSERT INTO proposals VALUES(?,'r','speaker','withdrawn',1,NULL,?,?)",
                        (pid, t, t),
                    )
                    old.execute(
                        """INSERT INTO versions VALUES(?,1,'title','text','public','private','["speaker"]',?)""",
                        (pid, t),
                    )
                    old.execute(
                        "INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,'talk.withdrawn',?,?)",
                        (pid, json.dumps({"proposal_id": pid}), t),
                    )
                old.execute(
                    "INSERT INTO assignments VALUES('private','reviewer','assigned',?)",
                    (t,),
                )
                for event_id in ("first", "duplicate"):
                    old.execute(
                        "INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,'talk.submitted',?,?)",
                        (
                            event_id,
                            json.dumps({"proposal_id": "submitted", "version": 1}),
                            t,
                        ),
                    )
                old.execute(
                    "INSERT INTO outbox(id,kind,payload,created_at) VALUES('malformed','talk.submitted','{',?)",
                    (t,),
                )
            dsn = self.import_snapshot(path)
            migrated = Store(dsn)
            with closing(migrated.db):
                app = CFP(migrated)
                self.assertEqual(
                    ["submitted"],
                    [p["id"] for p in app.list_for(self.coord, "coordinator")],
                )
                self.assertEqual(
                    "withdrawn",
                    app.detail("private", self.speaker, "speaker")["status"],
                )
                self.fails(403, app.detail, "private", self.coord, "coordinator")
                self.fails(403, app.detail, "private", self.reviewer, "reviewer")
                self.fails(
                    403, app.message, self.coord, "private", "Question", "internal"
                )
                self.fails(403, app.detail, "prior", self.coord, "coordinator")
                # Reproduce an already upgraded store with an old submission
                # record but only a generic migration marker in the saga.
                with previous_release(path) as old_release:
                    old_release.emit(
                        "talk.submitted", {"proposal_id": "prior", "version": 1}
                    )
            dsn = self.import_snapshot(path)
            for _ in range(2):
                restored = Store(dsn)
                with closing(restored.db):
                    app = CFP(restored)
                    self.fails(403, app.detail, "private", self.coord, "coordinator")
                    for pid in ("submitted", "prior"):
                        self.assertEqual(
                            "withdrawn",
                            app.detail(pid, self.coord, "coordinator")["status"],
                        )
                        steps = app.saga(pid)["steps"]
                        self.assertEqual(
                            ["migration", "legacy_submitted"],
                            [s["step"] for s in steps],
                        )
                    self.assertEqual(
                        "first", app.saga("submitted")["steps"][-1]["event_id"]
                    )

    def test_legacy_acceptances_receive_a_full_window_only_on_explicit_round_update(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "deadlines.db")
            t = self.deadline
            old_time = (t - timedelta(days=60)).isoformat()
            existing = (t + timedelta(days=20)).isoformat()
            with closing(sqlite3.connect(path)) as old, old:
                old.executescript(BASELINE)
                for rid in ("edition-1", "edition-2"):
                    old.execute(
                        """INSERT INTO rounds VALUES(?,?,?,'["one"]',1,'closed',?)""",
                        (rid, rid, old_time, old_time),
                    )
                for pid, rid, status, deadline in (
                    ("pending", "edition-1", "accepted", None),
                    ("also_pending", "edition-1", "accepted", None),
                    ("dated", "edition-1", "accepted", existing),
                    ("confirmed", "edition-1", "confirmed", None),
                    ("foreign", "edition-2", "accepted", None),
                ):
                    old.execute(
                        "INSERT INTO proposals VALUES(?,?,?,?,1,?,?,?)",
                        (pid, rid, pid, status, deadline, old_time, old_time),
                    )
            dsn = self.import_snapshot(path)
            migrated = Store(dsn)
            with closing(migrated.db), patch("cfp.now", return_value=t.isoformat()):
                app = CFP(migrated)
                self.assertEqual(0, app.tick()["expired"])
                self.fails(403, app.set_confirmation_days, self.speaker, "edition-1", 3)
                self.fails(400, app.set_confirmation_days, self.coord, "edition-1", 0)
                self.assertIsNone(migrated.proposal("pending")["confirmation_deadline"])
                result = app.set_confirmation_days(self.coord, "edition-1", 3)
                self.assertEqual(
                    {
                        "id": "edition-1",
                        "confirmation_days": 3,
                        "assigned_deadlines": 2,
                    },
                    result,
                )
            restored = Store(dsn)
            with (
                closing(restored.db),
                patch("cfp.now", return_value=(t + timedelta(days=1)).isoformat()),
            ):
                app = CFP(restored)
                for days in (3, 10):
                    self.assertEqual(
                        0,
                        app.set_confirmation_days(self.coord, "edition-1", days)[
                            "assigned_deadlines"
                        ],
                    )
                for pid in ("pending", "also_pending"):
                    self.assertEqual(
                        (t + timedelta(days=3)).isoformat(),
                        restored.proposal(pid)["confirmation_deadline"],
                    )
                self.assertEqual(
                    existing, restored.proposal("dated")["confirmation_deadline"]
                )
                for pid in ("confirmed", "foreign"):
                    self.assertIsNone(restored.proposal(pid)["confirmation_deadline"])
                with patch("cfp.now", return_value=(t + timedelta(days=3)).isoformat()):
                    self.assertEqual(2, app.tick()["expired"])
                    self.assertEqual(0, app.tick()["expired"])

    def test_old_submissions_are_restored_per_snapshot_without_sharing_a_later_draft(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "old-submissions.db")
            t = self.deadline.isoformat()
            with closing(sqlite3.connect(path)) as old, old:
                old.executescript(BASELINE)
                old.execute(
                    """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""",
                    (t, t),
                )
                for pid, final in (("draft-withdrawn", 2), ("published", 3)):
                    old.execute(
                        """INSERT INTO proposals VALUES(?,'r','speaker','withdrawn',?,NULL,?,?)""",
                        (pid, final, t, t),
                    )
                    for version in range(1, final + 1):
                        old.execute(
                            """INSERT INTO versions VALUES(?,?,'Title','body','text',?,'["speaker"]',?)""",
                            (pid, version, f"{pid} v{version}", t),
                        )
                    old.execute(
                        """INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,'talk.submitted',?,?)""",
                        (pid, json.dumps({"proposal_id": pid, "version": 1}), t),
                    )
                old.execute(
                    """INSERT INTO messages VALUES('m','published',2,'speaker','speaker','v2 discussion',?)""",
                    (t,),
                )
            first = Store(self.import_snapshot(path))
            with closing(first.db):
                app = CFP(first)
                self.fails(
                    403, app.detail, "draft-withdrawn", self.coord, "coordinator"
                )
                self.assertEqual([], app.list_for(self.coord, "coordinator"))
                with previous_release(path) as old_release:
                    # Mimic a previous upgrade that only imported the first
                    # event and guessed a version for a different submission.
                    for version in (2, 2, 3):
                        old_release.emit(
                            "talk.submitted",
                            {"proposal_id": "published", "version": version},
                        )
                    unverified = old_release.emit(
                        "talk.submitted", {"proposal_id": "draft-withdrawn"}
                    )
                    old_release.db.execute(
                        """INSERT INTO saga_steps(proposal_id,version,step,state,event_id,created_at)
                        VALUES('draft-withdrawn',2,'legacy_submitted','compensated',?,?)""",
                        (unverified, t),
                    )
                    for wrong_version in (True, "2", 2.5):
                        old_release.emit(
                            "talk.submitted",
                            {
                                "proposal_id": "draft-withdrawn",
                                "version": wrong_version,
                            },
                        )
            dsn = self.import_snapshot(path)
            for _ in range(2):
                restored = Store(dsn)
                with closing(restored.db):
                    app = CFP(restored)
                    self.fails(
                        403, app.detail, "draft-withdrawn", self.coord, "coordinator"
                    )
                    self.fails(
                        403,
                        app.message,
                        self.coord,
                        "draft-withdrawn",
                        "Question",
                        "internal",
                    )
                    self.assertEqual(
                        "legacy_unverified",
                        app.saga("draft-withdrawn")["steps"][-1]["step"],
                    )
                    self.assertEqual(
                        ["published"],
                        [p["id"] for p in app.list_for(self.coord, "coordinator")],
                    )
                    public = app.detail("published", self.coord, "coordinator")
                    self.assertEqual(
                        [1, 2, 3], [v["version"] for v in public["versions"]]
                    )
                    self.assertEqual(
                        [1, 2, 3],
                        [
                            s["version"]
                            for s in public["saga"]["steps"]
                            if s["step"] == "legacy_submitted"
                        ],
                    )
                    self.assertEqual(
                        ["v2 discussion"], [m["body"] for m in public["messages"]]
                    )
                    self.assertEqual(
                        "v2 discussion",
                        app.detail("published", self.speaker, "speaker")["messages"][0][
                            "body"
                        ],
                    )

    def test_legacy_pending_outbox_resumes_instead_of_skipping_program_ack(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "old.db")
            old = sqlite3.connect(path)
            old.executescript(BASELINE)
            t = self.deadline.isoformat()
            old.execute(
                """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""",
                (t, t),
            )
            for pid, status, event in (
                ("x", "confirmed", "speaker.participation_confirmed"),
                (
                    "y",
                    "declined_after_confirmation",
                    "speaker.declined_after_confirmation",
                ),
            ):
                old.execute(
                    "INSERT INTO proposals VALUES(?,'r',?,?,1,NULL,?,?)",
                    (pid, pid, status, t, t),
                )
                old.execute(
                    "INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,?,?,?)",
                    (pid, event, json.dumps({"proposal_id": pid}), t),
                )
            old.commit()
            old.close()
            dsn = self.import_snapshot(path)
            migrated = Store(dsn)
            try:
                app = CFP(migrated)
                self.assertEqual("notifying", app.saga("x")["state"])
                self.assertEqual("releasing_slot", app.saga("y")["state"])
                self.assertEqual(
                    2, migrated.one("SELECT COUNT(*) FROM accepted_slots")[0]
                )
                app.integration_completed(
                    "speaker.participation_confirmed", {"proposal_id": "x"}
                )
                app.integration_completed(
                    "speaker.declined_after_confirmation", {"proposal_id": "y"}
                )
                self.assertEqual("completed", app.saga("x")["state"])
                self.assertEqual("notifying_release", app.saga("y")["state"])
                self.assertIsNotNone(
                    migrated.get(
                        "SELECT 1 FROM outbox WHERE kind='program.slot_released'"
                    )
                )
                self.assertEqual(
                    1, migrated.one("SELECT COUNT(*) FROM accepted_slots")[0]
                )
            finally:
                migrated.db.close()
