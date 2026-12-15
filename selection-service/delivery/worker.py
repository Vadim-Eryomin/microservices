"""Coordinate the shard queues and Kafka publisher on one delivery thread."""

from __future__ import annotations

import logging
import os

import httpx
import psycopg

from cfp import CFP, Row, Store, now

from .adapters import DemoProviders
from .contracts import INVALID, Event, _envelope, _key, _targets, _validated
from .dispatch import dispatch
from .https import HTTPSProviders
from .inbox import enqueue, receive_record
from .kafka import KafkaBus
from .legacy import restore_legacy_confirmations
from .mail import deliver_mail
from .quarantine import publish_dead_letters, quarantine
from .retry import delivery_failed
from .storage import DUE, init_delivery_schema

LOG = logging.getLogger(__name__)


class Delivery:
    """One worker per selection process, shared by every shard."""

    def __init__(
        self,
        services: list[CFP],
        *,
        prefix: str = "cfp",
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.services = services
        self.providers: dict[Store, DemoProviders | HTTPSProviders] = {}
        self.inflight: set[str] = set()
        self.bus: KafkaBus | None = None
        env = os.getenv("APP_ENV", "development")
        if env not in {"development", "production"}:
            raise RuntimeError("APP_ENV must be development or production")
        self.gateway = HTTPSProviders(http_transport) if env == "production" else None
        try:
            for service in services:
                s = service.s
                init_delivery_schema(s)
                if self.gateway:
                    self.providers[s] = self.gateway
                else:
                    demo = DemoProviders(s.path)
                    self.providers[s] = demo
                    restore_legacy_confirmations(s, demo)
            servers = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "").strip()
            if servers:
                self.bus = KafkaBus(servers, prefix)
        except BaseException:
            self.close()
            raise
        LOG.info(
            "CFP transport %s, %s providers on %d shard(s)",
            "Kafka" if self.bus else "local",
            "HTTPS" if self.gateway else "demo",
            len(services),
        )

    def close(self) -> None:
        try:
            if self.bus:
                self.bus.close()
        finally:
            if self.gateway:
                self.gateway.close()
            else:
                for provider in self.providers.values():
                    provider.close()

    def run_once(self, limit: int = 100) -> list[dict[str, str]]:
        failure: psycopg.Error | None = None
        if self.bus:
            try:
                self.bus.poll(self.receive, limit)
            except psycopg.Error as error:
                # A failed publisher acknowledgement stays in the outbox.
                failure = error
        result: list[dict[str, str]] = []
        cutoff = now()
        for service in self.services:
            try:
                result.extend(self._drain_shard(service, cutoff, limit))
            except psycopg.Error as error:
                # Complete the other shard's work before reporting the outage.
                failure = error
        if failure is not None:
            raise failure
        return result

    def _drain_shard(
        self, service: CFP, cutoff: str, limit: int
    ) -> list[dict[str, str]]:
        s = service.s
        deliver_mail(s, self.providers[s], cutoff, limit)
        result = []
        remaining = limit
        while remaining > 0:
            rows = s.all(DUE, (cutoff, remaining))
            if not rows:
                break
            for row in rows:
                status = self._event(service, row, cutoff)
                result.append({"event_id": row["id"], "status": status})
            remaining -= len(rows)
            if self.bus or self.gateway:
                break  # Async acknowledgements arrive in the next poll.
        publish_dead_letters(s, self.bus, self.inflight, cutoff, limit)
        return result

    def receive(
        self, consumer: str, key: bytes | None, body: bytes, partition: int, offset: int
    ) -> None:
        receive_record(self.services, consumer, key, body, partition, offset)

    def _event(self, service: CFP, row: Row, cutoff: str) -> str:
        s, event_id = service.s, row["id"]
        if event_id in self.inflight:
            return "pending"
        try:
            if row["altered"]:
                raise ValueError("Outbox no longer matches the original event")
            event = _envelope(s, row)
            body = _validated(event)
        except INVALID:
            quarantine(s, "invalid_event", row["payload"].encode(), event_id)
            return "dead_letter"

        if row["published_at"] is None:
            if self.bus:
                self.inflight.add(event_id)
                self.bus.send(_key(event), body, lambda ok: self._ack(s, event, ok))
                return "pending"
            for name in _targets(event):
                enqueue(s, name, event_id)
            self._ack(s, event, True)
            if not _targets(event):
                return "delivered"
        return dispatch(service, self.providers[s], row, event, cutoff)

    def _ack(self, s: Store, event: Event, success: bool) -> None:
        event_id = event["event_id"]
        self.inflight.discard(event_id)
        if not success:
            delivery_failed(s, event_id, "Kafka", now())
            return
        delivered = None if _targets(event) else now()
        with s.atomic():
            s.db.execute(
                """UPDATE outbox SET published_at=%s,delivered_at=%s,attempts=attempts+1,
                last_error=NULL,next_attempt_at=NULL WHERE id=%s AND delivered_at IS NULL AND dead_lettered_at IS NULL""",
                (now(), delivered, event_id),
            )
