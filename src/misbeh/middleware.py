"""Request ids and a body size limit."""

import re
import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import TooLarge

MAX_BODY_BYTES = 32 * 1024
TOO_LARGE = "This request is too large."
SAFE_REQUEST_ID = re.compile(r"[\w-]{1,64}", re.ASCII)


class RequestGuard:
    """Puts one id on every log line and response, and refuses large bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        sent = Headers(scope=scope).get("x-request-id", "")
        request_id = sent if SAFE_REQUEST_ID.fullmatch(sent) else uuid.uuid4().hex
        size = 0
        declared = Headers(scope=scope).get("content-length", "0")
        too_large = declared.isdecimal() and int(declared) > MAX_BODY_BYTES

        async def receive_limited() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > MAX_BODY_BYTES:  # the declared size was missing or wrong
                raise TooLarge(TOO_LARGE)
            return message

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["x-request-id"] = request_id
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            if too_large:
                body = {"code": TooLarge.code, "detail": TOO_LARGE}
                response = JSONResponse(body, status_code=TooLarge.status)
                await response(scope, receive, send_with_id)
            else:
                await self.app(scope, receive_limited, send_with_id)
