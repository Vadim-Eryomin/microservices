"""HTTPS contracts use HTTPX's in-memory transport, never production endpoints."""

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from cfp import CFP, Store
from delivery import Delivery
from delivery_adapters import CONFIRMED, DECLINED, RELEASED
from delivery_https import GatewayError, HTTPSProviders
from tests.test_delivery import SPEAKER, confirmed_proposal, future

CONFIG = {
    "APP_ENV": "production",
    "KAFKA_BOOTSTRAP_SERVERS": "",
    "PROGRAM_URL": "https://gateway.test/program",
    "CRM_URL": "https://gateway.test/crm",
    "MAIL_URL": "https://gateway.test/mail",
    "PROGRAM_TOKEN": "fixture-p",
    "CRM_TOKEN": "fixture-c",
    "MAIL_TOKEN": "fixture-m",
}


def success(request):
    data = json.loads(request.content)
    name = request.url.path.strip("/")
    if name == "mail":
        receipt = {"decision_id": data["decision_id"], "status": "sent"}
    else:
        status = "applied"
        if name == "program":
            status = "released" if data["kind"] == DECLINED else "confirmed"
        receipt = {"event_id": data["event_id"], "status": status}
    return httpx.Response(
        200, json=receipt, headers={"set-cookie": "private=data; Path=/"}
    )


class GatewayTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, CONFIG, clear=True)
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "selection.db"
        self.s = Store(str(self.path))
        self.addCleanup(self.s.db.close)
        self.app = CFP(self.s)

    def start(self, handler):
        self.worker = Delivery([self.app], http_transport=httpx.MockTransport(handler))
        self.addCleanup(self.worker.close)

    def pump(self, check):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            self.worker.run_once()
            if check():
                return
            time.sleep(0.005)
        self.fail("Gateway receipts did not reach the expected state")

    def test_production_validation_fails_closed_and_does_not_echo_credentials(self):
        bad_settings = [
            {"APP_ENV": "invalid"},
            {"PROGRAM_URL": "http://insecure.test/path"},
            {"CRM_URL": "https://user:fixture-z@gateway.test"},
            {"MAIL_URL": "https://gateway.test/mail?token=fixture-z"},
            {"PROGRAM_URL": "https://gateway.test:invalid"},
            {"PROGRAM_URL": "https://gateway.test:99999"},
            {"PROGRAM_URL": "https://gateway.test/path#fragment"},
            {"CRM_TOKEN": CONFIG["PROGRAM_TOKEN"]},
            {"JWT_SECRET": CONFIG["MAIL_TOKEN"]},
            {"PROGRAM_TOKEN": "bad\r\nheader"},
        ]
        for name in CONFIG:
            if name.endswith(("_TOKEN", "_URL")):
                bad_settings.append({name: ""})
        for setting in bad_settings:
            with (
                self.subTest(field=next(iter(setting))),
                patch.dict(os.environ, setting),
            ):
                with self.assertRaises(RuntimeError) as caught:
                    self.start(success)
                self.assertNotIn("fixture-", str(caught.exception))
        self.assertFalse(Path(f"{self.path}.adapters.sqlite3").exists())

    def test_https_program_crm_mail_contracts_and_no_cookie_forwarding(self):
        calls = []

        def handler(request):
            calls.append(request)
            return success(request)

        self.start(handler)
        pid, did = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        self.pump(
            lambda: (
                self.app.saga(pid)["state"] == "compensated"
                and self.s.get("SELECT status FROM notifications")[0] == "sent"
            )
        )
        self.assertFalse(Path(f"{self.path}.adapters.sqlite3").exists())
        self.assertEqual(len(calls), 6)
        recipients = []
        for request in calls:
            name = request.url.path.strip("/").upper()
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), CONFIG[f"{name}_URL"])
            self.assertEqual(
                request.headers["Authorization"], f"Bearer {CONFIG[f'{name}_TOKEN']}"
            )
            self.assertNotIn("Cookie", request.headers)
            self.assertTrue(
                all(0 < t <= 1 for t in request.extensions["timeout"].values())
            )
            data = json.loads(request.content)
            if name == "MAIL":
                self.assertEqual(request.headers["Idempotency-Key"], did)
                self.assertEqual(
                    data,
                    {
                        "decision_id": did,
                        "proposal_id": pid,
                        "speaker_id": SPEAKER,
                        "subject": "Доклад принят",
                        "body": "Speaker only",
                    },
                )
            else:
                self.assertEqual(request.headers["Idempotency-Key"], data["event_id"])
                self.assertEqual(data["payload"]["speaker_id"], SPEAKER)
                self.assertNotIn(b"only", request.content)
                recipients.append((name, data["kind"]))
        self.assertCountEqual(
            recipients,
            [
                ("PROGRAM", CONFIRMED),
                ("PROGRAM", DECLINED),
                ("CRM", CONFIRMED),
                ("CRM", DECLINED),
                ("CRM", RELEASED),
            ],
        )
        self.assertEqual(
            self.s.get("SELECT COUNT(*) FROM organizer_notifications")[0], 1
        )

    def test_decline_requires_explicit_release_and_retries_with_same_key(self):
        attempts = []

        def handler(request):
            event = json.loads(request.content)
            if request.url.path == "/program" and event["kind"] == DECLINED:
                attempts.append(request.headers["Idempotency-Key"])
                if len(attempts) == 1:
                    return httpx.Response(
                        200, json={"event_id": event["event_id"], "status": "confirmed"}
                    )
            return success(request)

        self.start(handler)
        pid, _ = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        self.pump(
            lambda: self.s.get(
                "SELECT last_error FROM outbox WHERE kind=?", (DECLINED,)
            )[0]
        )
        self.assertEqual(self.app.saga(pid)["state"], "releasing_slot")
        self.assertIsNotNone(self.s.get("SELECT 1 FROM accepted_slots"))
        self.assertIsNone(self.s.get("SELECT 1 FROM program_slot_releases"))
        self.assertIsNone(self.s.get("SELECT 1 FROM outbox WHERE kind=?", (RELEASED,)))
        with patch("delivery.now", return_value=future()):
            self.pump(lambda: self.app.saga(pid)["state"] == "compensated")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(self.s.get("SELECT COUNT(*) FROM program_slot_releases")[0], 1)

    def test_mail_timeout_does_not_disclose_a_token_or_create_a_new_id(self):
        attempts = []

        def handler(request):
            if request.url.path == "/mail":
                attempts.append(request.headers["Idempotency-Key"])
                if len(attempts) == 1:
                    raise httpx.ReadTimeout(CONFIG["MAIL_TOKEN"])
            return success(request)

        self.start(handler)
        _, did = confirmed_proposal(self.app)
        with self.assertLogs("delivery", level="WARNING") as logs:
            self.pump(
                lambda: self.s.get("SELECT status FROM notifications")[0] == "failed"
            )
        row = self.s.get("SELECT * FROM notifications")
        self.assertNotIn(CONFIG["MAIL_TOKEN"], str(logs.output) + str(dict(row)))
        self.assertTrue(row["next_attempt_at"])
        with patch("delivery.now", return_value=future()):
            self.pump(
                lambda: self.s.get("SELECT status FROM notifications")[0] == "sent"
            )
        self.assertEqual(attempts, [did, did])

    def test_worker_progresses_during_a_slow_mail_request(self):
        release = threading.Event()
        entered = threading.Event()
        attempts = []

        def handler(request):
            if request.url.path == "/mail":
                attempts.append(request.headers["Idempotency-Key"])
                entered.set()
                release.wait(timeout=3)
            return success(request)

        self.start(handler)
        self.addCleanup(release.set)
        pid, did = confirmed_proposal(self.app)
        self.pump(
            lambda: entered.is_set() and self.app.saga(pid)["state"] == "completed"
        )
        self.assertEqual(attempts, [did])
        self.assertEqual(self.s.get("SELECT status FROM notifications")[0], "pending")
        release.set()
        self.pump(lambda: self.s.get("SELECT status FROM notifications")[0] == "sent")

    def test_gateway_rejects_redirects_errors_wrong_identity_and_bad_receipts(self):
        responses = [
            httpx.Response(307, headers={"Location": "https://other.test/collect"}),
            httpx.Response(503, text="gateway unavailable"),
            httpx.Response(202, json={"decision_id": "d", "status": "sent"}),
            httpx.Response(200, json={"decision_id": "foreign", "status": "sent"}),
            httpx.Response(200, json={"decision_id": "d", "status": "queued"}),
            httpx.Response(
                200, json={"decision_id": "d", "status": "sent", "padding": "x" * 5000}
            ),
            httpx.Response(200, text="not JSON"),
            httpx.Response(
                200, content=b"{", headers={"Content-Type": "application/json"}
            ),
        ]
        urls = []

        def handler(request):
            urls.append(str(request.url))
            return response

        providers = HTTPSProviders(httpx.MockTransport(handler))
        self.addCleanup(providers.close)
        for response in responses:
            with self.assertRaises(GatewayError):
                providers._post("mail", "decision_id", {"decision_id": "d"}, "sent")
        self.assertEqual(urls, [CONFIG["MAIL_URL"]] * len(responses))
