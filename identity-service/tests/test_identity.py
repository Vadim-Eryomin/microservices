import os
import tempfile
import unittest

DB = tempfile.NamedTemporaryFile(prefix="identity-test-", suffix=".sqlite3", delete=False)
DB.close()
os.environ["AUTH_DATABASE_PATH"] = DB.name
os.environ["JWT_SECRET"] = "test-secret-that-is-long-enough-for-hmac"
os.environ["BOOTSTRAP_ADMIN_TOKEN"] = "one-time-bootstrap-token-for-automated-test"

from fastapi.testclient import TestClient
from main import app, store


class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        with store.db:
            store.db.execute("DELETE FROM memberships")
            store.db.execute("DELETE FROM groups")
            store.db.execute("DELETE FROM users")

    def test_register_login_and_group_permissions_are_edition_scoped(self):
        missing_bootstrap = self.client.post("/register", json={"email": "intruder@example.org", "display_name": "Intruder", "password": "intruder-password"})
        self.assertEqual(403, missing_bootstrap.status_code)
        admin = self.client.post("/register", json={"email": "admin@example.org", "display_name": "Admin", "password": "administrator-password", "bootstrap_token": os.environ["BOOTSTRAP_ADMIN_TOKEN"]})
        self.assertEqual(201, admin.status_code)
        admin_token = admin.json()["access_token"]
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        self.assertIn("identity.groups.manage", [p["name"] for p in self.client.get("/me", headers=admin_headers).json()["permissions"]])

        created = self.client.post("/register", json={"email": "reviewer@example.org", "display_name": "Reviewer", "password": "reviewer-password"})
        self.assertEqual(201, created.status_code)
        reviewer_token = created.json()["access_token"]
        reviewer_headers = {"Authorization": f"Bearer {reviewer_token}"}
        self.assertEqual(403, self.client.get("/admin/groups", headers=reviewer_headers).status_code)

        group = self.client.post("/admin/groups", headers=admin_headers, json={
            "group_name": "conf-02-12-2026-reviewers",
            "edition_id": "conf-02-12-2026",
            "permissions": ["review.assignment.view", "review.submit"],
        })
        self.assertEqual(201, group.status_code, group.text)
        member = self.client.post(f"/admin/groups/{group.json()['id']}/members", headers=admin_headers, json={"email": "reviewer@example.org"})
        self.assertEqual(201, member.status_code, member.text)

        login = self.client.post("/login", json={"email": "reviewer@example.org", "password": "reviewer-password"})
        self.assertEqual(200, login.status_code)
        profile = self.client.get("/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"}).json()
        self.assertEqual({"review.assignment.view", "review.submit"}, {p["name"] for p in profile["permissions"]})
        self.assertTrue(all(p["edition_id"] == "conf-02-12-2026" for p in profile["permissions"]))

    def test_duplicate_registration_bad_password_and_missing_token(self):
        response = self.client.post("/register", json={"email": "user@example.org", "display_name": "User", "password": "long-enough-password", "bootstrap_token": os.environ["BOOTSTRAP_ADMIN_TOKEN"]})
        self.assertEqual(201, response.status_code)
        duplicate = self.client.post("/register", json={"email": "user@example.org", "display_name": "User", "password": "long-enough-password"})
        self.assertEqual(409, duplicate.status_code)
        bad_login = self.client.post("/login", json={"email": "user@example.org", "password": "wrong-password"})
        self.assertEqual(401, bad_login.status_code)
        self.assertEqual(401, self.client.get("/me").status_code)


if __name__ == "__main__":
    unittest.main()
