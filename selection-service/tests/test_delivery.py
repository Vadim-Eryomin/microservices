"""Delivery tests use isolated PostgreSQL schemas and the real CFP commands."""

import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock, patch

import psycopg
from psycopg.abc import Query
from psycopg.pq import TransactionStatus

from cfp import CFP, Principal, Row, Store, now
from delivery import DEAD_LETTER, EVENT, Delivery, _envelope
from delivery.adapters import DemoProviders
from delivery.contracts import CONFIRMED, DECLINED, RELEASED
from delivery.kafka import KafkaBus
from tests.pg import test_dsn


def future() -> str:
    return (datetime.now(UTC) + timedelta(days=1)).isoformat()


def actor(name: str, *permissions: str) -> Principal:
    return Principal(name, [{"name": p, "edition_id": "*"} for p in permissions])


COORD = actor(
    "chair",
    "round.manage",
    "proposal.manage",
    "decision.manage",
    "review.assignment.manage",
    "notification.retry",
    "discussion.internal",
)
SPEAKER = actor(
    "speaker",
    "proposal.submit",
    "proposal.edit",
    "discussion.speaker",
    "participation.confirm",
    "participation.decline",
)
REVIEWER = actor("reviewer", "review.submit", "review.assignment.view")


TALK: dict[str, Any] = {
    "title": "События",
    "abstract": "Тезисы",
    "public_description": "Описание",
    "audience": "Разработчики",
    "benefit": "Практика",
    "format": "лекция",
    "duration_minutes": 40,
    "language": "ru",
    "committee_notes": "Committee only",
}


def confirmed_proposal(app: CFP) -> tuple[str, str]:
    rid = app.open_round(COORD, "edition", future(), ["quality"], 1, 2)["id"]
    pid = app.create(SPEAKER, rid, TALK)["id"]
    app.submit(SPEAKER, pid)
    app.assign(COORD, pid, REVIEWER)
    app.review(REVIEWER, pid, {"quality": 5}, "Reviewer only")
    app.close_round(COORD, rid)
    did = app.decide(COORD, pid, "accepted", "Speaker only")["id"]
    app.publish(COORD, pid, did)
    app.confirm(SPEAKER, pid)
    return pid, did


class DeliveryCase(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(
            os.environ,
            APP_ENV="development",
            KAFKA_BOOTSTRAP_SERVERS="",
            DEMO_EMAIL_FAIL="0",
            DEMO_PROGRAM_FAIL="0",
            DEMO_CRM_FAIL="0",
        )
        env.start()
        self.addCleanup(env.stop)
        self.path = test_dsn()
        self.start()
        self.addCleanup(self.stop)

    def start(self) -> None:
        self.s = Store(self.path)
        self.app = CFP(self.s)
        self.worker = Delivery([self.app])
        adapter = self.worker.providers[self.s]
        assert isinstance(adapter, DemoProviders)
        self.demo = adapter
        self.provider = adapter.db

    def stop(self) -> None:
        self.worker.close()
        self.s.db.close()

    def scalar(self, sql: Query) -> Any:
        row = self.provider.execute(sql).fetchone()
        assert row is not None
        return row[0]

    def by_kind(self, kind: str) -> Row:
        return self.s.one("SELECT * FROM outbox WHERE kind=%s", (kind,))

    def publish_announcements(self) -> None:
        count = self.s.one("SELECT COUNT(*) FROM outbox WHERE kind<>%s", (CONFIRMED,))[
            0
        ]
        self.worker.run_once(limit=count)
        self.assertIsNone(self.by_kind(CONFIRMED)["published_at"])


class DeliveryTests(DeliveryCase):
    def test_program_outage_and_restart_preserve_order_and_complete_saga(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.app.decline(SPEAKER, pid)
        with patch.dict(os.environ, DEMO_PROGRAM_FAIL="1"):
            self.worker.run_once()
            self.assertTrue(self.by_kind(CONFIRMED)["next_attempt_at"])
            self.assertIsNone(self.by_kind(DECLINED)["published_at"])
            self.assertEqual(
                self.scalar("SELECT status FROM crm_participations"), "confirmed"
            )
            self.assertIsNotNone(self.s.get("SELECT 1 FROM accepted_slots"))
            self.assertIsNone(self.s.get("SELECT 1 FROM program_slot_releases"))
        self.stop()
        self.start()
        with patch("delivery.worker.now", return_value=future()):
            self.worker.run_once()
            self.assertFalse(self.worker.run_once())
        self.assertEqual(self.app.saga(pid)["state"], "compensated")
        self.assertEqual(self.scalar("SELECT status FROM program_talks"), "released")
        self.assertEqual(self.scalar("SELECT slot_released FROM crm_participations"), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 5)
        self.assertIsNone(self.s.get("SELECT 1 FROM accepted_slots"))
        self.assertEqual(self.s.one("SELECT count(*) FROM program_slot_releases")[0], 1)
        self.assertIsNone(self.s.get("SELECT 1 FROM outbox WHERE delivered_at IS NULL"))
        rows = self.s.all(
            "SELECT event_id FROM organizer_notifications WHERE proposal_id=%s", (pid,)
        )
        self.assertEqual([x["event_id"] for x in rows], [self.by_kind(RELEASED)["id"]])
        self.assertNotIn(
            "organizer_notifications", self.app.detail(pid, SPEAKER, "speaker")
        )

    def test_crash_after_provider_commit_before_saga_ack_is_idempotent(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        with patch.object(
            self.app, "integration_completed", side_effect=psycopg.OperationalError
        ):
            self.worker.run_once()
        self.assertIsNone(self.by_kind(CONFIRMED)["delivered_at"])
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 2)
        self.stop()
        self.start()
        with patch("delivery.worker.now", return_value=future()):
            self.worker.run_once()
        self.assertTrue(self.by_kind(CONFIRMED)["delivered_at"])
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 2)
        saga = self.app.saga(pid)
        self.assertEqual(saga["state"], "completed")
        self.assertEqual(
            sum(x["step"] == "confirmation_delivered" for x in saga["steps"]), 1
        )

    def test_automatic_email_retry_and_provider_deduplication(self) -> None:
        pid, did = confirmed_proposal(self.app)
        with patch.dict(os.environ, DEMO_EMAIL_FAIL="1", DEMO_CRM_FAIL="1"):
            self.worker.run_once()
            self.worker.run_once()
        info = self.app.detail(pid, COORD, "coordinator")["notifications"][0]
        self.assertEqual((info["status"], info["attempts"]), ("failed", 1))
        self.assertTrue(info["next_attempt_at"])
        self.assertTrue(info["last_error"])
        self.assertEqual(self.app.saga(pid)["state"], "notifying")
        self.assertEqual(self.scalar("SELECT count(*) FROM sent_messages"), 0)
        self.stop()
        self.start()
        with patch("delivery.worker.now", return_value=future()):
            self.worker.run_once()
        info = self.app.detail(pid, COORD, "coordinator")["notifications"][0]
        self.assertEqual((info["status"], info["attempts"]), ("sent", 2))
        self.assertIsNone(info["last_error"])
        self.assertIsNone(info["next_attempt_at"])
        self.assertEqual(self.app.saga(pid)["state"], "completed")
        # Simulate loss of the CFP acknowledgement after the provider committed.
        with self.s.atomic():
            self.s.db.execute("UPDATE notifications SET status='failed',sent_at=NULL")
        self.app.retry_email(COORD, did)
        self.worker.run_once()
        self.assertEqual(
            self.s.one("SELECT sent_at FROM notifications")[0], info["sent_at"]
        )
        self.assertEqual(self.scalar("SELECT count(*) FROM sent_messages"), 1)
        self.assertEqual(self.scalar("SELECT recipient_id FROM sent_messages"), SPEAKER)
        self.assertEqual(self.scalar("SELECT body FROM sent_messages"), "Speaker only")

    def test_bad_messages_are_quarantined_once_without_leaking_content(self) -> None:
        with self.s.atomic():
            self.s.emit(
                "round.opened",
                {"round_id": "r", "edition_id": "e", "deadline": "invalid"},
            )
            self.s.emit(
                "talk.submitted",
                {
                    "proposal_id": "p",
                    "edition_id": "e",
                    "speaker_id": "s",
                    "version": 1,
                    "committee_notes": "PRIVATE",
                },
            )
            self.s.emit(
                "round.closed", {"round_id": "x", "edition_id": "e", "deadline": now()}
            )
        for name in ("crm", "program", "organizer"):
            self.worker.receive(name, b"p", b"PRIVATE invalid json", 0, 7)
        self.worker.run_once()
        self.worker.run_once()
        self.assertTrue(self.by_kind("round.closed")["delivered_at"])
        self.assertEqual(
            self.s.one(
                "SELECT count(*) FROM outbox WHERE dead_lettered_at IS NOT NULL"
            )[0],
            2,
        )
        rows = self.s.all("SELECT * FROM dead_letters")
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertNotIn("PRIVATE", row["message"])
            self.assertTrue(row["published_at"])
            DEAD_LETTER.validate(json.loads(row["message"]))

    def test_legacy_confirmation_enriched_without_fabricated_values(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        with self.s.atomic():
            self.s.db.execute(
                "UPDATE versions SET language='',format='',duration_minutes=NULL"
            )
            self.s.db.execute(
                "UPDATE outbox SET payload=%s WHERE kind=%s",
                (json.dumps({"proposal_id": pid, "edition_id": "edition"}), CONFIRMED),
            )
            # A pre-upgrade outbox has no corresponding original-copy row.
            self.s.db.execute(
                "DELETE FROM delivery_sources WHERE kind=%s", (CONFIRMED,)
            )
        self.stop()
        self.start()
        event = _envelope(self.s, self.by_kind(CONFIRMED))
        EVENT.validate(event)
        self.assertTrue(event["payload"]["legacy"])
        self.worker.run_once()
        self.assertIsNone(self.scalar("SELECT duration_minutes FROM program_talks"))
        self.assertTrue(self.by_kind(CONFIRMED)["delivered_at"])

    def test_kafka_ack_and_consumer_receipts_are_distinct_and_shard_scoped(
        self,
    ) -> None:
        other = Store(test_dsn())
        self.addCleanup(other.db.close)
        worker = Delivery([CFP(other), self.app])
        self.addCleanup(worker.close)
        pid, _ = confirmed_proposal(self.app)
        # Process the announcements locally so the fake broker receives one event.
        self.publish_announcements()
        broker = worker.bus = Mock()
        worker.run_once()
        key, body, ack = broker.send.call_args.args
        self.assertEqual(key, pid.encode())
        self.assertEqual(json.loads(body)["kind"], CONFIRMED)
        self.assertFalse(self.by_kind(CONFIRMED)["published_at"])
        self.assertEqual(self.s.db.info.transaction_status, TransactionStatus.IDLE)
        self.assertNotIn(b"only", body)
        ack(False)
        self.assertFalse(self.by_kind(CONFIRMED)["published_at"])
        self.assertIsNotNone(self.by_kind(CONFIRMED)["next_attempt_at"])
        with patch("delivery.worker.now", return_value=future()):
            worker.run_once()
        key, body, ack = broker.send.call_args.args
        ack(True)
        self.assertTrue(self.by_kind(CONFIRMED)["published_at"])
        self.assertFalse(self.by_kind(CONFIRMED)["delivered_at"])
        altered = json.loads(body)
        altered["payload"]["title"] = "Forgery"
        worker.receive("program", key, json.dumps(altered).encode(), 0, 1)
        self.assertIsNotNone(self.s.get("SELECT * FROM dead_letters"))
        worker.receive("crm", key, body, 0, 2)
        worker.run_once()
        self.assertFalse(self.by_kind(CONFIRMED)["delivered_at"])
        for i in range(3, 5):
            worker.receive("program", key, body, 0, i)
        worker.run_once()
        worker.receive("program", key, body, 0, 5)
        worker.run_once()
        self.assertTrue(self.by_kind(CONFIRMED)["delivered_at"])
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 2)
        self.assertEqual(self.scalar("SELECT title FROM program_talks"), "События")
        self.assertIsNone(other.get("SELECT * FROM delivery_inbox"))

    def test_failed_inbox_persistence_never_skips_an_offset(self) -> None:
        bus = KafkaBus.__new__(KafkaBus)
        consumer, message = Mock(), Mock()
        message.error.return_value = None
        consumer.poll.side_effect = [message, None]
        bus.producer, bus.consumers, bus.pending = Mock(), {"crm": consumer}, {}
        receive = Mock(side_effect=[psycopg.OperationalError, None])
        bus.poll(receive, 10)
        consumer.commit.assert_not_called()
        bus.poll(receive, 10)
        consumer.commit.assert_called_once_with(message=message, asynchronous=True)
        self.assertEqual(receive.call_count, 2)

    def test_missing_consumer_triggers_republication_with_stable_identity(self) -> None:
        pid, _ = confirmed_proposal(self.app)
        self.publish_announcements()
        broker = self.worker.bus = Mock()
        self.worker.run_once()
        key, body, ack = broker.send.call_args.args
        ack(True)
        self.worker.receive("program", key, body, 0, 0)
        self.worker.run_once()
        self.assertTrue(self.by_kind(CONFIRMED)["next_attempt_at"])
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 1)
        with patch("delivery.worker.now", return_value=future()):
            self.worker.run_once()
            self.worker.run_once()
            self.assertEqual(broker.send.call_count, 2)
            replay_key, replay_body, ack = broker.send.call_args.args
            self.assertEqual((replay_key, replay_body), (key, body))
            ack(True)
            for name in ("program", "crm"):
                self.worker.receive(name, key, body, 0, 1)
            self.worker.run_once()
        self.assertEqual(self.scalar("SELECT count(*) FROM processed_events"), 2)
        self.assertEqual(self.app.saga(pid)["state"], "completed")

    def test_dead_letter_ack_is_retried_after_a_broker_failure(self) -> None:
        with self.s.atomic():
            self.s.emit("not.a.known.event", {"secret": "PRIVATE"})
        broker = self.worker.bus = Mock()
        self.worker.run_once()
        key, body, ack = broker.send.call_args.args
        self.assertTrue(broker.send.call_args.kwargs["dead_letter"])
        self.assertNotIn(b"PRIVATE", body)
        ack(False)
        self.assertIsNone(self.s.one("SELECT published_at FROM dead_letters")[0])
        self.worker.run_once()
        self.assertEqual(broker.send.call_count, 1)
        with patch("delivery.worker.now", return_value=future()):
            self.worker.run_once()
        self.assertEqual(broker.send.call_count, 2)
        replay_key, replay_body, ack = broker.send.call_args.args
        self.assertEqual((replay_key, replay_body), (key, body))
        ack(True)
        self.assertIsNotNone(self.s.one("SELECT published_at FROM dead_letters")[0])
        self.assertIsNone(self.s.one("SELECT delivered_at FROM outbox")[0])
