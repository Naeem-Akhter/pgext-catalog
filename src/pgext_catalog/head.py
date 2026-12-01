"""Answer HEAD for every GET route (RFC 9110 9.3.2: a server SHOULD support HEAD).

FastAPI routes only list the methods they declare, so HEAD would be 405. Uptime monitors,
link checkers and caches send HEAD. This runs the request as a GET and drops the body, so
the status and headers (Content-Length, ETag, RateLimit-*) are exactly those of the GET.
"""

from starlette.types import ASGIApp, Message, Receive, Scope, Send


class HeadAsGetMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await self.app(scope, receive, send)
            return

        scope["method"] = "GET"

        async def send_without_body(message: Message) -> None:
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await self.app(scope, receive, send_without_body)
