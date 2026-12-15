"""Resources are scoped to one running FastAPI instance."""

import json
import logging
import threading
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from delivery import Delivery

from .access import AccessGateway
from .catalog import Catalog
from .storage import Shards, tick_if_due

log = logging.getLogger("uvicorn.error")


class Runtime:
    def __init__(self) -> None:
        self.catalog = Catalog()
        self.access = AccessGateway()
        self.shards = Shards()
        self.wake = threading.Event()
        self.metrics: Counter[str] = Counter()

    def close(self) -> None:
        self.access.client.close()
        self.shards.close()

    def deadlines(self) -> None:
        for service in self.shards.services:
            tick_if_due(service)

    def background(
        self,
        stop: threading.Event,
        action: Callable[[], object],
        signal: threading.Event,
        interval: float,
    ) -> None:
        while not stop.is_set():
            try:
                action()
            except Exception as error:
                log.error(
                    json.dumps(
                        {"worker": action.__name__, "exception": type(error).__name__}
                    )
                )
                self.metrics["worker_errors"] += 1
            signal.wait(interval)
            if signal is not stop:
                signal.clear()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    context: Runtime = getattr(app.state, "runtime", None) or Runtime()
    app.state.runtime = context
    stop = threading.Event()
    delivery = Delivery(context.shards.services)
    workers = [
        threading.Thread(
            daemon=True, target=context.background, args=(stop, fn, signal, interval)
        )
        for fn, signal, interval in (
            (context.deadlines, stop, 5),
            (delivery.run_once, context.wake, 0.35),
        )
    ]
    for worker in workers:
        worker.start()
    try:
        yield
    finally:
        stop.set()
        context.wake.set()
        for worker in workers:
            worker.join(timeout=12)
        if not workers[-1].is_alive():
            delivery.close()
        if not any(w.is_alive() for w in workers):
            context.close()
        del app.state.runtime
