"""Map technical failures to a safe client message and log a request ID for operators."""

import json
import logging
import time
import uuid

import psycopg
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint

from .database import InvalidationError
from .routes.internal import http_counts

logger = logging.getLogger("uvicorn.error")


async def unavailable(request: Request, error: Exception) -> JSONResponse:
    logger.error(
        json.dumps(
            {
                "request_id": request.state.request_id,
                "failure_type": type(error).__name__,
            }
        )
    )
    return JSONResponse(
        {"detail": "Сервис временно недоступен. Повторите попытку позже."}, 503
    )


async def validation_error(request: Request, error: Exception) -> JSONResponse:
    labels = {
        "email": "Проверьте адрес электронной почты",
        "password": "Проверьте длину пароля",
        "display_name": "Укажите имя",
        "bootstrap_token": "Проверьте ключ первого запуска",
        "group_name": "Укажите уникальный код группы латиницей от 3 символов",
        "permissions": "Выберите права группы",
    }
    location = (
        error.errors()[0]["loc"] if isinstance(error, RequestValidationError) else ()
    )
    field = str(location[-1]) if location else ""
    return JSONResponse(
        {"detail": labels.get(field, "Проверьте заполнение полей")}, 422
    )


async def request_context(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    supplied = request.headers.get("X-Request-ID", "")
    request_id = (
        supplied
        if len(supplied) == 32 and all(c in "0123456789abcdef" for c in supplied)
        else uuid.uuid4().hex
    )
    request.state.request_id = request_id
    start = time.monotonic()
    response = await call_next(request)
    http_counts[response.status_code] += 1
    response.headers["X-Request-ID"] = request_id
    response.headers["Cache-Control"] = "no-store"
    route = request.scope.get("route")
    logger.info(
        json.dumps(
            {
                "request_id": request_id,
                "endpoint": route.path if route else "unknown",
                "status": response.status_code,
                "ms": round((time.monotonic() - start) * 1000),
            }
        )
    )
    return response


def configure_http(app: FastAPI) -> None:
    app.add_exception_handler(psycopg.Error, unavailable)
    app.add_exception_handler(InvalidationError, unavailable)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.middleware("http")(request_context)
