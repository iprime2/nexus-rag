"""The SSE transport (W5b S6): heartbeats and cleanup, without a query."""

import asyncio
from collections.abc import AsyncGenerator, MutableMapping
from typing import Any

import pytest

from app.api.sse import PING, EventStreamResponse, with_heartbeat


class Source:
    """Yields the given bytes, sleeping first where the item is a number."""

    def __init__(self, *items: bytes | float | Exception) -> None:
        self.items = items
        self.closed = False

    async def events(self) -> AsyncGenerator[bytes]:
        try:
            for item in self.items:
                if isinstance(item, bytes):
                    yield item
                elif isinstance(item, Exception):
                    raise item
                else:
                    await asyncio.sleep(item)
        finally:
            self.closed = True


async def test_silence_is_filled_with_pings_and_the_source_is_not_restarted() -> None:
    source = Source(b"a", 0.12, b"b")

    out = [chunk async for chunk in with_heartbeat(source.events(), interval=0.05)]

    # The slow step survives the pings: waiting must not cancel it.
    assert [chunk for chunk in out if chunk != PING] == [b"a", b"b"]
    assert out.count(PING) == 2
    assert source.closed


async def test_a_fast_source_gets_no_pings() -> None:
    out = [c async for c in with_heartbeat(Source(b"a", b"b").events(), interval=5)]
    assert out == [b"a", b"b"]


async def test_an_unexpected_error_ends_the_stream_instead_of_pinging_forever() -> None:
    stream = with_heartbeat(Source(b"a", RuntimeError("bug")).events(), interval=0.05)
    assert await anext(stream) == b"a"
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(anext(stream), 1)


@pytest.mark.parametrize("items", [(b"a", 60.0), (b"a", b"b", b"c", b"d")])
async def test_closing_it_stops_the_source(items: tuple[bytes | float, ...]) -> None:
    # Waiting on the model, or waiting on a slow client: both must stop.
    source = Source(*items)
    stream = with_heartbeat(source.events(), interval=5)
    assert await anext(stream) == b"a"
    await asyncio.sleep(0)

    await stream.aclose()

    await asyncio.sleep(0.01)
    assert source.closed


async def test_a_client_that_leaves_during_a_blocked_send_stops_the_source() -> None:
    """The generator is paused at ``yield`` then, so cancelling alone can't reach it."""
    source = Source(b"a", b"b", b"c", b"d")
    response = EventStreamResponse(source.events())  # kept: garbage collection must not help
    sending = asyncio.Event()

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.body":
            sending.set()
            await asyncio.Event().wait()  # the client has stopped reading

    async def receive() -> MutableMapping[str, Any]:
        await sending.wait()
        return {"type": "http.disconnect"}

    async with asyncio.timeout(1):
        await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)

    await asyncio.sleep(0.01)
    assert source.closed
