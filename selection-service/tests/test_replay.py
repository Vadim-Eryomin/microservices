"""Committed commands remain replayable when external directories are offline."""

from typing import Any
from unittest.mock import patch

from fastapi import HTTPException

from tests.http_case import CONTENT, HTTPCase


class ReplayTests(HTTPCase):
    def test_create_edit_and_assign_replay_without_directory(self) -> None:
        create = f"/rounds/{self.rid}/proposals"
        data = {**CONTENT, "authors": ["owner", "other"]}
        first = self.call("owner", "POST", create, data, 201, "draft")
        path = f"/proposals/{first['id']}"
        changes = {
            **data,
            "title": "Новое название",
            "expected_status": "draft",
            "base_version": 1,
        }
        edit = self.call("owner", "PUT", path + "/content", changes, key="edit")
        self.call("owner", "POST", path + "/submit", {"version": 2})
        reviewer = {"reviewer_id": "reviewer"}
        assigned = self.call(
            "chair", "POST", path + "/assignments", reviewer, 201, "assign"
        )
        original = self.main.access.directory

        def limited(endpoint: str, *args: Any, **kwargs: Any) -> object:
            if endpoint != "/me":
                raise HTTPException(503)
            return original(endpoint, *args, **kwargs)

        with patch.object(self.main.access, "directory", side_effect=limited):
            self.assertEqual(
                first, self.call("owner", "POST", create, data, 201, "draft")
            )
            self.assertEqual(
                edit, self.call("owner", "PUT", path + "/content", changes, key="edit")
            )
            self.assertEqual(
                assigned,
                self.call(
                    "chair", "POST", path + "/assignments", reviewer, 201, "assign"
                ),
            )
            self.call("owner", "POST", create, data, 503, "new")
            self.call("chair", "POST", path + "/assignments", reviewer, 503, "new")
            self.call(
                "owner", "POST", create, {**data, "title": "другой"}, 409, "draft"
            )

    def test_replay_round_before_catalog_lookup(self) -> None:
        data = {
            "title": "",
            "edition_id": "edition-2",
            "deadline": self.deadline.isoformat(),
            "criteria": ["Польза"],
            "min_reviews": 1,
            "confirmation_days": 1,
        }
        first = self.call("chair", "POST", "/rounds", data, 201, "create")
        with patch.object(
            self.main.catalog,
            "title",
            side_effect=AssertionError("unexpected network call"),
        ):
            self.assertEqual(
                first, self.call("chair", "POST", "/rounds", data, 201, "create")
            )
            self.call(
                "chair", "POST", "/rounds", {**data, "title": "другой"}, 409, "create"
            )
