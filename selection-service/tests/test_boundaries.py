"""Access checks precede private preconditions; catalog edges fail closed."""

import json
import os
from unittest import TestCase
from unittest.mock import patch

from cfp import DomainError
import test_http


class BoundaryTests(TestCase):
    def setUp(self):
        suite = test_http.SelectionHTTPTests()
        self.addCleanup(suite.doCleanups)
        suite.setUp()
        self.http = suite

    def test_foreign_stale_version_never_returns_version_conflict(self):
        call = self.http.call
        pid = call("owner", "POST", f"/rounds/{self.http.rid}/proposals", {}, 201)["id"]
        for version in (1, 12):
            call(
                "other",
                "PUT",
                f"/proposals/{pid}/content",
                {"base_version": version, "title": "edit"},
                403,
            )
            call(
                "reviewer",
                "POST",
                f"/proposals/{pid}/reviews",
                {**test_http.REVIEW, "version": version},
                403,
            )
            call(
                "chair",
                "POST",
                f"/proposals/{pid}/decisions",
                {"outcome": "accepted", "version": version},
                403,
            )

    def test_legacy_withdrawn_draft_is_private_in_projections(self):
        call = self.http.call
        pid = call("owner", "POST", f"/rounds/{self.http.rid}/proposals", {}, 201)["id"]
        call("owner", "POST", f"/proposals/{pid}/withdraw")
        store = self.http.main.shards.find("proposals", pid).s
        with store.atomic():
            store.db.execute(
                "UPDATE saga_steps SET step='migration' WHERE proposal_id=?", (pid,)
            )
        self.assertEqual(call("chair", "GET", "/proposals"), [])
        call("chair", "GET", f"/proposals/{pid}", code=403)

    def test_invalid_catalog_disabled_in_production(self):
        catalog = self.http.main.Catalog
        with patch.dict(
            os.environ, APP_ENV="production", CATALOG_URL="http://catalog.invalid"
        ):
            with self.assertRaises(RuntimeError):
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

    def test_redis_failure_serves_from_database(self):
        from redis.exceptions import TimeoutError as RedisTimeout
        from unittest.mock import Mock

        shards = self.http.main.shards
        redis = Mock()
        redis.get.side_effect = RedisTimeout()
        with patch.object(shards, "redis", redis):
            rounds = self.http.call(None, "GET", "/public/rounds")
        self.assertEqual(self.http.rid, rounds[0]["id"])
        self.assertTrue(redis.get.called)
