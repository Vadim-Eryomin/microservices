"""Opt-in integration test. Only use an isolated development broker."""

import json
import os
import time
import unittest
import uuid
from unittest.mock import patch

from confluent_kafka import OFFSET_BEGINNING, Consumer, TopicPartition
from confluent_kafka.admin import AdminClient
from confluent_kafka.cimpl import NewTopic

from cfp import CFP, Store
from delivery import DEAD_LETTER, EVENT, Delivery
from delivery.adapters import DemoProviders
from delivery.contracts import ASSIGNED, CONFIRMED, DECLINED, RELEASED
from tests.pg import test_dsn
from tests.test_delivery import REVIEWER, SPEAKER, confirmed_proposal

SERVERS = os.getenv("CFP_TEST_KAFKA_BOOTSTRAP_SERVERS")


@unittest.skipUnless(
    SERVERS, "set CFP_TEST_KAFKA_BOOTSTRAP_SERVERS to a test Kafka broker"
)
class KafkaIntegration(unittest.TestCase):
    def test_saga_consumers_and_dead_letter_topic(self) -> None:
        assert SERVERS
        prefix = f"cfp-test-{uuid.uuid4().hex}"
        events = f"{prefix}.events.v1"
        dead = events + ".dlq"
        admin = AdminClient({"bootstrap.servers": SERVERS})

        def cleanup() -> None:
            for deletion in admin.delete_topics(
                [events, dead], request_timeout=10
            ).values():
                deletion.result(12)

        topics = [
            NewTopic(topic, num_partitions=1, replication_factor=1)
            for topic in (events, dead)
        ]
        for creation in admin.create_topics(topics, request_timeout=10).values():
            creation.result(12)
        self.addCleanup(cleanup)
        s = Store(test_dsn())
        self.addCleanup(s.db.close)
        app = CFP(s)
        pid, _ = confirmed_proposal(app)
        env = patch.dict(
            os.environ,
            APP_ENV="development",
            KAFKA_BOOTSTRAP_SERVERS=SERVERS,
            DEMO_EMAIL_FAIL="0",
            DEMO_PROGRAM_FAIL="0",
            DEMO_CRM_FAIL="0",
        )
        env.start()
        self.addCleanup(env.stop)
        delivery = Delivery([app], prefix=prefix)
        self.addCleanup(delivery.close)
        observer = Consumer(
            {
                "bootstrap.servers": SERVERS,
                "group.id": f"{prefix}.observer",
                "enable.auto.commit": False,
            }
        )
        self.addCleanup(observer.close)
        observer.assign(
            [TopicPartition(topic, 0, OFFSET_BEGINNING) for topic in (events, dead)]
        )
        assert delivery.bus is not None
        delivery.bus.producer.produce(events, key=b"broken", value=b"invalid message")
        seen, failures = [], []
        confirmation, replayed = None, False
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            delivery.run_once()
            for record in observer.consume(20, timeout=0.1):
                self.assertIsNone(record.error())
                if record.value() == b"invalid message":
                    continue
                raw = record.value()
                assert raw is not None
                value = json.loads(raw)
                if record.topic() == dead:
                    DEAD_LETTER.validate(value)
                    failures.append(value)
                    continue
                EVENT.validate(value)
                self.assertNotIn(b"only", raw)
                if value["kind"] in (ASSIGNED, "talk.reviewed"):
                    self.assertEqual(value["payload"]["reviewer_id"], REVIEWER)
                if value["kind"] in (CONFIRMED, DECLINED, RELEASED):
                    self.assertEqual(record.key(), pid.encode())
                    if value["kind"] == CONFIRMED:
                        if confirmation is not None:
                            self.assertEqual(confirmation, value["event_id"])
                            replayed = True
                            continue
                        confirmation = value["event_id"]
                        self.assertEqual(
                            s.one("SELECT reviewer_id FROM reviewer_notifications")[0],
                            REVIEWER,
                        )
                        app.decline(SPEAKER, pid)
                        delivery.bus.producer.produce(
                            events, key=record.key(), value=raw
                        )
                    seen.append(value["kind"])
            if (
                replayed
                and failures
                and RELEASED in seen
                and app.saga(pid)["state"] == "compensated"
            ):
                break
        self.assertTrue(replayed)
        self.assertEqual(seen, [CONFIRMED, DECLINED, RELEASED])
        self.assertEqual([x["reason"] for x in failures], ["invalid_event"])
        self.assertEqual(app.saga(pid)["state"], "compensated")
        self.assertEqual(s.one("SELECT count(*) FROM organizer_notifications")[0], 1)
        self.assertEqual(
            s.one("SELECT count(*) FROM delivery_inbox WHERE completed_at IS NOT NULL")[
                0
            ],
            7,
        )
        self.assertIsNone(s.get("SELECT 1 FROM outbox WHERE delivered_at IS NULL"))
        demo = delivery.providers[s]
        assert isinstance(demo, DemoProviders)
        self.assertEqual(
            demo.db.execute("SELECT COUNT(*) FROM processed_events").fetchall()[0][0], 5
        )
        self.assertEqual(
            demo.db.execute("SELECT status FROM program_talks").fetchall()[0][0],
            "released",
        )
        self.assertEqual(
            demo.db.execute("SELECT slot_released FROM crm_participations").fetchall()[
                0
            ][0],
            1,
        )
