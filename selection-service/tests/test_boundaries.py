"""Access checks precede private preconditions; catalog edges fail closed."""

import json
import os
from typing import cast
from unittest import TestCase, skipUnless
from unittest.mock import patch

from application.catalog import Catalog
from cfp import DomainError
from tests import http_case

TEST_REDIS = os.getenv("CFP_TEST_REDIS_URL")


class BoundaryTests(TestCase):
    def setUp(self) -> None:
        suite = http_case.HTTPCase()
        self.addCleanup(suite.doCleanups)
        suite.setUp()
        self.http = suite

    def test_foreign_stale_version_never_returns_version_conflict(self) -> None:
        call = self.http.call
        pid = call("owner", "POST", f"/rounds/{self.http.rid}/proposals", {}, 201)["id"]
        for version in (1, 12):
            call(
                "other",
                "PUT",
                f"/proposals/{pid}/content",
                {"base_version": version, "expected_status": "draft", "title": "edit"},
                403,
            )
            call(
                "reviewer",
                "POST",
                f"/proposals/{pid}/reviews",
                {**http_case.REVIEW, "version": version},
                403,
            )
            call(
                "chair",
                "POST",
                f"/proposals/{pid}/decisions",
                {"outcome": "accepted", "version": version},
                403,
            )

    def test_legacy_withdrawn_draft_is_private_in_projections(self) -> None:
        call = self.http.call
        pid = call("owner", "POST", f"/rounds/{self.http.rid}/proposals", {}, 201)["id"]
        call("owner", "POST", f"/proposals/{pid}/withdraw")
        store = self.http.main.shards.find("proposals", pid).s
        with store.atomic():
            store.db.execute(
                "UPDATE saga_steps SET step='migration' WHERE proposal_id=%s", (pid,)
            )
        self.assertEqual(call("chair", "GET", "/proposals"), [])
        call("chair", "GET", f"/proposals/{pid}", code=403)

    def test_withdrawn_visibility_follows_current_version(self) -> None:
        call = self.http.call
        path = self.http.submitted()
        pid = path.split("/")[-1]
        call(
            "owner",
            "PUT",
            path + "/content",
            {"base_version": 1, "expected_status": "submitted", "title": "v2"},
        )
        call("owner", "POST", path + "/withdraw")
        self.assertEqual(call("chair", "GET", "/proposals")[0]["title"], "v2")
        # A v1 system returned the edit to a draft without sending v2 to the committee.
        store = self.http.main.shards.find("proposals", pid).s
        with store.atomic():
            store.db.execute(
                "UPDATE saga_steps SET step='migration' WHERE proposal_id=%s AND version=2",
                (pid,),
            )
        self.assertEqual(call("chair", "GET", "/proposals"), [])
        call("chair", "GET", path, code=403)
        self.assertEqual(call("owner", "GET", path)["current_version"]["title"], "v2")

    def test_invalid_catalog_disabled_in_production(self) -> None:
        catalog = Catalog
        with patch.dict(
            os.environ, APP_ENV="production", CATALOG_URL="http://catalog.invalid"
        ):
            with self.assertRaises(RuntimeError):
                catalog()
        with patch.dict(
            os.environ,
            APP_ENV="production",
            CATALOG_URL="https://catalog.invalid",
            KAFKA_BOOTSTRAP_SERVERS="   ",
        ):
            with self.assertRaisesRegex(RuntimeError, "Kafka"):
                catalog()
        instance = catalog()
        with patch.object(
            type(instance.path),
            "read_text",
            return_value=json.dumps([{"edition_id": "*", "title": "A"}]),
        ):
            with self.assertRaises(DomainError) as error:
                instance.entries()
        self.assertEqual(503, error.exception.status)

    def test_explicit_coauthors_must_exist_and_only_owner_can_validate(self) -> None:
        call = self.http.call
        path = self.http.submitted()
        authors = {"authors": ["owner", "unknown"]}
        with patch.object(self.http.main.access, "names", return_value={}) as lookup:
            call(
                "other",
                "PUT",
                path + "/content",
                {**authors, "expected_status": "submitted", "base_version": 1},
                403,
            )
            lookup.assert_not_called()
            call("owner", "POST", f"/rounds/{self.http.rid}/proposals", authors, 400)
            call(
                "owner",
                "PUT",
                path + "/content",
                {**authors, "expected_status": "submitted", "base_version": 1},
                400,
            )
        self.assertEqual(1, call("owner", "GET", path)["version"])

    def test_redis_failure_serves_from_database(self) -> None:
        from unittest.mock import Mock

        from redis.exceptions import TimeoutError as RedisTimeout

        shards = self.http.main.shards
        redis = Mock()
        redis.get.side_effect = RedisTimeout()
        with patch.object(shards, "redis", redis):
            rounds = self.http.call(None, "GET", "/public/rounds")
        self.assertEqual(self.http.rid, rounds[0]["id"])
        self.assertTrue(redis.get.called)

    @skipUnless(TEST_REDIS, "set CFP_TEST_REDIS_URL to a test Redis")
    def test_real_cache_is_scoped_and_invalidated_by_writes(self) -> None:
        import redis

        assert TEST_REDIS
        cache = redis.Redis.from_url(
            TEST_REDIS, socket_timeout=1, decode_responses=True
        )
        self.addCleanup(cache.close)
        shards = self.http.main.shards
        shards.redis = cache
        call = self.http.call
        self.assertEqual(call("owner", "GET", "/proposals"), [])
        path = self.http.submitted()
        speaker = call("owner", "GET", "/proposals")
        self.assertEqual(speaker[0]["status"], "submitted")
        self.assertEqual(call("other", "GET", "/proposals"), [])
        self.assertEqual(call("reviewer", "GET", "/proposals"), [])
        call("chair", "POST", path + "/assignments", {"reviewer_id": "reviewer"}, 201)
        rows = call("reviewer", "GET", "/proposals")
        self.assertEqual(rows[0]["status"], "in_review")
        keys = list(cache.scan_iter(match=f"cfp:{shards.generation}:*"))
        self.assertTrue(any(cache.ttl(k) in range(1, 31) for k in keys))
        self.assertTrue(
            any(rows[0]["id"] in (cast(str, cache.get(k)) or "") for k in keys)
        )
        call("chair", "DELETE", path + "/assignments/reviewer")
        self.assertEqual(call("reviewer", "GET", "/proposals"), [])
