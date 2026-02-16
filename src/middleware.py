"""ASGI middleware that computes total server time and framework overhead.

Framework overhead = Total server time - (DB + Serialize + Encode)
This captures: FastAPI routing, dependency injection, middleware chain,
Starlette request/response handling, ASGI protocol overhead.
"""

import time

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class TimingMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start = time.perf_counter()

        async def send_with_timing(message: Message) -> None:
            if message["type"] == "http.response.start":
                total_ms = (time.perf_counter() - start) * 1000.0
                headers = MutableHeaders(scope=message)

                db_total = float(headers.get("X-DB-Total", "0"))
                serialize = float(headers.get("X-Serialize", "0"))
                encode = float(headers.get("X-Encode", "0"))

                framework_ms = max(0.0, total_ms - db_total - serialize - encode)

                headers.append("X-Total-Server", f"{total_ms:.3f}")
                headers.append("X-Framework", f"{framework_ms:.3f}")

            await send(message)

        await self.app(scope, receive, send_with_timing)
