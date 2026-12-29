"""Helpers: fake HTTP transports that answer like the providers' streaming APIs."""

import json
from collections.abc import Callable

import httpx2 as httpx  # the HTTP client both SDKs run on


def sse(*events: dict[str, object], named: bool = False, done: bool = False) -> httpx.Response:
    lines: list[str] = []
    for event in events:
        if named:
            lines.append(f"event: {event['type']}")
        lines.append(f"data: {json.dumps(event)}")
        lines.append("")
    if done:
        lines += ["data: [DONE]", ""]
    body = "\n".join(lines) + "\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def recording(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return httpx.MockTransport(record), seen
