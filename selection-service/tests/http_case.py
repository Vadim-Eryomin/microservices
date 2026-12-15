"""R12–R16 and R31 over HTTP with actual JWT checks, PostgreSQL and an isolated identity transport."""

import hmac
import json
import os
import secrets
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import jwt
from fastapi.testclient import TestClient

from application.runtime import Runtime
from main import create_app
from tests.pg import test_dsn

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


def grants(rights: tuple[str, ...], *editions: str) -> list[dict[str, Any]]:
    return [
        {"name": right, "edition_id": edition}
        for right in rights
        for edition in editions
    ]


class HTTPCase(unittest.TestCase):
    def setUp(self) -> None:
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
            DATABASE_URL=test_dsn(),
            SHARD_1_URL=test_dsn(),
            AUTH_EPOCH_PATH=str(root / "epoch"),
            REDIS_URL="",
            CATALOG_URL="",
            CATALOG_FILE=str(Path(__file__).resolve().parents[1] / "catalog.json"),
            IDENTITY_URL="http://identity.test",
        )
        env.start()
        self.addCleanup(env.stop)
        self.main = Runtime()
        self.addCleanup(self.main.close)
        self.users = {
            "chair": grants(COMMITTEE, "edition-1", "edition-2"),
            "owner": grants(SPEAKER, "edition-1", "edition-2"),
            "other": grants(SPEAKER, "edition-1"),
            "reviewer": grants(REVIEWER, "edition-1"),
            "replacement": grants(REVIEWER, "edition-1"),
            "dual": grants(COMMITTEE + REVIEWER + SPEAKER, "edition-1"),
            "blocked": [],
        }
        self.main.access.client.close()
        self.main.access.client = httpx.Client(
            base_url="http://identity.test",
            transport=httpx.MockTransport(self.identity),
        )
        self.addCleanup(self.main.access.client.close)
        # No context entry means no lifespan workers, retries or real networking.
        self.client = TestClient(create_app(self.main))
        self.addCleanup(self.client.close)
        self.deadline = datetime.now(UTC) + timedelta(days=1)
        self.round = self.open_round("edition-1")
        self.rid = self.round["id"]

    def identity(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/names":
            service_key = hmac.new(
                self.secret.encode(), b"selection:names", "sha256"
            ).hexdigest()
            if not hmac.compare_digest(
                request.headers.get("X-Service-Key", ""), service_key
            ):
                return httpx.Response(403)
            return httpx.Response(
                200, json={uid: f"Имя {uid}" for uid in json.loads(request.content)}
            )
        token = request.headers["Authorization"].removeprefix("Bearer ")
        user = jwt.decode(
            token, self.secret, algorithms=["HS256"], issuer="conference-identity"
        )["sub"]
        if request.url.path == "/me":
            return httpx.Response(
                200, json={"id": user, "permissions": self.users[user]}
            )
        if request.url.path == "/reviewers":
            edition = request.url.params["edition_id"]
            reviewers = [
                {"id": uid, "display_name": f"Имя {uid}"}
                for uid, rights in self.users.items()
                if all(p in rights for p in grants(REVIEWER, edition))
            ]
            return httpx.Response(200, json=reviewers)
        raise AssertionError(f"Unexpected identity route {request.url.path}")

    def call(
        self,
        user: str | None,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        code: int = 200,
        key: str | None = None,
    ) -> Any:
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
        self.assertEqual(
            code, response.status_code, f"{method} {path} → {response.text}"
        )
        self.assertTrue(response.headers.get("X-Request-ID"))
        return response.json()

    def open_round(self, edition: str) -> dict[str, Any]:
        result: dict[str, Any] = self.call(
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

        return result

    def submitted(
        self,
        actor: str = "owner",
        rid: str | None = None,
        data: dict[str, Any] = CONTENT,
    ) -> str:
        pid = self.call(
            actor, "POST", f"/rounds/{rid or self.rid}/proposals", data, 201
        )["id"]
        self.call(actor, "POST", f"/proposals/{pid}/submit", {"version": 1})
        return f"/proposals/{pid}"

    def reviewed(self, path: str, reviewer: str = "reviewer") -> None:
        self.call(
            "chair", "POST", path + "/assignments", {"reviewer_id": reviewer}, 201
        )
        self.call(reviewer, "POST", path + "/reviews", REVIEW)

    def close(self) -> None:
        self.call("chair", "POST", f"/rounds/{self.rid}/close")

    def decide(self, path: str, decision: dict[str, Any] = ACCEPT) -> str:
        return str(self.call("chair", "POST", path + "/decisions", decision, 201)["id"])

    def publish(self, path: str, did: str) -> dict[str, Any]:
        return dict(self.call("chair", "POST", f"{path}/decisions/{did}/publish"))
