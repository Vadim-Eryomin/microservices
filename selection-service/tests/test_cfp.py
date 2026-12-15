import json
import os
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any
from unittest.mock import patch

import psycopg

from cfp import CFP, DomainError, Principal, Store, connect
from delivery import Delivery
from delivery.adapters import DemoProviders
from tests.pg import test_dsn


def principal(uid: str, *permissions: str, edition: str = "edition-1") -> Principal:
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
    def setUp(self) -> None:
        self.db = Store(test_dsn())
        self.addCleanup(self.db.close)
        self.app = CFP(self.db)
        self.coord = principal("coord", *COORDINATOR)
        self.speaker = principal("speaker", *SPEAKER)
        self.other = principal("other", *SPEAKER)
        self.reviewer = principal("reviewer", *REVIEWER)
        self.reviewer2 = principal("reviewer2", *REVIEWER)
        self.reviewer3 = principal("reviewer3", *REVIEWER)
        self.deadline = datetime.now(UTC) + timedelta(days=1)
        self.round = self.app.open_round(
            self.coord,
            "edition-1",
            self.deadline.isoformat(),
            list(SCORES),
            2,
            3,
            "Конференция",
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

    def submitted(self) -> str:
        pid: str = self.app.create(self.speaker, self.rid, self.content)["id"]
        self.app.submit(self.speaker, pid)
        return pid

    def fails(
        self, code: int, fn: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> str:
        with self.assertRaises(DomainError) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.status, code, error.exception.message)
        return error.exception.message

    def reviewed(self, pid: str | None = None) -> None:
        pid = pid or self.pid
        for reviewer in (self.reviewer, self.reviewer2):
            self.app.assign(self.coord, pid, reviewer)
            self.app.review(reviewer, pid, SCORES, "Reason " + reviewer)

    def publish(
        self, outcome: str = "accepted", pid: str | None = None
    ) -> dict[str, Any]:
        pid = pid or self.pid
        self.reviewed(pid)
        self.app.close_round(self.coord, self.rid)
        decision = self.app.decide(self.coord, pid, outcome, "Feedback")
        return self.app.publish(self.coord, pid, decision["id"])

    def event(self, kind: str) -> Any:
        row = self.db.get(
            "SELECT payload FROM outbox WHERE kind=%s ORDER BY seq DESC", (kind,)
        )
        return json.loads(row["payload"]) if row else None

    def events(self, kind: str) -> int:
        return int(
            self.db.one("SELECT COUNT(*) n FROM outbox WHERE kind=%s", (kind,))["n"]
        )

    def speaker_view(self) -> dict[str, Any]:
        return self.app.detail(self.pid, self.speaker, "speaker")

    def committee_view(self) -> dict[str, Any]:
        return self.app.detail(self.pid, self.coord, "coordinator")

    def test_partial_draft_is_private_and_requires_all_fields_on_submit(self) -> None:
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

    def test_invalid_content_never_overwrites_a_complete_submission(self) -> None:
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
        for duration in (None, 0, -1, 1.5, True, 2**31):
            self.fails(
                400,
                self.app.edit,
                self.speaker,
                self.pid,
                {"duration_minutes": duration},
            )
        self.assertEqual(1, len(self.speaker_view()["versions"]))

    def test_edits_before_deadline_keep_submitted_or_in_review_and_reset_counts(
        self,
    ) -> None:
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

    def test_late_revision_rejections_keep_last_agreed_base_and_discussion(
        self,
    ) -> None:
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

    def test_noop_preserves_reviews_and_never_opens_revision_approval(self) -> None:
        self.reviewed()
        original = self.app.saga(self.pid)
        modified = self.speaker_view()["updated_at"]
        for patch_data in (self.content, {"title": self.content["title"]}, {}):
            unchanged = self.app.edit(self.speaker, self.pid, patch_data)
            self.assertTrue(unchanged["unchanged"])
            self.assertEqual(modified, unchanged["updated_at"])
            self.assertEqual(1, unchanged["version"])
            self.assertEqual(2, self.committee_view()["completed_reviews"])
        self.app.close_round(self.coord, self.rid)
        for patch_data in ({}, self.content):
            view = self.app.edit(self.speaker, self.pid, patch_data)
            self.assertEqual("in_review", view["status"])
            self.assertEqual(original, self.app.saga(self.pid))
            self.assertEqual(1, len(view["versions"]))
        self.assertEqual(0, self.events("talk.revision_proposed"))
        self.assertEqual(0, self.events("talk.updated"))
        # A change in private notes alone is substantive.
        self.app.edit(self.speaker, self.pid, {"committee_notes": "Changed note"})
        self.assertEqual("revision_pending", self.committee_view()["status"])
        self.assertEqual(1, self.events("talk.revision_proposed"))

    def test_recusal_during_revision_survives_rejection_and_preserves_pending_state(
        self,
    ) -> None:
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        self.app.edit(self.speaker, self.pid, {"title": "Changed"})
        self.app.conflict(self.reviewer, self.pid, "Relationship")
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        self.fails(409, self.app.review, self.reviewer2, self.pid, SCORES, "Changed")
        self.app.conflict(self.reviewer2, self.pid, "Relationship")
        pending = self.committee_view()
        self.assertEqual("revision_pending", pending["status"])
        self.assertEqual("awaiting_revision_approval", pending["saga"]["state"])
        self.assertEqual(2, pending["version"])
        self.assertTrue(all(a["status"] == "removed" for a in pending["assignments"]))
        self.app.approve_revision(self.coord, self.pid, False)
        restored = self.committee_view()
        self.assertEqual(
            (1, "submitted", 0),
            (restored["version"], restored["status"], restored["completed_reviews"]),
        )
        self.assertEqual(2, len(restored["conflicts"]))
        self.assertTrue(all(not r["counted"] for r in restored["reviews"]))
        self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
        self.fails(409, self.app.assign, self.coord, self.pid, self.reviewer)
        self.app.assign(self.coord, self.pid, self.reviewer3)
        self.app.review(self.reviewer3, self.pid, SCORES, "Replacement")
        self.assertEqual(1, self.committee_view()["completed_reviews"])

    def test_draft_discussion_and_reviewer_events_minimize_payloads(self) -> None:
        self.assertEqual(1, self.events("talk.draft_saved"))
        draft = self.app.create(self.speaker, self.rid, {"title": "Private idea"})
        self.app.edit(self.speaker, draft["id"], {"title": "Changed idea"})
        self.app.edit(self.speaker, draft["id"], {})
        self.assertEqual(3, self.events("talk.draft_saved"))
        fields = {"proposal_id", "speaker_id", "edition_id", "version"}
        self.assertEqual(fields, set(self.event("talk.draft_saved")))
        self.assertEqual(2, self.event("talk.draft_saved")["version"])
        self.fails(403, self.app.detail, draft["id"], self.coord, "coordinator")
        self.app.edit(self.speaker, self.pid, {"title": "Updated"})
        self.reviewed()
        assigned = self.event("talk.reviewer_assigned")
        self.assertEqual(fields | {"reviewer_id", "assigned_at"}, set(assigned))
        self.assertEqual("reviewer2", assigned["reviewer_id"])
        self.assertEqual(
            self.db.one(
                "SELECT assigned_at FROM assignments WHERE reviewer_id='reviewer2'"
            )[0],
            assigned["assigned_at"],
        )
        self.assertEqual("reviewer2", self.event("talk.reviewed")["reviewer_id"])
        current_state = self.app.saga(self.pid)["state"]
        m = self.app.message(self.coord, self.pid, "Sensitive message", "internal", 1)
        event = self.event("talk.message_posted")
        self.assertEqual(fields | {"visibility", "message_id"}, set(event))
        self.assertEqual(
            (1, "internal", m["id"]),
            (event["version"], event["visibility"], event["message_id"]),
        )
        self.assertEqual(current_state, self.app.saga(self.pid)["state"])
        self.app.unassign(self.coord, self.pid, self.reviewer)
        self.app.conflict(self.reviewer2, self.pid, "Sensitive reason")
        self.assertEqual("reviewer", self.event("talk.reviewer_removed")["reviewer_id"])
        self.assertEqual(
            "reviewer2", self.event("talk.conflict_recorded")["reviewer_id"]
        )
        for kind in (
            "talk.reviewer_removed",
            "talk.conflict_recorded",
            "talk.reviewed",
        ):
            self.assertEqual(fields | {"reviewer_id"}, set(self.event(kind)))

    def test_requested_revision_cannot_bypass_approval_or_new_reviews(self) -> None:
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
            ["revision_requested"],
            [d["outcome"] for d in self.speaker_view()["decisions"]],
        )

    def test_historical_and_rejected_coauthors_remain_recused(self) -> None:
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

    def test_scoped_permissions_and_ownership(self) -> None:
        self.fails(403, self.app.detail, self.pid, self.other, "speaker")
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        self.fails(
            403, self.app.withdraw, principal("speaker", "proposal.submit"), self.pid
        )
        self.fails(
            403,
            self.app.detail,
            self.pid,
            principal("coord", *COORDINATOR, edition="other"),
            "coordinator",
        )
        mixed = Principal(
            "reviewer",
            self.reviewer.permissions
            + [{"name": "round.manage", "edition_id": "another-edition"}],
        )
        self.app.assign(self.coord, self.pid, mixed)
        self.assertEqual(
            "reviewed", self.app.review(mixed, self.pid, SCORES, "Reason")["status"]
        )
        self.fails(403, self.app.close_round, mixed, self.rid)

    def test_conflict_after_review_excludes_score_and_allows_replacement(self) -> None:
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        self.fails(400, self.app.conflict, self.reviewer, self.pid, "  ")
        self.app.conflict(self.reviewer, self.pid, "Prior collaboration")
        self.fails(403, self.app.review, self.reviewer, self.pid, SCORES, "Reason")
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        self.fails(
            403,
            self.app.detail,
            self.pid,
            principal("reviewer", *COORDINATOR),
            "coordinator",
        )
        self.fails(409, self.app.assign, self.coord, self.pid, self.reviewer)
        self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
        view = self.committee_view()
        self.assertEqual(1, view["completed_reviews"])
        self.assertEqual(2, len(view["reviews"]))
        self.app.assign(self.coord, self.pid, self.reviewer3)
        self.app.review(self.reviewer3, self.pid, SCORES, "Replacement")
        self.app.decide(self.coord, self.pid, "accepted")

    def test_removal_of_last_assignment_resets_status_and_count(self) -> None:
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

    def test_scores_are_complete_integer_values_and_freeze_at_decision(self) -> None:
        self.app.assign(self.coord, self.pid, self.reviewer)
        self.fails(
            400, self.app.review, self.reviewer, self.pid, {"relevance": 4}, "Reason"
        )
        for bad in (True, 1.5, 0, 6, "3", float("nan")):
            self.fails(
                400,
                self.app.review,
                self.reviewer,
                self.pid,
                {**SCORES, "quality": bad},
                "Reason",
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

    def test_private_materials_and_messages_follow_role_and_assignment(self) -> None:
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
        self.fails(
            404,
            self.app.message,
            self.speaker,
            self.pid,
            "Bad reference",
            "speaker",
            42,
        )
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

    def test_pre_submission_snapshots_are_private_but_still_recuse_their_authors(
        self,
    ) -> None:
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
        self.fails(
            403, self.app.detail, pid, principal("former", *COORDINATOR), "coordinator"
        )
        with self.db.atomic():
            self.db.db.execute(
                """INSERT INTO messages VALUES
                ('old',%s,1,'speaker','speaker','Private draft message',%s)""",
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
        self.assertEqual(
            [False, True], [v["discussion_allowed"] for v in owner["versions"]]
        )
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

    def test_active_assignment_requires_both_reviewer_permissions_to_change_review(
        self,
    ) -> None:
        self.reviewed()
        for permission in REVIEWER:
            partial = principal("reviewer", permission)
            self.fails(403, self.app.review, partial, self.pid, SCORES, "Changed")
            self.fails(403, self.app.conflict, partial, self.pid, "Conflict")
        no_view = principal("reviewer", "review.submit", "discussion.internal")
        self.fails(403, self.app.message, no_view, self.pid, "Comment", "internal")
        with_view = principal(
            "reviewer", "review.assignment.view", "discussion.internal"
        )
        self.app.message(with_view, self.pid, "Comment", "internal")
        self.assertEqual(2, self.committee_view()["completed_reviews"])
        self.app.unassign(self.coord, self.pid, "reviewer")
        self.assertEqual(1, self.committee_view()["completed_reviews"])

    def test_decision_is_private_until_publication_and_mail_is_independent(
        self,
    ) -> None:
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
        self.assertEqual(
            "Invitation", self.speaker_view()["decisions"][0]["speaker_feedback"]
        )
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

    def test_rejection_withdrawal_and_decline_are_terminal(self) -> None:
        private = self.app.create(
            self.speaker, self.rid, {"abstract": "Unsubmitted draft"}
        )["id"]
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

    def test_review_snapshots_survive_publication_and_multiple_review_cycles(
        self,
    ) -> None:
        self.publish("revision_requested")
        first = self.committee_view()["decisions"][0]["counted_reviews"]
        self.assertEqual(
            {"reviewer", "reviewer2"}, {row["reviewer_id"] for row in first}
        )
        self.assertEqual(SCORES, first[0]["scores"])
        self.assertEqual(0, self.committee_view()["completed_reviews"])
        self.app.edit(self.speaker, self.pid, {"title": "New version"})
        self.app.approve_revision(self.coord, self.pid, True)
        self.reviewed()
        self.app.assign(self.coord, self.pid, self.reviewer3)
        self.app.review(self.reviewer3, self.pid, SCORES, "Withdrawn rating")
        self.app.conflict(self.reviewer3, self.pid, "Prior collaboration")
        self.app.review(
            self.reviewer, self.pid, {"relevance": 1, "quality": 2}, "Changed opinion"
        )
        second = self.app.decide(self.coord, self.pid, "rejected")
        self.app.publish(self.coord, self.pid, second["id"])
        view = self.committee_view()
        self.assertEqual(0, view["completed_reviews"])
        self.assertTrue(all(a["status"] == "removed" for a in view["assignments"]))
        self.assertEqual(first, view["decisions"][0]["counted_reviews"])
        ratings = view["decisions"][1]["counted_reviews"]
        self.assertEqual(2, len(ratings))
        self.assertTrue(all(r["version"] == 2 for r in ratings))
        self.assertNotIn("reviewer3", {r["reviewer_id"] for r in ratings})
        self.assertIn("Changed opinion", {r["justification"] for r in ratings})
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        for private in ("counted_reviews", "Changed opinion", "reviewer3"):
            self.assertNotIn(private, json.dumps(self.speaker_view()))

    def test_one_acceptance_per_speaker_reserves_before_publication(self) -> None:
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

    def test_same_speaker_may_be_accepted_in_another_edition(self) -> None:
        self.publish()
        coord = principal("coord", *COORDINATOR, edition="edition-2")
        speaker = principal("speaker", *SPEAKER, edition="edition-2")
        reviewer = principal("reviewer", *REVIEWER, edition="edition-2")
        r = self.app.open_round(
            coord, "edition-2", self.deadline.isoformat(), list(SCORES), 1, 2
        )
        pid = self.app.create(speaker, r["id"], self.content)["id"]
        self.app.submit(speaker, pid)
        self.app.assign(coord, pid, reviewer)
        self.app.review(reviewer, pid, SCORES, "Independent review")
        self.app.close_round(coord, r["id"])
        self.assertEqual("accepted", self.app.decide(coord, pid, "accepted")["outcome"])

    def test_round_closes_once_and_expiry_is_measured_from_publication(self) -> None:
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
        with patch(
            "cfp.now", return_value=(published_at + timedelta(days=3)).isoformat()
        ):
            self.fails(409, self.app.confirm, self.speaker, self.pid)
            self.fails(409, self.app.decline, self.speaker, self.pid)
            self.assertEqual({"closed": 0, "expired": 1}, self.app.tick())
            self.assertEqual(
                0, self.app.expire_confirmations(self.coord, "edition-1")["expired"]
            )
            self.assertEqual("not_confirmed", self.speaker_view()["status"])
            self.fails(409, self.app.withdraw, self.speaker, self.pid)
            self.assertEqual(1, self.events("speaker.confirmation_expired"))
            self.assertIsNone(self.db.get("SELECT 1 FROM accepted_slots"))

    def test_confirmation_is_pivot_and_slot_release_waits_for_program(self) -> None:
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
            self.app.integration_completed(
                "speaker.declined_after_confirmation", declined
            )
        self.assertEqual(1, self.events("program.slot_released"))
        self.assertEqual("notifying_release", self.app.saga(self.pid)["state"])
        self.app.decide(self.coord, second, "accepted")
        for _ in range(2):
            self.app.integration_completed(
                "program.slot_released", self.event("program.slot_released")
            )
        saga = self.app.saga(self.pid)
        self.assertEqual("compensated", saga["state"])
        self.assertEqual(
            1, sum(s["step"] == "slot_release_delivered" for s in saga["steps"])
        )

    def test_ack_after_decline_does_not_reverse_compensation(self) -> None:
        self.publish()
        self.app.confirm(self.speaker, self.pid)
        self.app.decline(self.speaker, self.pid)
        for _ in range(2):
            self.app.integration_completed(
                "speaker.participation_confirmed",
                self.event("speaker.participation_confirmed"),
            )
        self.assertEqual("releasing_slot", self.app.saga(self.pid)["state"])
        self.assertEqual(
            1,
            sum(
                s["step"] == "confirmation_delivered"
                for s in self.app.saga(self.pid)["steps"]
            ),
        )

    def test_outer_transaction_rollback_keeps_saga_decision_and_events_consistent(
        self,
    ) -> None:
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

    def test_restart_preserves_unpublished_decision_and_retries(self) -> None:
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        decision = self.app.decide(self.coord, self.pid, "accepted")
        path = self.db.path
        reopened = Store(path)
        try:
            resumed = CFP(reopened)
            self.assertEqual(self.app.saga(self.pid), resumed.saga(self.pid))
            self.assertIsNone(
                reopened.one("SELECT published_at FROM decisions")["published_at"]
            )
            resumed.publish(self.coord, self.pid, decision["id"])
            resumed.confirm(self.speaker, self.pid)
        finally:
            reopened.db.close()
        restored = Store(path)
        try:
            self.assertEqual("notifying", CFP(restored).saga(self.pid)["state"])
            self.assertEqual(
                "pending", restored.one("SELECT status FROM notifications")["status"]
            )
            self.assertIsNone(
                restored.one("""SELECT delivered_at FROM outbox
                WHERE kind='speaker.participation_confirmed'""")["delivered_at"]
            )
        finally:
            restored.db.close()

    def test_disconnect_aborts_outer_command_and_recovers_on_the_next_command(
        self,
    ) -> None:
        original = self.db.db
        with self.assertRaises(psycopg.OperationalError), self.db.atomic():
            self.app.assign(self.coord, self.pid, self.reviewer)
            # Interrupt only this test's own backend connection. Even if a
            # caller catches the error, it must never commit a partial command.
            with self.assertRaises(psycopg.OperationalError):
                self.db.get("SELECT pg_terminate_backend(pg_backend_pid())")
            self.assertTrue(original.broken)
            with self.assertRaises(psycopg.OperationalError):
                self.db.get("SELECT 1")
            with self.assertRaises(psycopg.OperationalError):
                self.app.assign(self.coord, self.pid, self.reviewer2)
            self.assertIs(original, self.db.db)
        self.assertIs(original, self.db.db)
        self.fails(403, self.app.assign, self.speaker, self.pid, self.reviewer2)
        self.assertIsNot(original, self.db.db)
        self.assertEqual(0, self.events("talk.reviewer_assigned"))
        self.assertEqual([], self.committee_view()["assignments"])
        self.app.assign(self.coord, self.pid, self.reviewer2)
        self.assertEqual(1, self.events("talk.reviewer_assigned"))
        self.fails(403, self.app.detail, self.pid, self.reviewer, "reviewer")
        self.assertEqual(
            "in_review", self.app.detail(self.pid, self.reviewer2, "reviewer")["status"]
        )

    def test_parallel_readers_replace_one_failed_session_and_respect_shutdown(
        self,
    ) -> None:
        namespace = self.db.one("SELECT current_schema()")[0]
        with self.assertRaises(psycopg.OperationalError):
            self.db.get("SELECT pg_terminate_backend(pg_backend_pid())")
        with patch(
            "cfp.db.connect", side_effect=psycopg.OperationalError
        ) as unavailable:
            with self.assertRaises(psycopg.OperationalError):
                self.db.all("SELECT 1")
            self.assertEqual(1, unavailable.call_count)
        start = Barrier(2, timeout=5)

        def read(_: int) -> tuple[int, str]:
            start.wait()
            row = self.db.all("SELECT pg_backend_pid(),current_schema()")[0]
            return row[0], row[1]

        with (
            patch("cfp.db.connect", wraps=connect) as opened,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first, second = pool.map(read, range(2))
            self.assertEqual(first, second)
            self.assertEqual(namespace, first[1])
            self.db.close()
            with self.assertRaises(psycopg.OperationalError):
                self.db.get("SELECT 1")
            self.assertEqual(1, opened.call_count)

    def test_delivery_recovers_independent_provider_schema_after_disconnect(
        self,
    ) -> None:
        with (
            patch.dict(
                os.environ,
                APP_ENV="development",
                DEMO_CRM_FAIL="0",
                DEMO_PROGRAM_FAIL="0",
                DEMO_EMAIL_FAIL="0",
                KAFKA_BOOTSTRAP_SERVERS="",
            ),
            closing(Delivery([self.app])) as worker,
        ):
            provider = worker.providers[self.db]
            assert isinstance(provider, DemoProviders)
            self.publish()
            self.app.confirm(self.speaker, self.pid)
            schema = self.db.one("SELECT current_schema()")[0]
            for connection in (self.db.db, provider.db):
                with self.assertRaises(psycopg.OperationalError):
                    connection.execute("SELECT pg_terminate_backend(pg_backend_pid())")
            worker.run_once()
            worker.run_once()
            self.assertEqual("completed", self.app.saga(self.pid)["state"])
            self.assertEqual(schema, self.db.one("SELECT current_schema()")[0])
            self.assertEqual(
                [schema + "_adapters"],
                [row[0] for row in provider.db.execute("SELECT current_schema()")],
            )
            for table in ("sent_messages", "program_talks", "crm_participations"):
                self.assertEqual(
                    [self.pid],
                    [
                        row[0]
                        for row in provider.db.execute(
                            f"SELECT proposal_id FROM {table}"
                        )
                    ],
                )

    def test_projection_revision_changes_only_after_commit_across_connections(
        self,
    ) -> None:
        observer = Store(self.db.path)
        with closing(observer.db):

            def revision() -> int:
                return int(observer.one("SELECT revision FROM projection_revision")[0])

            initial = revision()
            with self.assertRaises(RuntimeError), self.db.atomic():
                self.app.assign(self.coord, self.pid, self.reviewer)
                self.assertEqual(initial, revision())
                raise RuntimeError("Rollback")
            self.assertEqual(initial, revision())
            self.app.assign(self.coord, self.pid, self.reviewer)
            assigned = revision()
            self.assertGreater(assigned, initial)
            self.app.review(self.reviewer, self.pid, SCORES, "Reason")
            reviewed = revision()
            self.assertGreater(reviewed, assigned)
            self.app.edit(self.speaker, self.pid, self.content)
            self.assertEqual(reviewed, revision())
            self.app.conflict(self.reviewer, self.pid, "Conflict")
            self.assertGreater(revision(), reviewed)

    def test_missing_reservation_blocks_publication_and_confirmation(self) -> None:
        self.reviewed()
        self.app.close_round(self.coord, self.rid)
        did = self.app.decide(self.coord, self.pid, "accepted")["id"]
        with self.db.atomic():
            self.db.db.execute("DELETE FROM accepted_slots")
        self.fails(409, self.app.publish, self.coord, self.pid, did)
        self.assertEqual(0, self.events("talk.decision_published"))
        with self.db.atomic():
            self.db.db.execute(
                "INSERT INTO accepted_slots VALUES(%s,%s,%s)",
                (self.rid, self.speaker, self.pid),
            )
        self.app.publish(self.coord, self.pid, did)
        with self.db.atomic():
            self.db.db.execute("DELETE FROM accepted_slots")
        self.fails(409, self.app.confirm, self.speaker, self.pid)
        self.assertEqual(0, self.events("speaker.participation_confirmed"))
        self.assertEqual("accepted", self.speaker_view()["status"])

    def test_future_database_version_is_rejected_without_overwriting_data(self) -> None:
        with self.db.atomic():
            self.db.db.execute(
                "INSERT INTO selection_migrations(version) VALUES(999999)"
            )
        with self.assertRaisesRegex(RuntimeError, "newer application version"):
            Store(self.db.path)
        self.assertEqual("submitted", self.speaker_view()["status"])

    def test_concurrent_committee_members_can_only_reserve_one_talk(self) -> None:
        other = self.submitted()
        self.reviewed()
        self.reviewed(other)
        self.app.close_round(self.coord, self.rid)
        start = Barrier(2, timeout=5)

        def reserve(store: Store, pid: str) -> str:
            start.wait()
            try:
                return str(CFP(store).decide(self.coord, pid, "accepted")["outcome"])
            except DomainError as error:
                return str(error.status)

        path = self.db.path
        first, second = Store(path), Store(path)
        with (
            closing(first.db),
            closing(second.db),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            results = pool.map(reserve, (first, second), (self.pid, other))
            self.assertEqual(["409", "accepted"], sorted(results))
            self.assertEqual(1, first.one("SELECT COUNT(*) FROM decisions")[0])
            self.assertEqual(1, first.one("SELECT COUNT(*) FROM accepted_slots")[0])
            self.assertEqual(
                1,
                first.one(
                    "SELECT COUNT(*) FROM outbox WHERE kind='talk.decision_made'"
                )[0],
            )

    def test_invalid_stored_reviews_do_not_meet_the_decision_threshold(self) -> None:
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
                        """UPDATE reviews SET scores=%s,justification=%s
                        WHERE proposal_id=%s AND reviewer_id='reviewer2'""",
                        (raw, reason, self.pid),
                    )
                view = self.committee_view()
                self.assertEqual(1, view["completed_reviews"])
                self.assertEqual(2, len(view["reviews"]))
                self.assertFalse(
                    next(
                        r["counted"]
                        for r in view["reviews"]
                        if r["reviewer_id"] == "reviewer2"
                    )
                )
                self.fails(409, self.app.decide, self.coord, self.pid, "accepted")
                self.assertEqual(
                    raw,
                    self.db.one(
                        "SELECT scores FROM reviews WHERE reviewer_id='reviewer2'"
                    )[0],
                )
        with self.db.atomic():
            self.db.db.execute("""UPDATE reviews SET scores='{"relevance":4.0,"quality":5.0}',
                justification='Legacy HTTP values' WHERE reviewer_id='reviewer2'""")
        self.assertEqual(2, self.committee_view()["completed_reviews"])
        self.assertEqual(
            "accepted", self.app.decide(self.coord, self.pid, "accepted")["outcome"]
        )


if __name__ == "__main__":
    unittest.main()
