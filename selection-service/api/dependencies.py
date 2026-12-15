"""HTTP injection of runtime resources and current user."""

from typing import Annotated

from fastapi import Depends, Header, Request

from application.runtime import Runtime
from cfp import Principal


def runtime(request: Request) -> Runtime:
    context: Runtime = request.app.state.runtime
    return context


Ctx = Annotated[Runtime, Depends(runtime)]


def current_principal(
    ctx: Ctx,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=128)] = None,
) -> Principal:
    user = ctx.access.authenticate(authorization, request.state.request_id)
    user.key = idempotency_key
    user.route = (request.method, request.url.path)
    return user


Identity = Annotated[Principal, Depends(current_principal)]
