"""Refuses request bodies over `max_request_bytes`, whether or not the client says how long they are.

`Content-Length` is checked before anything is read. A body sent in chunks has no such header, so
its bytes are counted as they arrive and reading stops at the limit; otherwise anyone who can
reach the API could make it buffer a body of any size, before any key is checked.
"""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agentrel_api.core.config import get_settings
from agentrel_api.core.errors import error_response


class _TooLarge(Exception):  # noqa: N818 - a signal to the middleware, not an error of the app
    pass


class BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = get_settings().max_request_bytes
        size, exceeded, started = 0, False, False

        async def refuse() -> None:
            await error_response(413, "payload_too_large", "request body too large")(scope, receive, send)

        length = dict(scope["headers"]).get(b"content-length", b"0")
        if length.isdigit() and int(length) > limit:
            await refuse()
            return

        async def counted() -> Message:
            nonlocal size, exceeded
            message = await receive()
            size += len(message.get("body", b""))
            if size > limit:
                exceeded = True
                raise _TooLarge
            return message

        async def guarded(message: Message) -> None:
            # the app may turn the interrupted read into an answer of its own (a 400): drop it
            nonlocal started
            if exceeded and not started:
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counted, guarded)
        except Exception:
            if not exceeded:
                raise
        if exceeded and not started:
            await refuse()
