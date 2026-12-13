import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from cfp import CFP, DomainError, Principal, Store
from domain_schema import BASELINE


def principal(uid, *permissions, edition="edition-1"):
    return Principal(
        uid, [{"name": permission, "edition_id": edition} for permission in permissions]
    )


COORDINATOR = (
    "round.manage",
    "proposal.manage",
    "review.assignment.manage",
    "decision.manage",
    "discussion.internal",
    "participation.expire",
    "notification.retry",
)
SPEAKER = (
    "proposal.submit",
    "proposal.edit",
    "proposal.withdraw",
    "discussion.speaker",
    "participation.confirm",
    "participation.decline",
)
REVIEWER = ("review.assignment.view", "review.submit")
SCORES = {"relevance": 4, "quality": 5}


class CFPTests(unittest.TestCase):
    def setUp(self):
        self.db = Store(":memory:")
        self.addCleanup(self.db.db.close)
        self.app = CFP(self.db)
        self.coord = principal("coord", *COORDINATOR)
        self.speaker = principal("speaker", *SPEAKER)
        self.other = principal("other", *SPEAKER)
        self.reviewer = principal("reviewer", *REVIEWER)
        self.reviewer2 = principal("reviewer2", *REVIEWER)
        self.reviewer3 = principal("reviewer3", *REVIEWER)
        self.deadline = datetime.now(UTC) + timedelta(days=1)
        self.round = self.app.open_round(
            self.coord, "edition-1", self.deadline.isoformat(), list(SCORES), 2, 3, "Конференция"
        )
        self.rid = self.round["id"]
        self.content = {
            "title": "Talk",
            "abstract": "Abstract",
            "public_description": "Public text",
            "committee_notes": "Private note",
            "authors": ["speaker"],
            "audience": "Developers",
            "benefit": "Deploy independently",
            "format": "Talk",
            "duration_minutes": 40,
            "language": "ru",
        }
        self.pid = self.submitted()

    def submitted(self):
        pid = self.app.create(self.speaker, self.rid, self.content)["id"]
        self.app.submit(self.speaker, pid)
        return pid

    def fails(self, code, fn, *args, **kwargs):
        with self.assertRaises(DomainError) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.status, code, error.exception.message)
        return error.exception.message

    def reviewed(self, pid=None):
        pid = pid or self.pid
        for reviewer in (self.reviewer, self.reviewer2):
            self.app.assign(self.coord, pid, reviewer)
            self.app.review(reviewer, pid, SCORES, "Reason " + reviewer)

    def publish(self, outcome="accepted", pid=None):
        pid = pid or self.pid
        self.reviewed(pid)
        self.app.close_round(self.coord, self.rid)
        decision = self.app.decide(self.coord, pid, outcome, "Feedback")
        return self.app.publish(self.coord, pid, decision["id"])

    def event(self, kind):
        row = self.db.get("SELECT payload FROM outbox WHERE kind=? ORDER BY rowid DESC", (kind,))
        return json.loads(row["payload"]) if row else None

    def events(self, kind):
        return self.db.get("SELECT COUNT(*) n FROM outbox WHERE kind=?", (kind,))["n"]

    def speaker_view(self):
        return self.app.detail(self.pid, self.speaker, "speaker")

    def committee_view(self):
        return self.app.detail(self.pid, self.coord, "coordinator")

    def test_partial_draft_is_private_and_requires_all_fields_on_submit(self):
        draft = self.app.create(self.speaker, self.rid, {"duration_minutes": None})
        pid = draft["id"]
        self.assertEqual("draft", draft["status"])
        self.assertEqual(["speaker"], draft["current_version"]["authors"])
        self.fails(403, self.app.detail, pid, self.coord, "coordinator")
        self.fails(403, self.app.message, self.coord, pid, "Question", "speaker")
        self.assertEqual(
            [self.pid], [p["id"] for p in self.app.list_for(self.coord, "coordinator")]
        )
        message = self.fails(400, self.app.submit, self.speaker, pid)
        for missing in (
            "название",
            "аудитория",
            "практическая польза",
            "язык",
            "формат",
            "длительность",
        ):
            self.assertIn(missing, message)
        self.assertEqual("draft", self.db.proposal(pid)["status"])
        self.app.edit(self.speaker, pid, {**self.content, "authors": ["other"]})
        self.fails(400, self.app.submit, self.speaker, pid)
        self.app.edit(self.speaker, pid, {"authors": ["speaker"]})
        self.assertEqual("submitted", self.app.submit(self.speaker, pid)["status"])
        self.fails(409, self.app.submit, self.speaker, pid)

    def test_invalid_content_never_overwrites_a_complete_submission(self):
        for field in (
            "title",
            "abstract",
            "public_description",
            "audience",
            "benefit",
            "format",
            "language",
        ):
            self.fails(400, self.app.edit, self.speaker, self.pid, {field: "  "})
        for duration in (None, 0, -1, 1.5, True):
            self.fails(400, self.app.edit, self.speaker, self.pid, {"duration_minutes": duration})
        self.assertEqual(1, len(self.speaker_view()["versions"]))

    def test_edits_before_deadline_keep_submitted_or_in_review_and_reset_counts(self):
        edited = self.app.edit(self.speaker, self.pid, {"title": "Better"})
        self.assertEqual("submitted", edited["status"])
        self.reviewed()
        edited = self.app.edit(self.speaker, self.pid, {"abstract": "Improved"})
        self.assertEqual("in_review", edited["status"])
        self.assertEqual(3, edited["approved_version"])
        self.assertEqual("Better", edited["current_version"]["title"])
        view = self.committee_view()
        self.assertEqual("Private note", view["current_version"]["committee_notes"])
        self.assertEqual(0, view["completed_reviews"])
        self.assertEqual(2, len(view["reviews"]))
        self.app.close_round(self.coord, self.rid)
        self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
        self.reviewed()
        self.assertEqual(2, self.committee_view()["completed_reviews"])

    def test_late_revision_rejections_keep_last_agreed_base_and_discussion(self):
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        for v in (2, 3):
            revised = self.app.edit(self.speaker, self.pid, {"title": f"Proposal {v}"})
            self.assertEqual("revision_pending", revised["status"])
            self.assertEqual(1, revised["approved_version"])
            self.assertEqual(1, revised["current_version"]["base_version"])
            self.app.message(self.coord, self.pid, "Question", "speaker", v)
            self.fails(409, self.app.review, self.reviewer, self.pid, SCORES, "Changed")
            self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
            restored = self.app.approve_revision(self.coord, self.pid, False)
            self.assertEqual("in_review", restored["status"])
            self.assertEqual(1, restored["version"])
            self.assertEqual(2, self.committee_view()["completed_reviews"])
        self.app.edit(self.speaker, self.pid, {"abstract": "Improved"})
        self.app.approve_revision(self.coord, self.pid, True)
        view = self.committee_view()
        self.assertEqual(4, view["approved_version"])
        self.assertEqual("Talk", view["current_version"]["title"])
        self.assertEqual("Private note", view["current_version"]["committee_notes"])
        self.assertEqual(
            ["approved", "rejected", "rejected", "approved"],
            [v["approval"] for v in view["versions"]],
        )
        self.assertEqual([2, 3], [m["version"] for m in view["messages"]])
        self.assertEqual("submitted", view["status"])
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        self.fails(409, self.app.decide, self.coord, self.pid, "accepted")

    def test_requested_revision_cannot_bypass_approval_or_new_reviews(self):
        self.publish("revision_requested")
        self.fails(409, self.app.submit, self.speaker, self.pid)
        self.app.edit(self.speaker, self.pid, {"title": "First suggestion"})
        self.app.approve_revision(self.coord, self.pid, False)
        self.assertEqual("revision_requested", self.speaker_view()["status"])
        self.app.edit(self.speaker, self.pid, {"title": "Final"})
        self.app.approve_revision(self.coord, self.pid, True)
        self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
        self.reviewed()
        self.app.decide(self.coord, self.pid, "accepted")
        self.assertEqual(
            ["revision_requested"], [d["outcome"] for d in self.speaker_view()["decisions"]]
        )

    def test_historical_and_rejected_coauthors_remain_recused(self):
        self.app.assign(self.coord, self.pid, self.reviewer)
        self.app.edit(self.speaker, self.pid, {"authors": ["speaker", "reviewer"]})
        self.assertEqual("submitted", self.speaker_view()["status"])
        self.app.edit(self.speaker, self.pid, {"authors": ["speaker"]})
        self.fails(409, self.app.assign, self.coord, self.pid, "reviewer")
        self.app.close_round(self.coord, self.rid)
        self.app.edit(self.speaker, self.pid, {"authors": ["speaker", "reviewer2"]})
        self.app.approve_revision(self.coord, self.pid, False)
        self.fails(409, self.app.assign, self.coord, self.pid, "reviewer2")
        for uid in ("speaker", "reviewer", "reviewer2"):
            recused = principal(uid, *COORDINATOR, *REVIEWER)
            self.fails(403, self.app.detail, self.pid, recused, "coordinator")
            self.fails(403, self.app.assign, recused, self.pid, "reviewer3")
            self.fails(403, self.app.decide, recused, self.pid, "accepted")

    def test_scoped_permissions_and_ownership(self):
        self.fails(403, self.app.detail, self.pid, self.other, "speaker")
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        self.fails(403, self.app.withdraw, principal("speaker", "proposal.submit"), self.pid)
        self.fails(
            403,
            self.app.detail,
            self.pid,
            principal("coord", *COORDINATOR, edition="other"),
            "coordinator",
        )
        mixed = Principal(
            "reviewer",
            self.reviewer.permissions + [{"name": "round.manage", "edition_id": "another-edition"}],
        )
        self.app.assign(self.coord, self.pid, mixed)
        self.assertEqual("reviewed", self.app.review(mixed, self.pid, SCORES, "Reason")["status"])
        self.fails(403, self.app.close_round, mixed, self.rid)

    def test_conflict_after_review_excludes_score_and_allows_replacement(self):
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        self.fails(400, self.app.conflict, self.reviewer, self.pid, "  ")
        self.app.conflict(self.reviewer, self.pid, "Prior collaboration")
        self.fails(403, self.app.review, self.reviewer, self.pid, SCORES, "Reason")
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        self.fails(
            403, self.app.detail, self.pid, principal("reviewer", *COORDINATOR), "coordinator"
        )
        self.fails(409, self.app.assign, self.coord, self.pid, self.reviewer)
        self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
        view = self.committee_view()
        self.assertEqual(1, view["completed_reviews"])
        self.assertEqual(2, len(view["reviews"]))
        self.app.assign(self.coord, self.pid, self.reviewer3)
        self.app.review(self.reviewer3, self.pid, SCORES, "Replacement")
        self.app.decide(self.coord, self.pid, "accepted")

    def test_removal_of_last_assignment_resets_status_and_count(self):
        self.reviewed()
        self.app.unassign(self.coord, self.pid, self.reviewer)
        self.assertEqual(1, self.committee_view()["completed_reviews"])
        self.app.conflict(self.reviewer2, self.pid, "Conflict")
        self.assertEqual(0, self.committee_view()["completed_reviews"])
        self.assertEqual("submitted", self.speaker_view()["status"])
        self.app.assign(self.coord, self.pid, self.reviewer3)
        self.app.unassign(self.coord, self.pid, self.reviewer3)
        self.assertEqual("submitted", self.speaker_view()["status"])
        self.fails(403, self.app.detail, self.pid, self.reviewer3, "reviewer")

    def test_scores_are_complete_integer_values_and_freeze_at_decision(self):
        self.app.assign(self.coord, self.pid, self.reviewer)
        self.fails(400, self.app.review, self.reviewer, self.pid, {"relevance": 4}, "Reason")
        for bad in (True, 1.5, 0, 6, "3", float("nan")):
            self.fails(
                400, self.app.review, self.reviewer, self.pid, {**SCORES, "quality": bad}, "Reason"
            )
        self.fails(400, self.app.review, self.reviewer, self.pid, SCORES, " ")
        self.reviewed()
        self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
        self.app.close_round(self.coord, self.rid)
        decision = self.app.decide(self.coord, self.pid, "accepted")
        self.fails(409, self.app.review, self.reviewer, self.pid, SCORES, "Changed")
        self.fails(409, self.app.conflict, self.reviewer, self.pid, "Conflict")
        self.app.publish(self.coord, self.pid, decision["id"])
        self.fails(409, self.app.review, self.reviewer, self.pid, SCORES, "Changed")

    def test_private_materials_and_messages_follow_role_and_assignment(self):
        self.app.edit(self.speaker, self.pid, {"title": "Edited"})
        self.reviewed()
        self.app.message(self.coord, self.pid, "Internal discussion", "internal")
        self.app.message(self.coord, self.pid, "Question", "speaker", 1)
        self.app.message(self.speaker, self.pid, "Answer", "speaker", 1)
        self.fails(403, self.app.message, self.speaker, self.pid, "Private", "internal")
        self.fails(
            403,
            self.app.message,
            principal("other", "discussion.internal"),
            self.pid,
            "Private",
            "internal",
        )
        self.fails(404, self.app.message, self.speaker, self.pid, "Bad reference", "speaker", 42)
        view = self.speaker_view()
        self.assertEqual(["Question", "Answer"], [m["body"] for m in view["messages"]])
        for private in (
            "committee_notes",
            "Private note",
            '"reviews"',
            "assignments",
            "Internal discussion",
            "saga",
        ):
            self.assertNotIn(private, json.dumps(view))
        reviewer = self.app.detail(self.pid, self.reviewer, "reviewer")
        self.assertEqual("Private note", reviewer["current_version"]["committee_notes"])
        self.assertEqual(3, len(reviewer["messages"]))
        self.assertEqual(["reviewer"], [r["reviewer_id"] for r in reviewer["reviews"]])

    def test_pre_submission_snapshots_are_private_but_still_recuse_their_authors(self):
        private = {
            "title": "Private idea",
            "committee_notes": "Discarded private note",
            "authors": ["speaker", "former"],
        }
        pid = self.app.create(self.speaker, self.rid, private)["id"]
        self.app.edit(self.speaker, pid, self.content)
        self.app.submit(self.speaker, pid)
        self.app.assign(self.coord, pid, self.reviewer)
        self.fails(409, self.app.assign, self.coord, pid, "former")
        self.fails(403, self.app.detail, pid, principal("former", *COORDINATOR), "coordinator")
        with self.db.atomic():
            self.db.db.execute(
                """INSERT INTO messages VALUES
                ('old',?,1,'speaker','speaker','Private draft message',?)""",
                (pid, self.deadline.isoformat()),
            )
        for actor, role in ((self.coord, "coordinator"), (self.reviewer, "reviewer")):
            view = self.app.detail(pid, actor, role)
            self.assertEqual([2], [v["version"] for v in view["versions"]])
            self.assertIsNone(view["current_version"]["base_version"])
            self.assertEqual([], view["messages"])
            for secret in (
                "Private idea",
                "Discarded private note",
                "former",
                "Private draft message",
            ):
                self.assertNotIn(secret, json.dumps(view))
        owner = self.app.detail(pid, self.speaker, "speaker")
        self.assertEqual([False, True], [v["discussion_allowed"] for v in owner["versions"]])
        self.assertEqual([], owner["messages"])
        for actor in (
            self.speaker,
            self.coord,
            principal("reviewer", *REVIEWER, "discussion.internal"),
        ):
            self.fails(404, self.app.message, actor, pid, "Wrong version", "speaker", 1)
        self.app.message(self.speaker, pid, "Visible question", "speaker", 2)
        self.app.close_round(self.coord, self.rid)
        self.app.edit(self.speaker, pid, {"title": "Rejected suggestion"})
        self.app.approve_revision(self.coord, pid, False)
        self.app.edit(self.speaker, pid, {"title": "Another suggestion"})
        view = self.app.detail(pid, self.coord, "coordinator")
        self.assertEqual([2, 3, 4], [v["version"] for v in view["versions"]])
        self.assertEqual([None, 2, 2], [v["base_version"] for v in view["versions"]])
        self.assertEqual(2, view["approved_version"])
        self.assertEqual(["Visible question"], [m["body"] for m in view["messages"]])

    def test_legacy_unproven_versions_stay_private_without_a_submission_event(self):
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
            migrated = Store(path)
            with closing(migrated.db):
                app = CFP(migrated)
                view = app.detail("p", self.coord, "coordinator")
                self.assertEqual([3, 4], [v["version"] for v in view["versions"]])
                self.assertEqual([None, 3], [v["base_version"] for v in view["versions"]])
                self.assertEqual([], view["messages"])
                self.fails(404, app.message, self.coord, "p", "Question", "speaker", 2)
                app.message(self.coord, "p", "Question", "speaker", 3)

    def test_active_assignment_requires_both_reviewer_permissions_to_change_review(self):
        self.reviewed()
        for permission in REVIEWER:
            partial = principal("reviewer", permission)
            self.fails(403, self.app.review, partial, self.pid, SCORES, "Changed")
            self.fails(403, self.app.conflict, partial, self.pid, "Conflict")
        no_view = principal("reviewer", "review.submit", "discussion.internal")
        self.fails(403, self.app.message, no_view, self.pid, "Comment", "internal")
        with_view = principal("reviewer", "review.assignment.view", "discussion.internal")
        self.app.message(with_view, self.pid, "Comment", "internal")
        self.assertEqual(2, self.committee_view()["completed_reviews"])
        self.app.unassign(self.coord, self.pid, "reviewer")
        self.assertEqual(1, self.committee_view()["completed_reviews"])

    def test_decision_is_private_until_publication_and_mail_is_independent(self):
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        decision = self.app.decide(self.coord, self.pid, "accepted", "Invitation")
        did = decision["id"]
        self.assertIsNone(decision["published_at"])
        self.assertEqual("decision_pending", self.committee_view()["status"])
        self.assertEqual([], self.committee_view()["notifications"])
        self.assertIsNone(self.event("talk.decision_published"))
        self.assertNotIn("outcome", self.event("talk.decision_made"))
        speaker = self.speaker_view()
        self.assertEqual("in_review", speaker["status"])
        self.assertEqual([], speaker["decisions"])
        self.assertTrue(speaker["changes_locked"])
        self.assertNotIn("Invitation", json.dumps(speaker))
        self.fails(409, self.app.confirm, self.speaker, self.pid)
        self.fails(409, self.app.decline, self.speaker, self.pid)
        self.fails(409, self.app.withdraw, self.speaker, self.pid)
        self.fails(403, self.app.publish, self.speaker, self.pid, did)
        self.fails(404, self.app.publish, self.coord, self.pid, "another")
        self.fails(404, self.app.retry_email, self.coord, did)
        published = self.app.publish(self.coord, self.pid, did)
        self.app.publish(self.coord, self.pid, did)
        self.assertEqual(1, self.events("talk.decision_published"))
        self.assertEqual(1, len(self.committee_view()["notifications"]))
        self.assertEqual("accepted", self.speaker_view()["status"])
        self.assertEqual("Invitation", self.speaker_view()["decisions"][0]["speaker_feedback"])
        self.assertEqual("pending", published["email_status"])
        with self.db.atomic():
            self.db.db.execute(
                "UPDATE notifications SET status='failed',attempts=2,next_attempt_at='later'"
            )
        self.fails(403, self.app.retry_email, self.reviewer, did)
        retry = self.app.retry_email(self.coord, did)
        self.assertEqual("pending", retry["status"])
        self.assertEqual(2, retry["attempts"])
        self.assertIsNone(retry["next_attempt_at"])
        with self.db.atomic():
            self.db.db.execute("UPDATE notifications SET status='sent'")
        self.assertEqual("sent", self.app.retry_email(self.coord, did)["status"])

    def test_rejection_withdrawal_and_decline_are_terminal(self):
        private = self.app.create(self.speaker, self.rid, {"abstract": "Unsubmitted draft"})["id"]
        self.app.withdraw(self.speaker, private)
        self.fails(403, self.app.detail, private, self.coord, "coordinator")
        withdrawn = self.submitted()
        self.app.assign(self.coord, withdrawn, self.reviewer)
        self.app.withdraw(self.speaker, withdrawn)
        self.fails(403, self.app.detail, withdrawn, self.reviewer, "reviewer")
        self.fails(409, self.app.withdraw, self.speaker, withdrawn)
        self.assertEqual("compensated", self.app.saga(withdrawn)["state"])
        self.publish("rejected")
        self.fails(409, self.app.withdraw, self.speaker, self.pid)
        self.fails(409, self.app.confirm, self.speaker, self.pid)
        self.fails(409, self.app.decline, self.speaker, self.pid)
        self.assertEqual("compensated", self.app.saga(self.pid)["state"])

    def test_one_acceptance_per_speaker_reserves_before_publication(self):
        second = self.submitted()
        self.reviewed()
        self.reviewed(second)
        self.app.close_round(self.coord, self.rid)
        first = self.app.decide(self.coord, self.pid, "accepted")
        self.fails(409, self.app.decide, self.coord, second, "accepted")
        self.app.publish(self.coord, self.pid, first["id"])
        self.fails(409, self.app.decide, self.coord, second, "accepted")
        self.fails(409, self.app.withdraw, self.speaker, self.pid)
        self.app.decline(self.speaker, self.pid)
        self.fails(409, self.app.withdraw, self.speaker, self.pid)
        self.assertEqual("compensated", self.app.saga(self.pid)["state"])
        self.assertIsNone(self.event("program.slot_released"))
        self.app.decide(self.coord, second, "accepted")

    def test_same_speaker_may_be_accepted_in_another_edition(self):
        self.publish()
        coord = principal("coord", *COORDINATOR, edition="edition-2")
        speaker = principal("speaker", *SPEAKER, edition="edition-2")
        reviewer = principal("reviewer", *REVIEWER, edition="edition-2")
        r = self.app.open_round(coord, "edition-2", self.deadline.isoformat(), list(SCORES), 1, 2)
        pid = self.app.create(speaker, r["id"], self.content)["id"]
        self.app.submit(speaker, pid)
        self.app.assign(coord, pid, reviewer)
        self.app.review(reviewer, pid, SCORES, "Independent review")
        self.app.close_round(coord, r["id"])
        self.assertEqual("accepted", self.app.decide(coord, pid, "accepted")["outcome"])

    def test_round_closes_once_and_expiry_is_measured_from_publication(self):
        self.reviewed()
        with patch("cfp.now", return_value=self.deadline.isoformat()):
            self.assertEqual({"closed": 1, "expired": 0}, self.app.tick())
            self.fails(409, self.app.create, self.speaker, self.rid, {})
            self.app.close_round(self.coord, self.rid)
            self.assertEqual(1, self.events("round.closed"))
            decision = self.app.decide(self.coord, self.pid, "accepted")
        published_at = self.deadline + timedelta(days=4)
        with patch("cfp.now", return_value=published_at.isoformat()):
            self.app.publish(self.coord, self.pid, decision["id"])
            self.assertEqual(
                (published_at + timedelta(days=3)).isoformat(),
                self.speaker_view()["confirmation_deadline"],
            )
            self.assertEqual(0, self.app.tick()["expired"])
        with patch("cfp.now", return_value=(published_at + timedelta(days=3)).isoformat()):
            self.fails(409, self.app.confirm, self.speaker, self.pid)
            self.fails(409, self.app.decline, self.speaker, self.pid)
            self.assertEqual({"closed": 0, "expired": 1}, self.app.tick())
            self.assertEqual(0, self.app.expire_confirmations(self.coord, "edition-1")["expired"])
            self.assertEqual("not_confirmed", self.speaker_view()["status"])
            self.fails(409, self.app.withdraw, self.speaker, self.pid)
            self.assertEqual(1, self.events("speaker.confirmation_expired"))
            self.assertIsNone(self.db.get("SELECT 1 FROM accepted_slots"))

    def test_confirmation_is_pivot_and_slot_release_waits_for_program(self):
        second = self.submitted()
        self.reviewed(second)
        self.publish()
        self.app.confirm(self.speaker, self.pid)
        self.fails(409, self.app.withdraw, self.speaker, self.pid)
        self.fails(409, self.app.decide, self.coord, second, "accepted")
        saga = self.app.saga(self.pid)
        self.assertTrue(saga["pivot_at"])
        self.assertEqual("notifying", saga["state"])
        confirmed = self.event("speaker.participation_confirmed")
        self.assertEqual(
            {
                "proposal_id",
                "version",
                "edition_id",
                "speaker_id",
                "title",
                "public_description",
                "format",
                "duration_minutes",
                "language",
            },
            set(confirmed),
        )
        self.app.integration_completed("speaker.participation_confirmed", confirmed)
        self.assertEqual("completed", self.app.saga(self.pid)["state"])
        self.app.decline(self.speaker, self.pid)
        self.assertEqual("releasing_slot", self.app.saga(self.pid)["state"])
        self.fails(409, self.app.withdraw, self.speaker, self.pid)
        self.fails(409, self.app.decline, self.speaker, self.pid)
        self.fails(409, self.app.decide, self.coord, second, "accepted")
        self.assertIsNone(self.event("program.slot_released"))
        declined = self.event("speaker.declined_after_confirmation")
        for _ in range(2):
            self.app.integration_completed("speaker.declined_after_confirmation", declined)
        self.assertEqual(1, self.events("program.slot_released"))
        self.assertEqual("notifying_release", self.app.saga(self.pid)["state"])
        self.app.decide(self.coord, second, "accepted")
        for _ in range(2):
            self.app.integration_completed(
                "program.slot_released", self.event("program.slot_released")
            )
        saga = self.app.saga(self.pid)
        self.assertEqual("compensated", saga["state"])
        self.assertEqual(1, sum(s["step"] == "slot_release_delivered" for s in saga["steps"]))

    def test_ack_after_decline_does_not_reverse_compensation(self):
        self.publish()
        self.app.confirm(self.speaker, self.pid)
        self.app.decline(self.speaker, self.pid)
        for _ in range(2):
            self.app.integration_completed(
                "speaker.participation_confirmed", self.event("speaker.participation_confirmed")
            )
        self.assertEqual("releasing_slot", self.app.saga(self.pid)["state"])
        self.assertEqual(
            1, sum(s["step"] == "confirmation_delivered" for s in self.app.saga(self.pid)["steps"])
        )

    def test_outer_transaction_rollback_keeps_saga_decision_and_events_consistent(self):
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        prior = self.app.saga(self.pid)
        with self.assertRaises(RuntimeError), self.db.atomic():
            decision = self.app.decide(self.coord, self.pid, "accepted")
            self.app.publish(self.coord, self.pid, decision["id"])
            self.app.confirm(self.speaker, self.pid)
            raise RuntimeError("Simulated interruption before commit")
        for table in ("commands", "accepted_slots", "decisions", "notifications"):
            self.assertIsNone(self.db.get(f"SELECT 1 FROM {table}"))
        self.assertEqual(0, self.events("talk.decision_made"))
        self.assertEqual(prior, self.app.saga(self.pid))
        self.assertEqual("in_review", self.speaker_view()["status"])
        with self.db.atomic():
            self.app.decide(self.coord, self.pid, "accepted")
            self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
        self.assertEqual(1, self.events("talk.decision_made"))

    def test_restart_preserves_unpublished_decision_and_retries(self):
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        decision = self.app.decide(self.coord, self.pid, "accepted")
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "restart.db")
            with closing(sqlite3.connect(path)) as dest:
                self.db.db.backup(dest)
            reopened = Store(path)
            try:
                resumed = CFP(reopened)
                self.assertEqual(self.app.saga(self.pid), resumed.saga(self.pid))
                self.assertIsNone(
                    reopened.get("SELECT published_at FROM decisions")["published_at"]
                )
                resumed.publish(self.coord, self.pid, decision["id"])
                resumed.confirm(self.speaker, self.pid)
            finally:
                reopened.db.close()
            restored = Store(path)
            try:
                self.assertEqual("notifying", CFP(restored).saga(self.pid)["state"])
                self.assertEqual(
                    "pending", restored.get("SELECT status FROM notifications")["status"]
                )
                self.assertIsNone(
                    restored.get("""SELECT delivered_at FROM outbox
                    WHERE kind='speaker.participation_confirmed'""")["delivered_at"]
                )
            finally:
                restored.db.close()

    def test_concurrent_committee_members_can_only_reserve_one_talk(self):
        other = self.submitted()
        self.reviewed()
        self.reviewed(other)
        self.app.close_round(self.coord, self.rid)
        start = Barrier(2, timeout=5)

        def reserve(store, pid):
            start.wait()
            try:
                return CFP(store).decide(self.coord, pid, "accepted")["outcome"]
            except DomainError as error:
                return str(error.status)

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "concurrent.db")
            with closing(sqlite3.connect(path)) as dest:
                self.db.db.backup(dest)
            first, second = Store(path), Store(path)
            with closing(first.db), closing(second.db), ThreadPoolExecutor(max_workers=2) as pool:
                results = pool.map(reserve, (first, second), (self.pid, other))
                self.assertEqual(["409", "accepted"], sorted(results))
                self.assertEqual(1, first.get("SELECT COUNT(*) FROM decisions")[0])
                self.assertEqual(1, first.get("SELECT COUNT(*) FROM accepted_slots")[0])
                self.assertEqual(
                    1, first.get("SELECT COUNT(*) FROM outbox WHERE kind='talk.decision_made'")[0]
                )

    def test_old_schema_migrates_without_losing_versions_notes_or_notifications(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "old.db")
            old = sqlite3.connect(path)
            old.executescript(BASELINE)
            t = self.deadline.isoformat()
            old.execute(
                """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""", (t, t)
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
                "INSERT INTO decisions VALUES('d','p',1,'revision_requested','feedback',?)", (t,)
            )
            old.execute(
                "INSERT INTO decisions VALUES('d2','p',3,'revision_requested','feedback',?)", (t,)
            )
            old.execute("INSERT INTO notifications VALUES('d','failed',2,'error',NULL)")
            old.commit()
            old.close()
            migrated = Store(path)
            try:
                app = CFP(migrated)
                view = app.detail("p", self.coord, "coordinator")
                self.assertEqual(3, view["approved_version"])
                self.assertEqual(
                    ["approved", "rejected", "approved", "rejected", "pending"],
                    [v["approval"] for v in view["versions"]],
                )
                self.assertEqual([None, 1, 1, 3, 3], [v["base_version"] for v in view["versions"]])
                self.assertEqual("private", view["current_version"]["committee_notes"])
                self.assertEqual(t, view["decisions"][0]["published_at"])
                self.assertEqual(2, view["notifications"][0]["attempts"])
                self.assertEqual(3, app.approve_revision(self.coord, "p", False)["version"])
                self.assertEqual(
                    "feedback",
                    app.detail("p", self.speaker, "speaker")["decisions"][0]["speaker_feedback"],
                )
                app.set_confirmation_days(self.coord, "r", 4)
                self.assertEqual(4, app.round("r")["confirmation_days"])
            finally:
                migrated.db.close()

    def test_legacy_withdrawal_requires_submission_evidence_even_after_prior_migration(self):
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
                    "INSERT INTO assignments VALUES('private','reviewer','assigned',?)", (t,)
                )
                for event_id in ("first", "duplicate"):
                    old.execute(
                        "INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,'talk.submitted',?,?)",
                        (event_id, json.dumps({"proposal_id": "submitted", "version": 1}), t),
                    )
                old.execute(
                    "INSERT INTO outbox(id,kind,payload,created_at) VALUES('malformed','talk.submitted','{',?)",
                    (t,),
                )
            migrated = Store(path)
            with closing(migrated.db):
                app = CFP(migrated)
                self.assertEqual(
                    ["submitted"], [p["id"] for p in app.list_for(self.coord, "coordinator")]
                )
                self.assertEqual(
                    "withdrawn", app.detail("private", self.speaker, "speaker")["status"]
                )
                self.fails(403, app.detail, "private", self.coord, "coordinator")
                self.fails(403, app.detail, "private", self.reviewer, "reviewer")
                self.fails(403, app.message, self.coord, "private", "Question", "internal")
                self.fails(403, app.detail, "prior", self.coord, "coordinator")
                # Reproduce an already upgraded store with an old submission
                # record but only a generic migration marker in the saga.
                with migrated.atomic():
                    migrated.emit("talk.submitted", {"proposal_id": "prior", "version": 1})
            for _ in range(2):
                restored = Store(path)
                with closing(restored.db):
                    app = CFP(restored)
                    self.fails(403, app.detail, "private", self.coord, "coordinator")
                    for pid in ("submitted", "prior"):
                        self.assertEqual(
                            "withdrawn", app.detail(pid, self.coord, "coordinator")["status"]
                        )
                        steps = app.saga(pid)["steps"]
                        self.assertEqual(
                            ["migration", "legacy_submitted"], [s["step"] for s in steps]
                        )
                    self.assertEqual("first", app.saga("submitted")["steps"][-1]["event_id"])

    def test_legacy_acceptances_receive_a_full_window_only_on_explicit_round_update(self):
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
            migrated = Store(path)
            with closing(migrated.db), patch("cfp.now", return_value=t.isoformat()):
                app = CFP(migrated)
                self.assertEqual(0, app.tick()["expired"])
                self.fails(403, app.set_confirmation_days, self.speaker, "edition-1", 3)
                self.fails(400, app.set_confirmation_days, self.coord, "edition-1", 0)
                self.assertIsNone(migrated.proposal("pending")["confirmation_deadline"])
                result = app.set_confirmation_days(self.coord, "edition-1", 3)
                self.assertEqual(
                    {"id": "edition-1", "confirmation_days": 3, "assigned_deadlines": 2}, result
                )
            restored = Store(path)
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
                self.assertEqual(existing, restored.proposal("dated")["confirmation_deadline"])
                for pid in ("confirmed", "foreign"):
                    self.assertIsNone(restored.proposal(pid)["confirmation_deadline"])
                with patch("cfp.now", return_value=(t + timedelta(days=3)).isoformat()):
                    self.assertEqual(2, app.tick()["expired"])
                    self.assertEqual(0, app.tick()["expired"])

    def test_old_submissions_are_restored_per_snapshot_without_sharing_a_later_draft(self):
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
            first = Store(path)
            with closing(first.db):
                app = CFP(first)
                self.fails(403, app.detail, "draft-withdrawn", self.coord, "coordinator")
                self.assertEqual([], app.list_for(self.coord, "coordinator"))
                with first.atomic():
                    # Mimic a previous upgrade that only imported the first
                    # event and guessed a version for a different submission.
                    for version in (2, 2, 3):
                        first.emit(
                            "talk.submitted", {"proposal_id": "published", "version": version}
                        )
                    unverified = first.emit("talk.submitted", {"proposal_id": "draft-withdrawn"})
                    first.db.execute(
                        """INSERT INTO saga_steps(proposal_id,version,step,state,event_id,created_at)
                        VALUES('draft-withdrawn',2,'legacy_submitted','compensated',?,?)""",
                        (unverified, t),
                    )
                    for version in (True, "2", 2.5):
                        first.emit(
                            "talk.submitted", {"proposal_id": "draft-withdrawn", "version": version}
                        )
            for _ in range(2):
                restored = Store(path)
                with closing(restored.db):
                    app = CFP(restored)
                    self.fails(403, app.detail, "draft-withdrawn", self.coord, "coordinator")
                    self.fails(
                        403, app.message, self.coord, "draft-withdrawn", "Question", "internal"
                    )
                    self.assertEqual(
                        "legacy_unverified", app.saga("draft-withdrawn")["steps"][-1]["step"]
                    )
                    self.assertEqual(
                        ["published"], [p["id"] for p in app.list_for(self.coord, "coordinator")]
                    )
                    public = app.detail("published", self.coord, "coordinator")
                    self.assertEqual([1, 2, 3], [v["version"] for v in public["versions"]])
                    self.assertEqual(
                        [1, 2, 3],
                        [
                            s["version"]
                            for s in public["saga"]["steps"]
                            if s["step"] == "legacy_submitted"
                        ],
                    )
                    self.assertEqual(["v2 discussion"], [m["body"] for m in public["messages"]])
                    self.assertEqual(
                        "v2 discussion",
                        app.detail("published", self.speaker, "speaker")["messages"][0]["body"],
                    )

    def test_invalid_stored_reviews_do_not_meet_the_decision_threshold(self):
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        bad = [
            ({"relevance": 99, "quality": 5}, "Out of range"),
            ({"relevance": True, "quality": 5}, "Boolean"),
            ({"relevance": 2.5, "quality": 5}, "Fraction"),
            ({"relevance": "3", "quality": 5}, "String"),
            ({"relevance": 4}, "Incomplete"),
            ({**SCORES, "extra": 1}, "Additional key"),
            (SCORES, "   "),
            ({"relevance": float("nan"), "quality": 5}, "Nonfinite"),
            ([], "Array"),
            (None, "Broken JSON"),
        ]
        for scores, reason in bad:
            with self.subTest(reason=reason):
                raw = json.dumps(scores) if scores is not None else "{"
                with self.db.atomic():
                    self.db.db.execute(
                        """UPDATE reviews SET scores=?,justification=?
                        WHERE proposal_id=? AND reviewer_id='reviewer2'""",
                        (raw, reason, self.pid),
                    )
                view = self.committee_view()
                self.assertEqual(1, view["completed_reviews"])
                self.assertEqual(2, len(view["reviews"]))
                self.assertFalse(
                    next(r["counted"] for r in view["reviews"] if r["reviewer_id"] == "reviewer2")
                )
                self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
                self.assertEqual(
                    raw, self.db.get("SELECT scores FROM reviews WHERE reviewer_id='reviewer2'")[0]
                )
        with self.db.atomic():
            self.db.db.execute("""UPDATE reviews SET scores='{"relevance":4.0,"quality":5.0}',
                justification='Legacy HTTP values' WHERE reviewer_id='reviewer2'""")
        self.assertEqual(2, self.committee_view()["completed_reviews"])
        self.assertEqual("accepted", self.app.decide(self.coord, self.pid, "accepted")["outcome"])

    def test_legacy_pending_outbox_resumes_instead_of_skipping_program_ack(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "old.db")
            old = sqlite3.connect(path)
            old.executescript(BASELINE)
            t = self.deadline.isoformat()
            old.execute(
                """INSERT INTO rounds VALUES('r','edition-1',?,'["one"]',1,'closed',?)""", (t, t)
            )
            for pid, status, event in (
                ("x", "confirmed", "speaker.participation_confirmed"),
                ("y", "declined_after_confirmation", "speaker.declined_after_confirmation"),
            ):
                old.execute(
                    "INSERT INTO proposals VALUES(?,'r',?,?,1,NULL,?,?)", (pid, pid, status, t, t)
                )
                old.execute(
                    "INSERT INTO outbox(id,kind,payload,created_at) VALUES(?,?,?,?)",
                    (pid, event, json.dumps({"proposal_id": pid}), t),
                )
            old.commit()
            old.close()
            migrated = Store(path)
            try:
                app = CFP(migrated)
                self.assertEqual("notifying", app.saga("x")["state"])
                self.assertEqual("releasing_slot", app.saga("y")["state"])
                self.assertEqual(2, migrated.get("SELECT COUNT(*) FROM accepted_slots")[0])
                app.integration_completed("speaker.participation_confirmed", {"proposal_id": "x"})
                app.integration_completed(
                    "speaker.declined_after_confirmation", {"proposal_id": "y"}
                )
                self.assertEqual("completed", app.saga("x")["state"])
                self.assertEqual("notifying_release", app.saga("y")["state"])
                self.assertIsNotNone(
                    migrated.get("SELECT 1 FROM outbox WHERE kind='program.slot_released'")
                )
                self.assertEqual(1, migrated.get("SELECT COUNT(*) FROM accepted_slots")[0])
            finally:
                migrated.db.close()


if __name__ == "__main__":
    unittest.main()
