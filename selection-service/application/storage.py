"""Edition placement and optional short-lived caching of derived lists."""

import hashlib
import json
import logging
import os
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import cast

import redis
from psycopg import sql

import cfp
from cfp import CFP, DomainError, Principal, Store
from delivery import init_delivery_schema

from . import read_models
from .access import Data
from .read_models import round_info

log = logging.getLogger("uvicorn.error")


def tick_if_due(service: CFP) -> None:
    timestamp = cfp.now()
    if service.s.get(
        """SELECT 1 WHERE EXISTS (
        SELECT FROM rounds WHERE status='open' AND deadline::timestamptz<=%s)
        OR EXISTS (SELECT FROM proposals WHERE status='accepted' AND confirmation_deadline::timestamptz<=%s)""",
        (timestamp, timestamp),
    ):
        service.tick()


class Shards:
    def __init__(self) -> None:
        urls = [os.getenv("DATABASE_URL"), os.getenv("SHARD_1_URL")]
        if not all(urls) or urls[0] == urls[1]:
            raise RuntimeError("Set distinct DATABASE_URL and SHARD_1_URL")
        self.services = [CFP(Store(url)) for url in urls if url]
        self.locations: dict[str, int] = {}
        for index, service in enumerate(self.services):
            init_delivery_schema(service.s)
            with service.s.atomic():
                service.s.db.execute(read_models.READ_MODELS)
            for row in service.s.all("SELECT edition_id FROM rounds"):
                if row["edition_id"] in self.locations:
                    raise RuntimeError("Duplicate conference edition across shards")
                self.locations[row["edition_id"]] = index
        self.generation = uuid.uuid4().hex
        self.redis = None
        if os.getenv("REDIS_URL"):
            self.redis = redis.Redis.from_url(
                os.environ["REDIS_URL"],
                socket_timeout=0.15,
                socket_connect_timeout=0.15,
                decode_responses=True,
                retry_on_timeout=False,
            )

    def close(self) -> None:
        for service in self.services:
            service.s.close()
        if self.redis:
            self.redis.connection_pool.disconnect()

    def locate(self, edition: str) -> int:
        return self.locations.get(
            edition, hashlib.sha256(edition.encode()).digest()[0] % len(self.services)
        )

    def by_edition(self, edition: str) -> CFP:
        return self.services[self.locate(edition)]

    def find(self, table: str, uid: str) -> CFP:
        columns = {
            "rounds": "id",
            "proposals": "id",
            "decisions": "id",
            "outbox": "id",
            "reviewer_notifications": "event_id",
        }
        query = sql.SQL("SELECT 1 FROM {} WHERE {}=%s").format(
            sql.Identifier(table), sql.Identifier(columns[table])
        )
        for service in self.services:
            if service.s.get(query, (uid,)):
                return service
        raise DomainError(404, "Запись не найдена")

    def indices(self, index: int | None) -> Iterable[int]:
        if index is None:
            return range(len(self.services))
        if index not in range(len(self.services)):
            raise DomainError(404, "Раздел не найден")
        return [index]

    def cached(
        self, index: int, scope: str, build: Callable[[CFP], list[Data]]
    ) -> list[Data]:
        service = self.services[index]
        tick_if_due(service)
        if self.redis is None:
            return build(service)
        with service.s.lock:
            rev = service.s.one("SELECT revision FROM projection_revision")["revision"]
        key = (
            f"cfp:{self.generation}:{index}:{rev}:"
            + hashlib.sha256(scope.encode()).hexdigest()
        )
        try:
            hit = self.redis.get(key)
            if hit is not None:
                items: list[Data] = json.loads(cast(str, hit))
                if not isinstance(items, list) or not all(
                    isinstance(item, dict) for item in items
                ):
                    raise ValueError("Invalid cached list")
                return items
        except (redis.RedisError, ValueError):
            log.warning('{"event":"cache_read_failed"}')
            return build(service)
        data = build(service)
        try:
            self.redis.setex(key, 30, json.dumps(data))
        except redis.RedisError:
            log.warning('{"event":"cache_write_failed"}')
        return data

    def public(self, index: int | None = None) -> list[Data]:
        def read(service: CFP) -> list[Data]:
            return [
                round_info(row)
                for row in service.s.all(
                    """SELECT id,edition_id,title,deadline,criteria,status,confirmation_days,min_reviews
                   FROM rounds WHERE status='open'"""
                )
            ]

        rows = [
            row
            for i in self.indices(index)
            for row in self.cached(i, "public", read)
            if datetime.fromisoformat(row["deadline"])
            > datetime.fromisoformat(cfp.now())
        ]
        return sorted(rows, key=lambda x: x["deadline"])

    def proposals(
        self, user: Principal, index: int | None = None, role: str | None = None
    ) -> list[Data]:
        permissions = sorted({(p["name"], p["edition_id"]) for p in user.permissions})
        scope = json.dumps([user, permissions, role])

        def read(service: CFP) -> list[Data]:
            return read_models.read(service, user, permissions, role)

        rows = [row for i in self.indices(index) for row in self.cached(i, scope, read)]
        return sorted(rows, key=lambda x: x["updated_at"], reverse=True)
