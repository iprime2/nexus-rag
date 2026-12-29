"""Server-Sent Events transport (W5b S6): heartbeats, headers, cleanup.

Knows nothing about queries. FastAPI's built-in SSE needs a route that only
streams; ``POST /v1/query`` answers JSON or SSE depending on ``Accept``, so it
uses FastAPI's event encoding with this response class.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing

from fastapi.sse import KEEPALIVE_COMMENT, format_sse_event
from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.types import Send

PING = KEEPALIVE_COMMENT
PING_SECONDS = 15.0


def encode_event(name: str, data: BaseModel | str) -> bytes:
    """One event; ``data`` is a model or ready JSON, so a newline can't break the framing."""
    body = data if isinstance(data, str) else data.model_dump_json()
    return format_sse_event(event=name, data_str=body)


async def with_heartbeat(
    events: AsyncGenerator[bytes], interval: float = PING_SECONDS
) -> AsyncGenerator[bytes]:
    """Pass ``events`` on, and a ``: ping`` after every ``interval`` of silence.

    The source runs in its own task. ``wait_for(anext(events), interval)``
    would look simpler, but its timeout *cancels* the source: the first ping
    would kill the model call. The queue holds one event, so a slow client
    slows the source down instead of filling memory.
    """
    queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue(maxsize=1)

    async def produce() -> None:
        end: Exception | None = None
        try:
            async with aclosing(events):
                async for event in events:
                    await queue.put(event)
        except Exception as error:  # handed to the reader, which raises it
            end = error
        await queue.put(end)

    producer = asyncio.create_task(produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), interval)
            except TimeoutError:
                yield PING
                continue
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        # Not awaited: this also runs while the request is being cancelled,
        # when any await here would be cancelled too. The producer unwinds in
        # its own task and closes the provider's HTTP stream.
        producer.cancel()


class EventStreamResponse(StreamingResponse):
    """Streams events with heartbeats, and stops the source when the client leaves."""

    media_type = "text/event-stream"

    def __init__(self, events: AsyncGenerator[bytes]) -> None:
        self._stream = with_heartbeat(events)
        super().__init__(
            self._stream,
            # Without these a proxy may cache the answer or hold it until the end.
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def stream_response(self, send: Send) -> None:
        # Starlette doesn't close the generator when sending fails or the
        # request is cancelled; left to the garbage collector, the model call
        # would go on (and be paid for) with nobody reading.
        async with aclosing(self._stream):
            await super().stream_response(send)
