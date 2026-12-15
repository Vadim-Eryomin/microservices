from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse

from .database import Store
from .http import configure_http
from .routes import accounts, directory, groups, internal, memberships, requests
from .settings import Settings


def docs() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url="openapi.json",
        swagger_favicon_url="data:,",
        title="Conference Identity API",
    )


def create_app(settings: Settings) -> FastAPI:
    storage = Store(settings.dsn, settings.epoch_path, settings.jwt_secret)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            storage.initialize()
            yield
        finally:
            storage.close()

    app = FastAPI(
        title="Секция · аккаунты и доступ",
        version="3.0.0",
        servers=[{"url": "."}],
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = storage
    configure_http(app)
    app.add_api_route("/docs", docs, methods=["GET"], include_in_schema=False)
    for router in (
        accounts.router,
        groups.router,
        memberships.router,
        requests.router,
        directory.router,
        internal.router,
    ):
        app.include_router(router)
    return app
