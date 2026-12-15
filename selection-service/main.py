"""Selection ASGI entry point. All business endpoints live in routers."""

import os

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse

from api import internal, notifications, participation, proposals, reviews, rounds
from api.http import configure
from application.runtime import Runtime, lifespan


def docs() -> HTMLResponse:
    return get_swagger_ui_html(
        openapi_url="openapi.json", swagger_favicon_url="data:,", title="Секция · API"
    )


def create_app(runtime: Runtime | None = None) -> FastAPI:
    app = FastAPI(
        title="Секция · отбор докладов",
        version="3.0.0",
        docs_url=None,
        redoc_url=None,
        servers=[{"url": "."}],
        lifespan=lifespan,
    )
    if runtime:
        app.state.runtime = runtime
    configure(app)
    app.add_api_route("/docs", docs, methods=["GET"], include_in_schema=False)
    for router in (
        rounds.router,
        proposals.router,
        reviews.router,
        participation.router,
        notifications.router,
        internal.router,
    ):
        app.include_router(router)
    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "8000")))
