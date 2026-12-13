"""R12–R16 and R31 over HTTP with actual JWT checks, SQLite and an isolated identity transport."""

import hmac
import importlib
import json
import os
import secrets
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import jwt
from fastapi.testclient import TestClient

SPEAKER = (
    "proposal.submit",
    "proposal.edit",
    "proposal.withdraw",
    "discussion.speaker",
    "participation.confirm",
    "participation.decline",
)
REVIEWER = ("review.assignment.view", "review.submit")
COMMITTEE = (
    "round.manage",
    "proposal.manage",
    "review.assignment.manage",
    "decision.manage",
    "discussion.internal",
    "notification.retry",
    "participation.expire",
)
CONTENT = {
    "title": "События",
    "abstract": "Основные тезисы",
    "public_description": "Открытое описание",
    "committee_notes": "Материалы для ПК",
    "audience": "Инженеры",
    "benefit": "Проверка модели",
    "format": "Доклад",
    "duration_minutes": 40,
    "language": "ru",
}
REVIEW = {"scores": {"Новизна": 5}, "justification": "Отзыв рецензента"}
ACCEPT = {"outcome": "accepted", "speaker_feedback": "Приглашение"}


def grants(rights, *editions):
    return [{"name": right, "edition_id": edition} for right in rights for edition in editions]


class SelectionHTTPTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.secret = secrets.token_urlsafe(48)
        root = Path(tmp.name)
        env = patch.dict(
            os.environ,
            clear=True,
            APP_ENV="development",
            KAFKA_BOOTSTRAP_SERVERS="",
            JWT_SECRET=self.secret,
            DATABASE_PATH=str(root / "zero.db"),
            SHARD_1_PATH=str(root / "one.db"),
            REDIS_URL="",
            CATALOG_URL="",
            CATALOG_FILE=str(Path(__file__).resolve().parents[1] / "catalog.json"),
            IDENTITY_URL="http://identity.test",
        )
        env.start()
        self.addCleanup(env.stop)
        # Import with fresh stores and restore pre-existing modules after each case.
        for module in ("main", "gateways"):
            previous = sys.modules.pop(module, None)
            if previous is not None:
                self.addCleanup(sys.modules.__setitem__, module, previous)
            self.addCleanup(sys.modules.pop, module, None)
        self.main = importlib.import_module("main")
        for svc in self.main.shards.services:
            self.addCleanup(svc.s.db.close)
        self.users = {
            "chair": grants(COMMITTEE, "edition-1", "edition-2"),
            "owner": grants(SPEAKER, "edition-1", "edition-2"),
            "other": grants(SPEAKER, "edition-1"),
            "reviewer": grants(REVIEWER, "edition-1"),
            "replacement": grants(REVIEWER, "edition-1"),
            "dual": grants(COMMITTEE + REVIEWER + SPEAKER, "edition-1"),
            "blocked": [],
        }
        gateways = sys.modules["gateways"]
        gateways.identity.close()
        gateways.identity = httpx.Client(
            base_url="http://identity.test", transport=httpx.MockTransport(self.identity)
        )
        self.addCleanup(gateways.identity.close)
        # No context entry means no lifespan workers, retries or real networking.
        self.client = TestClient(self.main.app)
        self.addCleanup(self.client.close)
        self.deadline = datetime.now(UTC) + timedelta(days=1)
        self.round = self.open_round("edition-1")
        self.rid = self.round["id"]

    def identity(self, request: httpx.Request):
        if request.url.path == "/internal/names":
            service_key = hmac.new(self.secret.encode(), b"selection:names", "sha256").hexdigest()
            if not hmac.compare_digest(request.headers.get("X-Service-Key", ""), service_key):
                return httpx.Response(403)
            return httpx.Response(
                200, json={uid: f"Имя {uid}" for uid in json.loads(request.content)}
            )
        token = request.headers["Authorization"].removeprefix("Bearer ")
        user = jwt.decode(token, self.secret, algorithms=["HS256"], issuer="conference-identity")[
            "sub"
        ]
        if request.url.path == "/me":
            return httpx.Response(200, json={"id": user, "permissions": self.users[user]})
        if request.url.path == "/reviewers":
            edition = request.url.params["edition_id"]
            reviewers = [
                {"id": uid, "display_name": f"Имя {uid}"}
                for uid, rights in self.users.items()
                if all(p in rights for p in grants(REVIEWER, edition))
            ]
            return httpx.Response(200, json=reviewers)
        raise AssertionError(f"Unexpected identity route {request.url.path}")

    def call(self, user, method, path, body=None, code=200, key=None):
        headers = {}
        if user:
            issued = int(time.time())
            claims = {
                "iss": "conference-identity",
                "sub": user,
                "iat": issued,
                "exp": issued + 300,
                "permissions": grants(COMMITTEE, "*"),
            }
            token = jwt.encode(claims, self.secret, algorithm="HS256")
            headers["Authorization"] = "Bearer " + token
        if key:
            headers["Idempotency-Key"] = key
        response = self.client.request(method, path, headers=headers, json=body)
        self.assertEqual(code, response.status_code, f"{method} {path} → {response.text}")
        self.assertTrue(response.headers.get("X-Request-ID"))
        return response.json()

    def open_round(self, edition):
        return self.call(
            "chair",
            "POST",
            "/rounds",
            {
                "edition_id": edition,
                "deadline": self.deadline.isoformat(),
                "criteria": ["Новизна"],
                "min_reviews": 1,
                "confirmation_days": 2,
                "title": "Конференция",
            },
            201,
        )

    def submitted(self, actor="owner", rid=None, data=CONTENT):
        pid = self.call(actor, "POST", f"/rounds/{rid or self.rid}/proposals", data, 201)["id"]
        self.call(actor, "POST", f"/proposals/{pid}/submit")
        return f"/proposals/{pid}"

    def reviewed(self, path, reviewer="reviewer"):
        self.call("chair", "POST", path + "/assignments", {"reviewer_id": reviewer}, 201)
        self.call(reviewer, "POST", path + "/reviews", REVIEW)

    def close(self):
        self.call("chair", "POST", f"/rounds/{self.rid}/close")

    def decide(self, path, decision=ACCEPT):
        return self.call("chair", "POST", path + "/decisions", decision, 201)["id"]

    def publish(self, path, did):
        return self.call("chair", "POST", f"{path}/decisions/{did}/publish")

    def test_scoped_rights_live_revocation_and_shard_read_models(self):
        self.call(None, "GET", "/proposals", code=401)
        self.call("blocked", "POST", f"/rounds/{self.rid}/close", code=403)
        second = self.open_round("edition-2")
        self.call("other", "POST", f"/rounds/{second['id']}/proposals", {}, 403)
        self.submitted()
        self.submitted(rid=second["id"])
        self.assertEqual(2, len(self.call(None, "GET", "/public/rounds")))
        self.assertEqual(2, len(self.call("chair", "GET", "/proposals?role=coordinator")))
        self.assertEqual([], self.call("owner", "GET", "/proposals?role=coordinator"))
        for index, edition in enumerate(("edition-1", "edition-2")):
            prefix = f"/shards/{index}"
            for uid, resource in (
                (None, "/public/rounds"),
                ("chair", "/rounds"),
                ("chair", "/proposals"),
                ("owner", "/proposals?role=speaker"),
            ):
                rows = self.call(uid, "GET", prefix + resource)
                self.assertEqual([edition], [row["edition_id"] for row in rows])
        self.call(None, "GET", "/shards/2/public/rounds", code=404)
        self.users["owner"] = []
        self.assertEqual([], self.call("owner", "GET", "/proposals"))

    def test_draft_completeness_idempotency_and_stale_version(self):
        target = f"/rounds/{self.rid}/proposals"
        data = {"title": "Черновик", "duration_minutes": None}
        first = self.call("owner", "POST", target, data, 201, "draft-1")
        self.assertEqual(first, self.call("owner", "POST", target, data, 201, "draft-1"))
        self.call("owner", "POST", target, {}, 409, "draft-1")
        self.assertEqual(1, len(self.call("owner", "GET", "/proposals")))
        self.assertEqual([], self.call("chair", "GET", "/proposals"))
        path = "/proposals/" + first["id"]
        self.call("chair", "GET", path, code=403)
        self.call("other", "GET", path, code=403)
        self.call("owner", "POST", path + "/submit", code=400, key="submit")
        self.call("owner", "PUT", path + "/content", {**CONTENT, "base_version": 1})
        self.call(
            "owner", "PUT", path + "/content", {"base_version": 1, "title": "Старые данные"}, 409
        )
        for _ in range(2):
            self.call("owner", "POST", path + "/submit", key="submit")
        self.call("owner", "POST", path + "/submit", code=409)
        self.call("owner", "PUT", path + "/content", {"title": "Правка"})
        committee = self.call("chair", "GET", path)
        self.assertEqual("submitted", committee["status"])
        self.assertEqual(
            CONTENT["committee_notes"], committee["current_version"]["committee_notes"]
        )

    def test_withdrawing_an_unsubmitted_draft_does_not_expose_it_to_committee(self):
        draft = self.call(
            "owner", "POST", f"/rounds/{self.rid}/proposals", {"title": "Личное"}, 201
        )
        path = "/proposals/" + draft["id"]
        self.call("owner", "POST", path + "/withdraw")
        self.assertEqual([], self.call("chair", "GET", "/proposals"))
        self.call("chair", "GET", path, code=403)

    def test_withdrawal_visibility_uses_the_current_version_in_list_and_detail(self):
        private = self.submitted()
        pid = private.split("/")[-1]
        store = self.main.shards.by_edition("edition-1").s
        # A v1 edit could leave v2 private even after v1 had been submitted.
        with store.atomic():
            store.db.execute(
                """INSERT INTO versions
                (proposal_id,version,title,abstract,public_description,committee_notes,authors,created_at)
                SELECT proposal_id,2,'Private v2',abstract,public_description,'Private notes',authors,created_at
                FROM versions WHERE proposal_id=? AND version=1""",
                (pid,),
            )
            store.db.execute(
                """UPDATE proposals SET status='withdrawn',version=2,approved_version=2
                WHERE id=?""",
                (pid,),
            )
            store.db.execute(
                """UPDATE saga_steps SET step='legacy_submitted'
                WHERE proposal_id=? AND step='talk.submitted'""",
                (pid,),
            )
        self.assertEqual([], self.call("chair", "GET", "/proposals"))
        self.assertEqual([], self.call("chair", "GET", "/shards/0/proposals"))
        self.call("chair", "GET", private, code=403)
        self.call("chair", "GET", private + "/notifications", code=403)
        self.call("chair", "POST", private + "/messages", {"body": "Вопрос", "version": 2}, 403)
        self.call("chair", "POST", private + "/decisions", {**ACCEPT, "version": 1}, 403)
        owner = self.call("owner", "GET", private)
        self.assertEqual("Private v2", owner["current_version"]["title"])
        self.assertEqual("development", owner["delivery_mode"])
        public = self.submitted()
        self.call("owner", "PUT", public + "/content", {"title": "Поданная правка"})
        self.call("owner", "POST", public + "/withdraw")
        self.assertEqual(
            ["Поданная правка"], [x["title"] for x in self.call("chair", "GET", "/proposals")]
        )
        self.assertEqual(2, self.call("chair", "GET", public)["version"])

    def test_legacy_invalid_scores_are_auditable_and_cannot_unlock_a_decision(self):
        path = self.submitted()
        self.reviewed(path)
        self.close()
        store = self.main.shards.by_edition("edition-1").s
        with store.atomic():
            store.db.execute("UPDATE reviews SET scores=?", (json.dumps({"Новизна": 99}),))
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

    def test_reviewer_directory_recusal_visibility_and_replacement(self):
        path = self.submitted()
        self.call("reviewer", "GET", path, code=403)
        for invalid in ("nonexistent", "owner"):
            self.call("chair", "POST", path + "/assignments", {"reviewer_id": invalid}, 400)
        self.call("owner", "POST", path + "/assignments", {"reviewer_id": "reviewer"}, 403)
        self.call("chair", "POST", path + "/assignments", {"reviewer_id": "reviewer"}, 201)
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
            "owner", "POST", path + "/messages", {"body": "Нельзя", "visibility": "internal"}, 403
        )
        assigned = self.call("reviewer", "GET", path)
        self.assertEqual("reviewer", assigned["role"])
        self.assertEqual(CONTENT["committee_notes"], assigned["current_version"]["committee_notes"])
        self.assertEqual(3, len(assigned["messages"]))
        self.assertEqual(1, len(self.call("reviewer", "GET", "/proposals?role=reviewer")))
        self.call(
            "reviewer", "POST", path + "/reviews", {**REVIEW, "scores": {"Новизна": True}}, 422
        )
        self.call("reviewer", "POST", path + "/reviews", {**REVIEW, "scores": {"Новизна": 6}}, 400)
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

    def test_previous_authors_cannot_use_committee_rights_even_after_edit(self):
        path = self.submitted(data={**CONTENT, "authors": ["owner", "dual"]})
        self.call("owner", "PUT", path + "/content", {"authors": ["owner"]})
        self.call("dual", "GET", path, code=403)
        self.call("dual", "POST", path + "/decisions", ACCEPT, 403)
        self.call("chair", "POST", path + "/assignments", {"reviewer_id": "dual"}, 409)
        self.assertEqual([], self.call("dual", "GET", "/proposals"))
        own = self.submitted(actor="dual")
        self.assertEqual("speaker", self.call("dual", "GET", own + "?role=coordinator")["role"])
        self.call("dual", "POST", own + "/assignments", {"reviewer_id": "reviewer"}, 403)

    def test_submitted_history_excludes_drafts_notes_and_draft_coauthor_names(self):
        private = {
            "title": "Скрытый набросок",
            "committee_notes": "Личные цитаты",
            "authors": ["owner", "dual"],
        }
        pid = self.call("owner", "POST", f"/rounds/{self.rid}/proposals", private, 201)["id"]
        path = f"/proposals/{pid}"
        self.call("owner", "PUT", path + "/content", {**CONTENT, "authors": ["owner"]})
        self.call("owner", "POST", path + "/submit")
        self.call("dual", "GET", path, code=403)
        self.call("chair", "POST", path + "/assignments", {"reviewer_id": "dual"}, 409)
        self.reviewed(path)
        self.users["reviewer"] += grants(("discussion.internal",), "edition-1")
        for actor in ("chair", "reviewer"):
            view = self.call(actor, "GET", path)
            self.assertEqual([2], [v["version"] for v in view["versions"]])
            self.assertIsNone(view["current_version"]["base_version"])
            self.assertNotIn("dual", view["names"])
            self.assertNotIn(private["title"], json.dumps(view, ensure_ascii=False))
            self.assertNotIn(private["committee_notes"], json.dumps(view, ensure_ascii=False))
        for actor in ("owner", "chair", "reviewer"):
            self.call(actor, "POST", path + "/messages", {"version": 1, "body": "Черновик"}, 404)
        self.call("owner", "POST", path + "/messages", {"version": 2, "body": "Вопрос"}, 201)
        self.assertEqual([2], [m["version"] for m in self.call("chair", "GET", path)["messages"]])
        self.close()
        self.call("owner", "PUT", path + "/content", {"title": "Предложение"})
        revision = self.call("chair", "GET", path)
        self.assertEqual([2, 3], [v["version"] for v in revision["versions"]])
        self.assertEqual(2, revision["current_version"]["base_version"])

    def test_partial_revocation_blocks_review_and_conflict_without_erasing_recorded_review(self):
        path = self.submitted()
        self.reviewed(path)
        for permission in REVIEWER:
            self.users["reviewer"] = grants((permission, "discussion.internal"), "edition-1")
            self.call("reviewer", "POST", path + "/reviews", REVIEW, 403)
            self.call("reviewer", "POST", path + "/conflict", {"reason": "Самоотвод"}, 403)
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

    def test_revision_history_requires_fresh_reviews_and_approval(self):
        path = self.submitted()
        self.reviewed(path)
        self.close()
        did = self.decide(path, {"outcome": "revision_requested", "speaker_feedback": "Уточнить"})
        self.call("owner", "PUT", path + "/content", {"title": "Слишком рано"}, 409)
        self.publish(path, did)
        for version in (2, 3):
            revised = self.call(
                "owner", "PUT", path + "/content", {"abstract": f"Версия {version}"}
            )
            self.assertEqual("revision_pending", revised["status"])
            self.assertEqual(1, revised["approved_version"])
            self.assertEqual(1, revised["current_version"]["base_version"])
            self.call("other", "POST", path + "/revision-approval", {"approved": True}, 403)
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

    def test_decision_visibility_r31_and_single_acceptance_until_decline(self):
        path = self.submitted()
        second = self.submitted()
        self.reviewed(path)
        self.reviewed(second)
        self.call("chair", "POST", path + "/decisions", ACCEPT, 409)
        self.close()
        did = self.decide(path)
        self.call("chair", "POST", second + "/decisions", ACCEPT, 409)
        self.call("chair", "POST", second + f"/decisions/{did}/publish", code=404)
        self.call("reviewer", "POST", path + "/reviews", REVIEW, 409)
        self.call("owner", "POST", path + "/confirm", code=409)
        self.call("owner", "POST", path + f"/decisions/{did}/publish", code=403)
        self.assertEqual([], self.call("chair", "GET", path + "/notifications"))
        self.assertEqual("decision_pending", self.call("chair", "GET", path)["status"])
        owner = self.call("owner", "GET", path)
        self.assertEqual("in_review", owner["status"])
        self.assertEqual([], owner["decisions"])
        self.assertNotIn(ACCEPT["speaker_feedback"], json.dumps(owner, ensure_ascii=False))
        self.assertEqual(
            {"in_review"}, {x["status"] for x in self.call("owner", "GET", "/proposals")}
        )
        self.publish(path, did)
        self.publish(path, did)
        published = self.call("owner", "GET", path)
        self.assertEqual("accepted", published["status"])
        self.assertTrue(published["decisions"][0]["published_at"])
        self.assertEqual(ACCEPT["speaker_feedback"], published["decisions"][0]["speaker_feedback"])
        for denied in ("owner", "reviewer", "other"):
            self.call(denied, "GET", path + "/notifications", code=403)
            self.call(denied, "POST", f"/notifications/{did}/retry", code=403)
        notifications = self.call("chair", "GET", path + "/notifications")
        self.assertEqual(
            [(did, "pending", 0)],
            [(n["decision_id"], n["status"], n["attempts"]) for n in notifications],
        )
        self.call("chair", "POST", f"/notifications/{did}/retry")
        self.call("owner", "POST", path + "/decline")
        self.assertEqual("compensated", self.call("chair", "GET", path)["saga"]["state"])
        self.decide(second)

    def test_confirmation_idempotency_pivot_and_post_confirmation_decline(self):
        path = self.submitted()
        self.reviewed(path)
        self.close()
        self.publish(path, self.decide(path))
        self.call("other", "POST", path + "/confirm", code=403)
        for _ in range(2):
            self.assertEqual(
                "confirmed", self.call("owner", "POST", path + "/confirm", key="confirm")["status"]
            )
        self.call("owner", "POST", path + "/withdraw", code=409)
        self.call("owner", "POST", path + "/decline", code=409, key="confirm")
        self.call("owner", "POST", path + "/decline")
        after = self.call("chair", "GET", path)
        self.assertEqual("declined_after_confirmation", after["status"])
        self.assertTrue(after["saga"]["pivot_at"])
        self.assertEqual("releasing_slot", after["saga"]["state"])
        steps = [s["step"] for s in after["saga"]["steps"]]
        self.assertEqual(1, steps.count("speaker.participation_confirmed"))
        self.assertNotIn("program.slot_released", steps)

    def test_deadline_and_expiration_are_applied_on_access_without_workers(self):
        path = self.submitted()
        self.reviewed(path)
        with patch("cfp.now", return_value=self.deadline.isoformat()):
            self.assertEqual([], self.call(None, "GET", "/public/rounds"))
            self.assertEqual("closed", self.call("chair", "GET", "/rounds/" + self.rid)["status"])
            self.call("owner", "POST", f"/rounds/{self.rid}/proposals", {}, 409)
            self.publish(path, self.decide(path))
        with patch("cfp.now", return_value=(self.deadline + timedelta(days=2)).isoformat()):
            self.call("owner", "POST", path + "/confirm", code=409)
            self.assertEqual("not_confirmed", self.call("owner", "GET", path)["status"])
            self.call("owner", "POST", path + "/withdraw", code=409)
            self.assertEqual(
                {"expired": 0},
                self.call("chair", "POST", "/confirmations/expire", {"edition_id": "edition-1"}),
            )

    def test_rejected_proposal_cannot_be_withdrawn_or_confirmed(self):
        path = self.submitted()
        self.reviewed(path)
        self.close()
        self.publish(path, self.decide(path, {"outcome": "rejected"}))
        for action in ("withdraw", "confirm", "decline", "submit"):
            self.call("owner", "POST", path + "/" + action, code=409)

    def test_timeout_checking_reviewer_does_not_assign(self):
        path = self.submitted()
        directory = self.identity

        def outage(request):
            if request.url.path == "/reviewers":
                raise httpx.ReadTimeout("Temporary identity outage", request=request)
            return directory(request)

        with (
            httpx.Client(
                base_url="http://identity.test", transport=httpx.MockTransport(outage)
            ) as simulated,
            patch("gateways.identity", simulated),
        ):
            self.call("chair", "POST", path + "/assignments", {"reviewer_id": "reviewer"}, 503)
        self.assertEqual([], self.call("chair", "GET", path)["assignments"])


if __name__ == "__main__":
    unittest.main()
