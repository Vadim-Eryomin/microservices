import os
import secrets
import unittest

os.environ["AUTH_DATABASE_PATH"] = ":memory:"
os.environ["JWT_SECRET"] = secrets.token_urlsafe(48)
os.environ["BOOTSTRAP_ADMIN_TOKEN"] = secrets.token_urlsafe(48)

import jwt
from fastapi.testclient import TestClient

from main import app, store


class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        with store.db:
            store.db.execute("DELETE FROM access_requests")
            store.db.execute("DELETE FROM memberships")
            store.db.execute("DELETE FROM groups")
            store.db.execute("DELETE FROM users")

    def test_register_login_and_group_permissions_are_edition_scoped(self):
        missing_bootstrap = self.client.post(
            "/register",
            json={
                "email": "intruder@example.org",
                "display_name": "Intruder",
                "password": "intruder-password",
            },
        )
        self.assertEqual(403, missing_bootstrap.status_code)
        admin = self.client.post(
            "/register",
            json={
                "email": "admin@example.org",
                "display_name": "Admin",
                "password": "administrator-password",
                "bootstrap_token": os.environ["BOOTSTRAP_ADMIN_TOKEN"],
            },
        )
        self.assertEqual(201, admin.status_code)
        admin_token = admin.json()["access_token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        self.assertIn(
            "identity.groups.manage",
            [
                p["name"]
                for p in self.client.get("/me", headers=admin_headers).json()[
                    "permissions"
                ]
            ],
        )

        created = self.client.post(
            "/register",
            json={
                "email": "reviewer@example.org",
                "display_name": "Reviewer",
                "password": "reviewer-password",
            },
        )
        self.assertEqual(201, created.status_code)
        reviewer_token = created.json()["access_token"]
        reviewer_headers = {"Authorization": f"Bearer {reviewer_token}"}
        self.assertEqual(
            403, self.client.get("/admin/groups", headers=reviewer_headers).status_code
        )

        group = self.client.post(
            "/admin/groups",
            headers=admin_headers,
            json={
                "group_name": "conf-02-12-2026-reviewers",
                "edition_id": "conf-02-12-2026",
                "permissions": ["review.assignment.view", "review.submit"],
            },
        )
        self.assertEqual(201, group.status_code, group.text)
        member = self.client.post(
            f"/admin/groups/{group.json()['id']}/members",
            headers=admin_headers,
            json={"email": "reviewer@example.org"},
        )
        self.assertEqual(201, member.status_code, member.text)

        login = self.client.post(
            "/login",
            json={"email": "reviewer@example.org", "password": "reviewer-password"},
        )
        self.assertEqual(200, login.status_code)
        profile = self.client.get(
            "/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"}
        ).json()
        self.assertEqual(
            {"review.assignment.view", "review.submit"},
            {p["name"] for p in profile["permissions"]},
        )
        self.assertTrue(
            all(p["edition_id"] == "conf-02-12-2026" for p in profile["permissions"])
        )

    def test_duplicate_registration_bad_password_and_missing_token(self):
        response = self.client.post(
            "/register",
            json={
                "email": "user@example.org",
                "display_name": "User",
                "password": "long-enough-password",
                "bootstrap_token": os.environ["BOOTSTRAP_ADMIN_TOKEN"],
            },
        )
        self.assertEqual(201, response.status_code)
        duplicate = self.client.post(
            "/register",
            json={
                "email": "user@example.org",
                "display_name": "User",
                "password": "long-enough-password",
            },
        )
        self.assertEqual(409, duplicate.status_code)
        bad_login = self.client.post(
            "/login", json={"email": "user@example.org", "password": "wrong-password"}
        )
        self.assertEqual(401, bad_login.status_code)
        self.assertEqual(401, self.client.get("/me").status_code)

    def account(self, name="owner", first=False):
        body = {
            "display_name": name,
            "email": name + "@example.org",
            "password": secrets.token_urlsafe(30),
        }
        if first:
            body["bootstrap_token"] = os.environ["BOOTSTRAP_ADMIN_TOKEN"]
        response = self.client.post("/register", json=body)
        self.assertEqual(response.status_code, 201)
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def test_setup_logout_and_validation_secrets(self):
        self.assertTrue(self.client.get("/registration").json()["setup_required"])
        invalid = secrets.token_hex(18)
        r = self.client.post(
            "/register",
            json={
                "email": "bad",
                "display_name": " ",
                "password": "12",
                "bootstrap_token": invalid,
            },
        )
        self.assertEqual(422, r.status_code)
        self.assertNotIn(invalid, r.text)
        self.assertNotIn("12", r.text)
        owner = self.account(first=True)
        self.assertFalse(self.client.get("/registration").json()["setup_required"])
        self.assertEqual(200, self.client.post("/logout", headers=owner).status_code)
        for path in ("/me", "/admin/groups"):
            self.assertEqual(401, self.client.get(path, headers=owner).status_code)

    def test_minimal_token_and_restricted_metrics(self):
        admin = self.account(first=True)
        member = self.account("member")
        claims = jwt.decode(
            admin["Authorization"].split()[1],
            os.environ["JWT_SECRET"],
            algorithms=["HS256"],
            issuer="conference-identity",
        )
        self.assertEqual({"iss", "sub", "iat", "exp", "jti"}, set(claims))
        self.assertEqual(403, self.client.get("/metrics", headers=member).status_code)
        response = self.client.get("/metrics", headers=admin)
        self.assertIn('identity_http_requests_total{status="201"}', response.text)
        self.assertNotIn(claims["sub"], response.text)

    def test_requests_grants_revocation_and_protected_group(self):
        owner = self.account(first=True)
        member = self.account("member")
        edition = {"edition_id": "conf-a"}
        groups = "/admin/groups"
        platform = self.client.get(groups, headers=owner).json()[0]
        self.assertEqual(
            409,
            self.client.delete(
                groups + "/" + platform["id"], headers=owner
            ).status_code,
        )
        for _ in range(2):
            self.assertEqual(
                200,
                self.client.post(
                    "/access-requests", headers=member, json=edition
                ).status_code,
            )
        self.assertEqual(
            1, len(self.client.get("/admin/access-requests", headers=owner).json())
        )
        self.assertEqual(
            403, self.client.get("/admin/access-requests", headers=member).status_code
        )
        group = self.client.post(
            groups,
            headers=owner,
            json={
                **edition,
                "group_name": "test",
                "permissions": [
                    "proposal.submit",
                    "review.assignment.manage",
                    "review.assignment.view",
                    "review.submit",
                ],
            },
        ).json()
        path = groups + "/" + group["id"] + "/members"
        response = self.client.post(
            path, headers=owner, json={"email": "member@example.org"}
        ).json()
        self.assertFalse(self.client.get("/access-requests", headers=member).json())
        review_url = "/reviewers?edition_id=conf-a"
        self.assertEqual(
            [{"display_name": "member", "id": response["user_id"]}],
            self.client.get(review_url, headers=member).json(),
        )
        self.assertEqual(
            403,
            self.client.get("/reviewers?edition_id=conf-b", headers=member).status_code,
        )
        self.assertEqual(
            200,
            self.client.post(
                "/coauthors/resolve",
                headers=member,
                json={**edition, "email": "owner@example.org"},
            ).status_code,
        )
        self.assertEqual(
            200,
            self.client.delete(
                path + "/" + response["user_id"], headers=owner
            ).status_code,
        )
        self.assertEqual(403, self.client.get(review_url, headers=member).status_code)
        self.assertEqual(
            [], self.client.get("/me", headers=member).json()["permissions"]
        )


if __name__ == "__main__":
    unittest.main()
