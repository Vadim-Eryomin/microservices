"""Small non-blocking Kafka transport. All callbacks run on the delivery thread."""

from __future__ import annotations

import logging
from collections.abc import Callable

import psycopg
from confluent_kafka import Consumer, KafkaError, KafkaException, Message, Producer

from .contracts import ROUTES

LOG = logging.getLogger(__name__)


def _check_commit(error: KafkaError | None, partitions: object) -> None:
    if error:
        LOG.warning("Kafka offset commit failed (%s), replay is safe", error.name())


class KafkaBus:
    def __init__(self, servers: str, prefix: str = "cfp") -> None:
        self.topic = f"{prefix}.events.v1"
        self.common = {
            "bootstrap.servers": servers,
            "socket.timeout.ms": 3000,
            "log_level": 0,
        }
        self.producer = Producer(
            {
                **self.common,
                "enable.idempotence": True,
                "acks": "all",
                "message.timeout.ms": 5000,
                "request.timeout.ms": 3000,
                "queue.buffering.max.messages": 500,
            }
        )
        self.consumers = {}
        self.pending: dict[str, Message] = {}
        for name in sorted({name for names in ROUTES.values() for name in names}):
            consumer = Consumer(
                {
                    **self.common,
                    "group.id": f"{prefix}.{name}.v1",
                    "auto.offset.reset": "earliest",
                    "enable.auto.commit": False,
                    "enable.auto.offset.store": False,
                    "on_commit": _check_commit,
                    "session.timeout.ms": 10000,
                }
            )
            consumer.subscribe([self.topic])
            self.consumers[name] = consumer

    def send(
        self,
        key: bytes,
        body: bytes,
        completed: Callable[[bool], None],
        *,
        dead_letter: bool = False,
    ) -> None:
        topic = self.topic + ".dlq" if dead_letter else self.topic
        try:
            self.producer.produce(
                topic,
                key=key,
                value=body,
                on_delivery=lambda error, _: completed(error is None),
            )
        except (KafkaException, BufferError):
            completed(False)

    def poll(
        self, receive: Callable[[str, bytes | None, bytes, int, int], None], limit: int
    ) -> None:
        self.producer.poll(0)
        for name, consumer in self.consumers.items():
            for _ in range(limit):
                message = self.pending.get(name) or consumer.poll(0)
                if message is None:
                    break
                if issue := message.error():
                    LOG.warning("Kafka group %s: %s", name, issue.name())
                    break
                partition, offset = message.partition(), message.offset()
                if partition is None or offset is None:
                    raise RuntimeError("Kafka message lacks a partition or offset")
                # A DB failure must leave this group at the same record. Never commit
                # a later offset over a message that has not reached the durable inbox.
                self.pending[name] = message
                try:
                    receive(
                        name,
                        message.key(),
                        message.value() or b"",
                        partition,
                        offset,
                    )
                except psycopg.Error as error:
                    LOG.error(
                        "Kafka inbox %s unavailable (%s)", name, type(error).__name__
                    )
                    break
                del self.pending[name]
                try:
                    consumer.commit(message=message, asynchronous=True)
                except KafkaException:
                    # On reassignment the new owner will receive a harmless replay.
                    LOG.warning("Kafka group %s could not commit its offset", name)
                    break

    def close(self) -> None:
        self.producer.flush(2)
        for consumer in self.consumers.values():
            consumer.close()
