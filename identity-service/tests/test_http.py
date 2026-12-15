import hmac
from unittest.mock import patch

import psycopg
from identity_case import IdentityCase


class HTTPTests(IdentityCase):
    def test_database_errors_are_private_and_recovery_is_possible(self) -> None:
        admin = self.account(first=True)
        request_id = "1234abcd" * 4
        headers = {**admin, "X-Request-ID": request_id}
        with (
            self.assertLogs("uvicorn.error", "ERROR") as logs,
            patch.object(
                self.store,
                "_connect",
                side_effect=psycopg.OperationalError("SELECT secret_connect_string"),
            ),
        ):
            self.assertEqual(200, self.client.get("/health/live").status_code)
            for path in ("/me", "/health/ready", "/registration"):
                response = self.client.get(path, headers=headers)
                self.assertEqual(503, response.status_code)
                self.assertEqual(request_id, response.headers["X-Request-ID"])
                self.assertEqual(
                    {"detail": "Сервис временно недоступен. Повторите попытку позже."},
                    response.json(),
                )
        self.assertNotIn("secret_connect_string", "".join(logs.output))
        self.assertIn(request_id, "".join(logs.output))
        self.store.close()
        self.assertEqual(200, self.client.get("/health/ready").status_code)
        self.assertEqual(200, self.client.get("/me", headers=headers).status_code)

    def test_service_routes_are_hidden_and_names_require_service_key(self) -> None:
        paths = self.client.get("/openapi.json").json()["paths"]
        self.assertIn("/register", paths)
        self.assertIn("/me", paths)
        for private in ("/internal/names", "/health/live", "/health/ready", "/metrics"):
            self.assertNotIn(private, paths)
        admin = self.account(first=True)
        user_id = self.client.get("/me", headers=admin).json()["id"]
        url = "/internal/names"
        self.assertEqual(
            403,
            self.client.post(
                url, headers={"X-Service-Key": "invalid"}, json=[user_id]
            ).status_code,
        )
        key = hmac.new(
            self.settings.jwt_secret.encode(), b"selection:names", "sha256"
        ).hexdigest()
        result = self.client.post(
            url, headers={"X-Service-Key": key}, json=[user_id, "missing"]
        )
        self.assertEqual({user_id: "owner"}, result.json())
