"""Access requests, group changes and cache invalidation form one transaction."""

from unittest.mock import patch

from identity_case import IdentityCase


class AccessUpdates(IdentityCase):
    def epoch(self) -> str:
        path = self.settings.epoch_path
        assert path is not None
        value = path.read_text()
        self.assertRegex(value, "^[0-9a-f]{64}$")
        return value

    def setUp(self) -> None:
        super().setUp()
        self.admin = self.account(first=True)
        self.speaker = self.account("speaker")
        self.base = {"group_name": "team", "edition_id": "conf-a"}
        self.grant = {**self.base, "permissions": ["proposal.submit"]}
        previous = self.epoch()
        response = self.client.post(
            "/admin/groups",
            headers=self.admin,
            json={**self.base, "permissions": ["discussion.speaker"]},
        )
        self.assertEqual(201, response.status_code)
        self.group = "/admin/groups/" + response.json()["id"]
        current = self.epoch()
        self.assertNotEqual(current, previous)
        response = self.client.post(
            self.group + "/members",
            headers=self.admin,
            json={"email": "speaker@example.org"},
        )
        self.assertEqual(201, response.status_code)
        self.member = response.json()["user_id"]
        self.assertNotEqual(current, self.epoch())

    def request_access(self, headers: dict[str, str], edition: str) -> None:
        response = self.client.post(
            "/access-requests", headers=headers, json={"edition_id": edition}
        )
        self.assertEqual(200, response.status_code, response.text)

    def test_grant_and_change_scope_close_only_the_covered_requests(self) -> None:
        other = self.account("other")
        self.request_access(other, "conf-a")
        for edition in ("conf-a", "conf-b", "conf-c"):
            self.request_access(self.speaker, edition)

        for scope, remaining in (
            ("conf-a", ["conf-b", "conf-c"]),
            ("conf-b", ["conf-c"]),
            ("*", []),
        ):
            previous = self.epoch()
            response = self.client.put(
                self.group, headers=self.admin, json={**self.grant, "edition_id": scope}
            )
            self.assertEqual(200, response.status_code, response.text)
            current = self.epoch()
            self.assertNotEqual(previous, current)
            permissions = self.client.get("/me", headers=self.speaker).json()[
                "permissions"
            ]
            self.assertEqual(
                [("proposal.submit", scope)],
                [(p["name"], p["edition_id"]) for p in permissions],
            )
            self.assertEqual(
                remaining,
                self.client.get("/access-requests", headers=self.speaker).json(),
            )
            queue = self.client.get("/admin/access-requests", headers=self.admin).json()
            self.assertCountEqual(
                [("other", "conf-a")] + [("speaker", item) for item in remaining],
                [(item["display_name"], item["edition_id"]) for item in queue],
            )
            self.assertEqual(current, self.epoch())
        denied = self.client.post(
            "/access-requests", headers=self.speaker, json={"edition_id": "conf-c"}
        )
        self.assertEqual(409, denied.status_code)

    def test_failed_epoch_publication_rolls_back_grant_requests_and_logout(
        self,
    ) -> None:
        self.request_access(self.speaker, "conf-a")
        previous = self.epoch()
        path = self.settings.epoch_path
        assert path is not None
        with (
            self.assertLogs("uvicorn.error", "ERROR") as logs,
            patch(
                "identity.database.os.fsync", side_effect=OSError("test-storage-detail")
            ),
        ):
            update = self.client.put(self.group, headers=self.admin, json=self.grant)
            logout = self.client.post("/logout", headers=self.speaker)
        for response in update, logout:
            self.assertEqual(503, response.status_code)
            self.assertNotIn("test-storage-detail", response.text)
        self.assertNotIn("test-storage-detail", "".join(logs.output))
        self.assertEqual(previous, self.epoch())
        self.assertCountEqual(
            [path, path.with_name(path.name + ".snapshot")], list(path.parent.iterdir())
        )
        self.assertEqual(
            ["conf-a"], self.client.get("/access-requests", headers=self.speaker).json()
        )
        profile = self.client.get("/me", headers=self.speaker)
        self.assertEqual(200, profile.status_code)
        self.assertEqual(
            ["discussion.speaker"], [p["name"] for p in profile.json()["permissions"]]
        )
        self.assertEqual(
            200, self.client.post("/logout", headers=self.speaker).status_code
        )
        self.assertNotEqual(previous, self.epoch())
        self.assertEqual(401, self.client.get("/me", headers=self.speaker).status_code)

    def test_failed_membership_change_keeps_epoch_and_removal_rotates_it(self) -> None:
        initial = self.epoch()
        conflict = self.client.post(
            self.group + "/members",
            headers=self.admin,
            json={"email": "speaker@example.org"},
        )
        self.assertEqual(409, conflict.status_code)
        self.assertEqual(initial, self.epoch())
        removed = self.client.delete(
            self.group + "/members/" + self.member, headers=self.admin
        )
        self.assertEqual(200, removed.status_code)
        updated = self.epoch()
        self.assertNotEqual(initial, updated)
        self.assertEqual(
            [], self.client.get("/me", headers=self.speaker).json()["permissions"]
        )
        self.assertEqual(
            200, self.client.delete(self.group, headers=self.admin).status_code
        )
        self.assertNotEqual(updated, self.epoch())

    def test_operator_and_admin_rights_are_global_only(self) -> None:
        self.assertEqual(
            403,
            self.client.get(
                "/admin/permission-catalog", headers=self.speaker
            ).status_code,
        )
        for permission in ("identity.groups.manage", "outbox.manage"):
            body = {**self.base, "permissions": [permission]}
            for method, url in (("PUT", self.group), ("POST", "/admin/groups")):
                rejection = self.client.request(
                    method, url, headers=self.admin, json=body
                )
                self.assertEqual(400, rejection.status_code)
            updated = self.client.put(
                self.group, headers=self.admin, json={**body, "edition_id": "*"}
            )
            self.assertEqual(200, updated.status_code)
        self.assertEqual(
            403, self.client.get("/admin/groups", headers=self.speaker).status_code
        )
