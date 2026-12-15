"""Old SQLite fixtures are upgraded offline before use with the PostgreSQL domain."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import psycopg

from cfp import CFP, DomainError, Store
from delivery import Delivery
from delivery.adapters import DemoProviders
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

    def duplicate_fixture(self, status: str = "accepted") -> Path:
        root = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(root) / "legacy.sqlite3"
        t = self.deadline.isoformat()
        with closing(sqlite3.connect(path)) as old, old:
            old.executescript(BASELINE)
            old.execute(
                """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""",
                (t, t),
            )
            for pid in ("p1", "p2"):
                old.execute(
                    "INSERT INTO proposals VALUES(?,'r','speaker',?,1,NULL,?,?)",
                    (pid, status if pid == "p1" else "accepted", t, t),
                )
                authors = ["speaker", "coauthor"] if pid == "p1" else ["speaker"]
                old.execute(
                    """INSERT INTO versions VALUES(?,1,?,'abstract','text','note',?,?)""",
                    (pid, pid, json.dumps(authors), t),
                )
                old.execute(
                    "INSERT INTO decisions VALUES(?,?,1,'accepted','yes',?)",
                    ("d" + pid, pid, t),
                )
        return path

    def test_imported_acceptances_require_one_committee_choice_before_delivery(
        self,
    ) -> None:
        path = self.duplicate_fixture()
        dsn = self.import_snapshot(str(path))
        store = Store(dsn)
        app = CFP(store)
        with (
            closing(store.db),
            patch.dict(
                os.environ,
                APP_ENV="development",
                DEMO_CRM_FAIL="0",
                DEMO_PROGRAM_FAIL="0",
                DEMO_EMAIL_FAIL="0",
                KAFKA_BOOTSTRAP_SERVERS="",
            ),
            closing(Delivery([app])) as worker,
        ):
            app.set_confirmation_days(self.coord, "r", 3)
            for pid in ("p1", "p2"):
                self.fails(409, app.confirm, self.speaker, pid)
                view = app.detail(pid, self.speaker, "speaker")
                self.assertTrue(view["acceptance_conflict"])
                self.assertNotIn("acceptance_candidates", view)
                self.assertNotIn("counted_reviews", view["decisions"][0])
            self.assertIsNone(
                store.get(
                    "SELECT 1 FROM outbox WHERE kind='speaker.participation_confirmed'"
                )
            )
            self.assertEqual(1, store.one("SELECT count(*) FROM accepted_slots")[0])
            restricted = principal("coauthor", *COORDINATOR)
            self.fails(403, app.resolve_acceptance, restricted, "p2")
            self.fails(403, app.resolve_acceptance, self.speaker, "p2")
            self.fails(
                403,
                app.resolve_acceptance,
                principal("observer", "decision.manage"),
                "p2",
            )
            self.assertNotIn(
                "acceptance_candidates", app.detail("p2", restricted, "coordinator")
            )
            coordinator = app.detail("p2", self.coord, "coordinator")
            self.assertIsNone(coordinator["decisions"][0]["counted_reviews"])
            self.assertEqual(
                ["p1", "p2"], [p["id"] for p in coordinator["acceptance_candidates"]]
            )
            self.assertEqual(
                1, app.resolve_acceptance(self.coord, "p2")["replaced_count"]
            )
            self.fails(409, app.resolve_acceptance, self.coord, "p2")
            self.fails(409, app.confirm, self.speaker, "p1")
            self.assertEqual("acceptance_replaced", app.proposal("p1")["status"])
            self.assertEqual("confirmed", app.confirm(self.speaker, "p2")["status"])
            worker.run_once()
            providers = worker.providers[store]
            assert isinstance(providers, DemoProviders)
            for table in ("program_talks", "crm_participations"):
                rows = providers.db.execute(
                    f"SELECT proposal_id FROM {table} WHERE status='confirmed'"
                )
                self.assertEqual(["p2"], [r["proposal_id"] for r in rows])
            self.assertEqual("completed", app.saga("p2")["state"])
        reopened = Store(dsn)
        with closing(reopened.db):
            self.assertEqual(2, reopened.one("SELECT count(*) FROM decisions")[0])
            selection = reopened.one("SELECT * FROM acceptance_resolutions")
            self.assertEqual(
                ("p1", "p2", "coord"),
                (
                    selection["replaced_id"],
                    selection["retained_id"],
                    selection["actor"],
                ),
            )
            self.assertEqual(
                "p2", reopened.one("SELECT proposal_id FROM accepted_slots")[0]
            )

    def test_resolution_protects_confirmed_talk_and_reassigns_released_reservation(
        self,
    ) -> None:
        dsn = self.import_snapshot(str(self.duplicate_fixture(status="confirmed")))
        store = Store(dsn)
        with closing(store.db):
            app = CFP(store)
            self.fails(409, app.resolve_acceptance, self.coord, "p2")
            self.fails(409, app.confirm, self.speaker, "p2")
            app.decline(self.speaker, "p1")
            self.fails(409, app.resolve_acceptance, self.coord, "p2")
            self.fails(409, app.confirm, self.speaker, "p2")
            app.integration_completed(
                "speaker.declined_after_confirmation", {"proposal_id": "p1"}
            )
            self.assertEqual(
                "p2", store.one("SELECT proposal_id FROM accepted_slots")[0]
            )
            self.assertEqual("confirmed", app.confirm(self.speaker, "p2")["status"])

    def test_approved_withdrawn_snapshot_keeps_access_only_with_exact_event(
        self,
    ) -> None:
        root = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(root) / "withdrawn.sqlite3"
        t = self.deadline.isoformat()
        with closing(sqlite3.connect(path)) as old, old:
            old.executescript(BASELINE)
            old.execute(
                """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""",
                (t, t),
            )
            for pid, approved in (("visible", 2), ("unverified", "2")):
                old.execute(
                    "INSERT INTO proposals VALUES(?,'r','speaker','withdrawn',2,NULL,?,?)",
                    (pid, t, t),
                )
                for n in (1, 2):
                    old.execute(
                        """INSERT INTO versions VALUES(?,?,'t','a','text','note','["speaker"]',?)""",
                        (pid, n, t),
                    )
                old.execute(
                    "INSERT INTO decisions VALUES(?,?,1,'revision_requested','fix',?)",
                    ("d" + pid, pid, t),
                )
                for kind, version in (
                    ("talk.submitted", 1),
                    ("talk.revision_approved", approved),
                ):
                    old.execute(
                        """INSERT INTO outbox(id,kind,payload,created_at,delivered_at)
                           VALUES(?,?,?,?,?)""",
                        (
                            pid + kind,
                            kind,
                            json.dumps({"proposal_id": pid, "version": version}),
                            t,
                            t,
                        ),
                    )
        dsn = self.import_snapshot(str(path))
        for _ in range(2):
            store = Store(dsn)
            with closing(store.db):
                app = CFP(store)
                view = app.detail("visible", self.coord, "coordinator")
                self.assertEqual([1, 2], [v["version"] for v in view["versions"]])
                self.assertEqual(
                    1,
                    sum(
                        s["step"] == "talk.revision_approved"
                        for s in view["saga"]["steps"]
                    ),
                )
                self.fails(403, app.detail, "unverified", self.coord, "coordinator")

    def test_cli_preserves_source_and_refuses_nonempty_destination(self) -> None:
        path = self.duplicate_fixture()
        before = path.read_bytes()
        dsn = test_dsn()
        script = Path(__file__).resolve().parents[1] / "import_sqlite.py"
        for code in (0, 1):
            result = subprocess.run(
                [sys.executable, str(script), str(path), "--shard", "1"],
                env={**os.environ, "SHARD_1_URL": dsn},
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(code, result.returncode, result.stderr)
            self.assertNotIn(dsn, result.stdout + result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(before, path.read_bytes())
        store = Store(dsn)
        with closing(store.db):
            self.assertEqual(2, store.one("SELECT count(*) FROM proposals")[0])

    def test_invalid_reference_rolls_back_entire_destination_before_retry(self) -> None:
        path = self.duplicate_fixture()
        with closing(sqlite3.connect(path)) as source, source:
            source.execute(
                "INSERT INTO notifications VALUES('missing','failed',2,'error',NULL)"
            )
        dsn = test_dsn()
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            import_database(path, dsn)
        store = Store(dsn)
        with closing(store.db):
            self.assertIsNone(store.get("SELECT 1 FROM rounds"))
            self.assertIsNone(store.get("SELECT 1 FROM proposals"))
        with closing(sqlite3.connect(path)) as source, source:
            source.execute("UPDATE notifications SET decision_id='dp1'")
        import_database(path, dsn)
        store = Store(dsn)
        with closing(store.db):
            self.assertEqual(2, store.one("SELECT attempts FROM notifications")[0])
            view = CFP(store).detail("p1", self.coord, "coordinator")
            self.assertNotEqual("error", view["notifications"][0]["last_error"])

    def test_adapter_and_queue_snapshots_import_in_same_transaction(self) -> None:
        path = self.duplicate_fixture()
        t = self.deadline.isoformat()
        with previous_release(str(path)) as source:
            eid = source.emit("talk.submitted", {"proposal_id": "p1", "version": 1})
            source.db.execute(
                "CREATE TABLE delivery_sources(id TEXT PRIMARY KEY,kind TEXT,payload TEXT,created_at TEXT)"
            )
            source.db.execute(
                "INSERT INTO delivery_sources VALUES(?,'talk.submitted','original',?)",
                (eid, t),
            )
            source.db.execute(
                "CREATE TABLE delivery_inbox(event_id TEXT,consumer TEXT,received_at TEXT,completed_at TEXT)"
            )
            source.db.execute(
                "INSERT INTO delivery_inbox VALUES(?,'program',?,?)", (eid, t, t)
            )
            source.db.execute(
                "CREATE TABLE dead_letters(failure_id TEXT PRIMARY KEY,message TEXT,attempts INTEGER,next_attempt_at TEXT,published_at TEXT)"
            )
            source.db.execute(
                "INSERT INTO dead_letters VALUES('dlq','payload',3,NULL,NULL)"
            )
        adapters = Path(str(path) + ".adapters.sqlite3")
        with closing(sqlite3.connect(adapters)) as old, old:
            old.executescript("""
                CREATE TABLE sent_messages(decision_id,proposal_id,recipient_id,subject,body,sent_at);
                CREATE TABLE processed_events(consumer,event_id,proposal_id,kind,processed_at);
                CREATE TABLE program_talks(proposal_id,edition_id,speaker_id,status,title,public_description,format,duration_minutes,language);
                INSERT INTO sent_messages VALUES('dp1','p1','speaker','subject','text','sent');
            """)
        dsn = test_dsn()
        with self.assertRaises(sqlite3.OperationalError):
            import_database(path, dsn)
        store = Store(dsn)
        with closing(store.db):
            self.assertIsNone(store.get("SELECT 1 FROM rounds"))
        with closing(sqlite3.connect(adapters)) as old, old:
            old.execute(
                "CREATE TABLE crm_participations(proposal_id,edition_id,speaker_id,status,slot_released)"
            )
        import_database(path, dsn)
        store = Store(dsn)
        with closing(store.db), closing(DemoProviders(dsn)) as providers:
            self.assertEqual(
                "original", store.one("SELECT payload FROM delivery_sources")[0]
            )
            self.assertEqual(t, store.one("SELECT completed_at FROM delivery_inbox")[0])
            self.assertEqual(3, store.one("SELECT attempts FROM dead_letters")[0])
            self.assertEqual(
                ["dp1"],
                [
                    r[0]
                    for r in providers.db.execute(
                        "SELECT decision_id FROM sent_messages"
                    )
                ],
            )
