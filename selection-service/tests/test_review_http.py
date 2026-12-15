"""ReviewTests through FastAPI and PostgreSQL."""

import json
from unittest.mock import patch

import httpx

from tests.http_case import (
    ACCEPT,
    CONTENT,
    REVIEW,
    REVIEWER,
    HTTPCase,
    grants,
)


class ReviewTests(HTTPCase):
    def test_legacy_invalid_scores_are_auditable_and_cannot_unlock_a_decision(
        self,
    ) -> None:
        path = self.submitted()
        self.reviewed(path)
        self.close()
        store = self.main.shards.by_edition("edition-1").s
        with store.atomic():
            store.db.execute(
                "UPDATE reviews SET scores=%s", (json.dumps({"Новизна": 99}),)
            )
        invalid = self.call("chair", "GET", path)
        self.assertEqual(0, invalid["completed_reviews"])
        self.assertFalse(invalid["reviews"][0]["counted"])
        self.assertEqual({"Новизна": 99}, invalid["reviews"][0]["scores"])
        summary = self.call("reviewer", "GET", "/proposals?role=reviewer")[0]
        self.assertEqual(0, summary["reviewed"])
        self.assertTrue(summary["invalid_review"])
        self.assertFalse({"scores", "justification", "criteria"}.intersection(summary))
        self.call("chair", "POST", path + "/decisions", ACCEPT, 409)
        self.call("reviewer", "POST", path + "/reviews", REVIEW)
        corrected = self.call("reviewer", "GET", "/proposals?role=reviewer")[0]
        self.assertEqual(1, corrected["reviewed"])
        self.assertFalse(corrected["invalid_review"])
        self.assertEqual(1, self.call("chair", "GET", path)["completed_reviews"])
        self.decide(path)

    def test_reviewer_directory_recusal_visibility_and_replacement(self) -> None:
        path = self.submitted()
        self.call("reviewer", "GET", path, code=403)
        for invalid in ("nonexistent", "owner"):
            self.call(
                "chair", "POST", path + "/assignments", {"reviewer_id": invalid}, 400
            )
        self.call(
            "owner", "POST", path + "/assignments", {"reviewer_id": "reviewer"}, 403
        )
        self.call(
            "chair", "POST", path + "/assignments", {"reviewer_id": "reviewer"}, 201
        )
        self.call(
            "chair",
            "POST",
            path + "/messages",
            {"body": "Внутреннее", "visibility": "internal"},
            201,
        )
        self.call("chair", "POST", path + "/messages", {"body": "Вопрос"}, 201)
        self.call("owner", "POST", path + "/messages", {"body": "Ответ"}, 201)
        self.call(
            "owner",
            "POST",
            path + "/messages",
            {"body": "Нельзя", "visibility": "internal"},
            403,
        )
        assigned = self.call("reviewer", "GET", path)
        self.assertEqual("reviewer", assigned["role"])
        self.assertEqual(
            CONTENT["committee_notes"], assigned["current_version"]["committee_notes"]
        )
        self.assertEqual(3, len(assigned["messages"]))
        self.assertEqual(
            1, len(self.call("reviewer", "GET", "/proposals?role=reviewer"))
        )
        self.call(
            "reviewer",
            "POST",
            path + "/reviews",
            {**REVIEW, "scores": {"Новизна": True}},
            422,
        )
        self.call(
            "reviewer",
            "POST",
            path + "/reviews",
            {**REVIEW, "scores": {"Новизна": 6}},
            400,
        )
        self.call("reviewer", "POST", path + "/reviews", {**REVIEW, "version": 7}, 409)
        self.call("reviewer", "POST", path + "/reviews", REVIEW)
        public = json.dumps(self.call("owner", "GET", path), ensure_ascii=False)
        for value in (
            "committee_notes",
            "Внутреннее",
            REVIEW["justification"],
            CONTENT["committee_notes"],
        ):
            self.assertNotIn(value, public)
        self.call("reviewer", "POST", path + "/conflict", {"reason": "Соавтор статьи"})
        self.call("reviewer", "GET", path, code=403)
        self.assertEqual([], self.call("reviewer", "GET", "/proposals"))
        self.assertEqual(0, self.call("chair", "GET", path)["completed_reviews"])
        self.close()
        self.call("chair", "POST", path + "/decisions", ACCEPT, 409)
        self.reviewed(path, "replacement")
        self.decide(path)

    def test_partial_revocation_blocks_review_and_conflict_without_erasing_recorded_review(
        self,
    ) -> None:
        path = self.submitted()
        self.reviewed(path)
        for permission in REVIEWER:
            self.users["reviewer"] = grants(
                (permission, "discussion.internal"), "edition-1"
            )
            self.call("reviewer", "POST", path + "/reviews", REVIEW, 403)
            self.call(
                "reviewer", "POST", path + "/conflict", {"reason": "Самоотвод"}, 403
            )
        self.call(
            "reviewer",
            "POST",
            path + "/messages",
            {"body": "Комментарий", "visibility": "internal"},
            403,
        )
        self.assertEqual(1, self.call("chair", "GET", path)["completed_reviews"])
        self.call("chair", "DELETE", path + "/assignments/reviewer")
        self.assertEqual(0, self.call("chair", "GET", path)["completed_reviews"])

    def test_revision_history_requires_fresh_reviews_and_approval(self) -> None:
        path = self.submitted()
        self.reviewed(path)
        self.close()
        did = self.decide(
            path, {"outcome": "revision_requested", "speaker_feedback": "Уточнить"}
        )
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {
                "base_version": 1,
                "expected_status": "in_review",
                "title": "Слишком рано",
            },
            409,
        )
        self.publish(path, did)
        for version in (2, 3):
            revised = self.call(
                "owner",
                "PUT",
                path + "/content",
                {
                    "base_version": 1,
                    "expected_status": "revision_requested",
                    "abstract": f"Версия {version}",
                },
            )
            self.assertEqual("revision_pending", revised["status"])
            revised = self.call("owner", "GET", path)
            self.assertEqual(1, revised["approved_version"])
            self.assertEqual(1, revised["current_version"]["base_version"])
            self.call(
                "other", "POST", path + "/revision-approval", {"approved": True}, 403
            )
            self.call(
                "chair",
                "POST",
                path + "/revision-approval",
                {"approved": True, "version": version - 1},
                409,
            )
            self.call(
                "chair",
                "POST",
                path + "/revision-approval",
                {"approved": version == 3, "version": version},
            )
        accepted_change = self.call("chair", "GET", path)
        self.assertEqual(
            ["approved", "rejected", "approved"],
            [v["approval"] for v in accepted_change["versions"]],
        )
        self.assertEqual(3, accepted_change["approved_version"])
        self.assertEqual(0, accepted_change["completed_reviews"])
        self.call("chair", "POST", path + "/decisions", ACCEPT, 409)
        self.reviewed(path)
        self.decide(path)

    def test_timeout_checking_reviewer_does_not_assign(self) -> None:
        path = self.submitted()
        directory = self.identity

        def outage(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/reviewers":
                raise httpx.ReadTimeout("Temporary identity outage", request=request)
            return directory(request)

        with (
            httpx.Client(
                base_url="http://identity.test", transport=httpx.MockTransport(outage)
            ) as simulated,
            patch.object(self.main.access, "client", simulated),
        ):
            self.call(
                "chair", "POST", path + "/assignments", {"reviewer_id": "reviewer"}, 503
            )
        self.assertEqual([], self.call("chair", "GET", path)["assignments"])
