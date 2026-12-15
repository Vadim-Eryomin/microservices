"""HTTPS gateway contracts and bounded background I/O for the delivery worker."""

from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor

import httpx

from cfp import Row, now

from .adapters import mail_message
from .contracts import DECLINED, Event


class GatewayError(Exception):
    """Retryable failure. Never include request headers, URLs or response text."""


def _endpoint(name: str) -> tuple[httpx.URL, str]:
    address = os.getenv(f"{name}_URL", "")
    token = os.getenv(f"{name}_TOKEN", "")
    try:
        url = httpx.URL(address)
        if (
            url.scheme != "https"
            or not url.host
            or url.userinfo
            or (url.port is not None and not 1 <= url.port <= 65535)
            or re.search(r"[?#\\\s]", address)
        ):
            raise ValueError
    except (httpx.InvalidURL, ValueError):
        raise RuntimeError(
            f"Set {name}_URL to an HTTPS endpoint without credentials, query or fragment"
        ) from None
    if not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token):
        raise RuntimeError(f"Set {name}_TOKEN to a bearer token")
    return url, token


class HTTPSProviders:
    """The delivery thread alone polls results and writes acknowledgements to PostgreSQL."""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._endpoints = {
            name: _endpoint(name.upper()) for name in ("program", "crm", "mail")
        }
        tokens = {token for _, token in self._endpoints.values()}
        if len(tokens) != len(self._endpoints) or os.getenv("JWT_SECRET") in tokens:
            raise RuntimeError(
                "Program, CRM, mail and signing credentials must be distinct"
            )
        self._client = httpx.Client(
            transport=transport,
            verify=True,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(connect=0.75, read=1.0, write=1.0, pool=0.25),
            limits=httpx.Limits(max_connections=6, max_keepalive_connections=6),
        )
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="cfp-https")
        self._jobs: dict[str, dict[str, Future[str]]] = {
            name: {} for name in self._endpoints
        }

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)
        self._client.close()

    def consume(self, consumer: str, event: Event) -> bool:
        expected = "applied"
        if consumer == "program":
            expected = "released" if event["kind"] == DECLINED else "confirmed"
        return self._submit(consumer, "event_id", event, expected) is not None

    def send_mail(self, decision: Row) -> str | None:
        return self._submit("mail", "decision_id", mail_message(decision), "sent")

    def _submit(
        self, name: str, field: str, message: Event, expected: str
    ) -> str | None:
        # Keep a slow provider from starving the other two. All unscheduled work
        # stays in the durable queues, including requests interrupted at shutdown.
        jobs = self._jobs[name]
        key = message[field]
        job = jobs.get(key)
        if job is None:
            if sum(not f.done() for f in jobs.values()) < 2:
                jobs[key] = self._pool.submit(
                    self._post, name, field, message, expected
                )
            return None
        if not job.done():
            return None
        del jobs[key]
        return job.result()

    def _post(self, name: str, field: str, message: Event, expected: str) -> str:
        url, token = self._endpoints[name]
        key = message[field]
        deadline = time.monotonic() + 3
        try:
            # Build the request explicitly to avoid carrying cookies between gateways.
            request = httpx.Request(
                "POST",
                url,
                json=message,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": key,
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
            )
            response = self._client.send(request, stream=True)
            try:
                media = response.headers.get("content-type", "").split(";")[0]
                encoding = response.headers.get("content-encoding", "identity")
                if (
                    response.status_code != 200
                    or media.strip().lower() != "application/json"
                    or encoding.lower() != "identity"
                ):
                    raise GatewayError
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > 4096 or time.monotonic() > deadline:
                        raise GatewayError
                    data.extend(chunk)
                receipt = json.loads(data.decode("utf-8"))
                if (
                    not isinstance(receipt, dict)
                    or receipt.get(field) != key
                    or receipt.get("status") != expected
                ):
                    raise GatewayError
                return now()
            finally:
                response.close()
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            httpx.StreamError,
            OSError,
            ValueError,
            RecursionError,
        ):
            raise GatewayError from None
