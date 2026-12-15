"""Review findings reproduced over real HTTP handlers and isolated PostgreSQL schemas."""

import json
import os
import secrets
import time
from unittest.mock import patch

import httpx
import psycopg

from delivery import Delivery
from tests.http_case import ACCEPT, CONTENT, REVIEW, HTTPCase, grants


class PrivacyTests(HTTPCase):
    def draft(self) -> str:
        data = self.call("owner", "POST", f"/rounds/{self.rid}/proposals", CONTENT, 201)
        return f"/proposals/{data['id']}"

    def test_both_interleavings_of_edit_and_submit(self) -> None:
        first = self.draft()
        edit = {
            "base_version": 1,
            "expected_status": "draft",
            "title": "Только для меня",
        }
        self.call("owner", "POST", first + "/submit", {"version": 1})
        self.call("owner", "PUT", first + "/content", edit, 409)
        self.call("owner", "PUT", first + "/content", {"title": "без предусловий"}, 422)
        self.assertNotIn(
            edit["title"],
            json.dumps(self.call("chair", "GET", first), ensure_ascii=False),
        )
        second = self.draft()
        self.call("owner", "PUT", second + "/content", edit)
        self.call("owner", "POST", second + "/submit", {"version": 1}, 409)
        self.call("owner", "POST", second + "/submit", code=422)
        self.call("chair", "GET", second, code=403)
        self.assertEqual(1, len(self.call("chair", "GET", "/proposals")))

    def test_forty_edits_have_bounded_receipts(self) -> None:
        path = self.draft()
        for v in range(1, 41):
            edit = {
                "base_version": v,
                "expected_status": "draft",
                "abstract": "я" * 6400 + str(v),
            }
            receipt = self.call("owner", "PUT", path + "/content", edit, key=str(v))
            self.assertEqual(v + 1, receipt["version"])
            self.assertEqual(set(receipt), {"id", "status", "version"})
        s = self.main.shards.by_edition("edition-1").s
        totals = s.one(
            "SELECT count(*) n,sum(octet_length(response)) size FROM commands WHERE actor='owner'"
        )
        self.assertEqual(totals["n"], 40)
        self.assertLess(totals["size"], 40 * 128)
        self.assertEqual(41, len(self.call("owner", "GET", path)["versions"]))
        self.assertEqual(
            41, s.one("SELECT count(*) FROM outbox WHERE kind='talk.draft_saved'")[0]
        )
        self.assertEqual(
            0, s.one("SELECT count(*) FROM outbox WHERE strpos(payload,'яяя')>0")[0]
        )

    def test_noop_preserves_scores_and_rejection_freezes_them(self) -> None:
        path = self.submitted()
        self.reviewed(path)
        res = self.call(
            "owner",
            "PUT",
            path + "/content",
            {**CONTENT, "base_version": 1, "expected_status": "in_review"},
        )
        self.assertTrue(res["unchanged"])
        self.assertEqual(1, res["version"])
        self.assertEqual(1, self.call("chair", "GET", path)["completed_reviews"])
        self.close()
        self.publish(path, self.decide(path, {"outcome": "rejected"}))
        snapshot = self.call("chair", "GET", path)["decisions"][0]["counted_reviews"]
        self.assertEqual([REVIEW["scores"]], [r["scores"] for r in snapshot])
        self.assertNotIn(
            "counted_reviews", self.call("owner", "GET", path)["decisions"][0]
        )

    def test_recusal_during_pending_revision_revokes_read_and_score(self) -> None:
        path = self.submitted()
        self.reviewed(path)
        self.close()
        self.call(
            "owner",
            "PUT",
            path + "/content",
            {"title": "Изменённый", "base_version": 1, "expected_status": "in_review"},
        )
        self.call("reviewer", "POST", path + "/reviews", REVIEW, 409)
        self.call(
            "reviewer", "POST", path + "/conflict", {"reason": "Пересечение интересов"}
        )
        self.call("reviewer", "GET", path, code=403)
        self.call(
            "chair",
            "POST",
            path + "/revision-approval",
            {"approved": False, "version": 2},
        )
        self.assertEqual(0, self.call("chair", "GET", path)["completed_reviews"])
        self.call("chair", "POST", path + "/decisions", ACCEPT, 409)

    def test_external_message_hides_reviewer_identity(self) -> None:
        path = self.submitted()
        self.reviewed(path)
        self.users["reviewer"] += grants(("discussion.internal",), "edition-1")
        self.call(
            "reviewer",
            "POST",
            path + "/messages",
            {"body": "Уточните версию", "version": 1},
            201,
        )
        owner = self.call("owner", "GET", path)
        self.assertIsNone(owner["messages"][0]["author_id"])
        self.assertNotIn("reviewer", owner["names"])
        self.assertEqual(
            "reviewer", self.call("chair", "GET", path)["messages"][0]["author_id"]
        )


class IntegrationTests(HTTPCase):
    def worker(self) -> Delivery:
        worker = Delivery(self.main.shards.services)
        self.addCleanup(worker.close)
        return worker

    def test_business_contract_and_redaction(self) -> None:
        paths = self.client.get("/openapi.json").json()["paths"]
        self.assertFalse(
            any(
                x in path
                for path in paths
                for x in ("shard", "internal", "health", "metrics", "outbox")
            )
        )
        for path in ("/catalog", "/public/rounds", "/rounds", "/rounds/" + self.rid):
            self.assertNotIn("shard", json.dumps(self.call("chair", "GET", path)))
        with (
            self.assertLogs("uvicorn.error", level="ERROR") as messages,
            patch.object(
                self.main.shards.services[0].s,
                "get",
                side_effect=psycopg.OperationalError("SELECT secret_sql"),
            ),
        ):
            data = self.call(None, "GET", "/public/rounds", code=503)
            self.assertEqual(
                {"detail": "Сервис временно недоступен. Повторите позже."}, data
            )
        self.assertNotIn("secret_sql", "".join(messages.output))

    def test_cached_token_survives_outage_but_not_revocation(self) -> None:
        path = self.submitted()
        access = self.main.access
        assert access.marker
        access.marker.write_text(secrets.token_hex(32))
        with patch("tests.http_case.time.time", return_value=time.time()):
            self.call("owner", "GET", "/session")
            with patch.object(
                access.client, "send", side_effect=httpx.ConnectError("offline")
            ):
                self.assertEqual("speaker", self.call("owner", "GET", path)["role"])
                self.call("other", "GET", "/session", code=503)
                access.marker.write_text(secrets.token_hex(32))
                self.call("owner", "GET", path, code=503)
                access.marker.unlink()
                self.call("owner", "GET", path, code=503)
            self.users["owner"] = []
            self.call("owner", "GET", path, code=403)

    def test_inbox_is_scoped_idempotent_and_assignment_bound(self) -> None:
        path = self.submitted()
        self.reviewed(path)
        worker = self.worker()
        worker.run_once()
        inbox = "/reviewer-notifications"
        self.assertEqual([], self.call("replacement", "GET", inbox))
        (notice,) = self.call("reviewer", "GET", inbox)
        self.assertEqual(CONTENT["title"], notice["title"])
        action = inbox + "/" + notice["event_id"] + "/read"
        self.call("replacement", "POST", action, code=404)
        self.assertEqual(
            self.call("reviewer", "POST", action), self.call("reviewer", "POST", action)
        )
        self.call("chair", "DELETE", path + "/assignments/reviewer")
        self.assertEqual([], self.call("reviewer", "GET", inbox))
        self.call("reviewer", "POST", action, code=404)

    def test_metrics_distinguish_incoming_outgoing_and_mail(self) -> None:
        self.users["operator"] = grants(("outbox.manage",), "*")
        self.call("chair", "GET", "/internal/metrics", code=403)
        path = self.submitted()
        self.reviewed(path)
        self.close()
        self.publish(path, self.decide(path))
        worker = self.worker()
        with patch.dict(os.environ, DEMO_EMAIL_FAIL="1"):
            worker.run_once()
        worker.receive("program", None, b"invalid", 1, 77)
        s = self.main.shards.services[0].s
        broken = s.emit("invalid.event", {})
        worker.run_once()
        self.call("chair", "GET", "/internal/outbox/quarantine", code=403)
        self.assertEqual(
            broken,
            self.call("operator", "GET", "/internal/outbox/quarantine")[0]["event_id"],
        )
        self.call("chair", "POST", f"/internal/outbox/{broken}/replay", code=403)
        self.call("operator", "POST", f"/internal/outbox/{broken}/replay", code=409)
        worker.receive("program", None, b"invalid", 1, 78)
        from application.telemetry import metrics

        text = metrics(self.main)
        for label in (
            "mail_failed",
            "consumer_rejections",
            "outbox_quarantined",
            "dlq_unpublished",
        ):
            self.assertRegex(text, rf"cfp_{label}.* [1-9]")
