"""Sanitize failures and attach a correlation ID to each request."""

import json
import logging
import time
import uuid

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import RequestResponseEndpoint

from cfp import DomainError

log = logging.getLogger("uvicorn.error")


def configure(app: FastAPI) -> None:
    app.middleware("http")(request_context)
    app.exception_handler(DomainError)(domain_error)
    app.exception_handler(psycopg.Error)(db_error)
    app.exception_handler(RequestValidationError)(invalid)


async def request_context(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    supplied = request.headers.get("X-Request-ID", "")
    request.state.request_id = (
        supplied
        if len(supplied) == 32 and all(c in "0123456789abcdef" for c in supplied)
        else uuid.uuid4().hex
    )
    start = time.monotonic()
    response = await call_next(request)
    route = request.scope.get("route")
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    request.app.state.runtime.metrics["http_" + str(response.status_code)] += 1
    log.info(
        json.dumps(
            {
                "request_id": request.state.request_id,
                "endpoint": route.path if route else "unknown",
                "status": response.status_code,
                "ms": round((time.monotonic() - start) * 1000),
            }
        )
    )
    return response


async def domain_error(request: Request, error: DomainError) -> JSONResponse:
    return JSONResponse({"detail": error.message}, error.status)


async def db_error(request: Request, error: psycopg.Error) -> JSONResponse:
    log.error(
        json.dumps(
            {"request_id": request.state.request_id, "db_error": type(error).__name__}
        )
    )
    return JSONResponse({"detail": "Сервис временно недоступен. Повторите позже."}, 503)


async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        {
            "detail": "Проверьте обязательные поля, типы и допустимые значения.",
            "fields": [list(item["loc"][1:]) for item in error.errors()],
        },
        422,
    )
