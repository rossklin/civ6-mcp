"""Tests for the tuner client's timed receive.

The drain timeouts in GameConnection are a few milliseconds, so a timeout can
land while a message is partly received. The receive must never consume a
header and then give up on the body, which would misalign every later read.
"""

import asyncio
import struct

import pytest

from civ_mcp import tuner_client


def _frame(payload: str, tag: int = 1) -> bytes:
    data = payload.encode("utf-8") + b"\x00"
    return struct.pack(tuner_client.HEADER_FMT, len(data), tag) + data


def test_timeout_with_nothing_buffered_returns_none():
    async def run():
        reader = asyncio.StreamReader()
        return await tuner_client.recv_message_timeout(reader, timeout=0.01)

    assert asyncio.run(run()) is None


def test_timeout_with_partial_header_consumes_nothing():
    async def run():
        reader = asyncio.StreamReader()
        frame = _frame("hello")
        reader.feed_data(frame[:3])
        first = await tuner_client.recv_message_timeout(reader, timeout=0.01)
        reader.feed_data(frame[3:])
        second = await tuner_client.recv_message_timeout(reader, timeout=0.01)
        return first, second

    first, second = asyncio.run(run())
    assert first is None
    assert second == tuner_client.Message(tag=1, payload="hello")


def test_body_arriving_after_the_timeout_is_still_read():
    """Header buffered, body late: the message is returned whole and the
    next message is still aligned."""

    async def run():
        reader = asyncio.StreamReader()
        frame = _frame("late body")
        reader.feed_data(frame[: tuner_client.HEADER_SIZE])

        async def feed_rest():
            await asyncio.sleep(0.05)
            reader.feed_data(frame[tuner_client.HEADER_SIZE :])
            reader.feed_data(_frame("next"))

        feeder = asyncio.create_task(feed_rest())
        first = await tuner_client.recv_message_timeout(reader, timeout=0.01)
        second = await tuner_client.recv_message_timeout(reader, timeout=0.01)
        await feeder
        return first, second

    first, second = asyncio.run(run())
    assert first == tuner_client.Message(tag=1, payload="late body")
    assert second == tuner_client.Message(tag=1, payload="next")


def test_missing_body_raises_connection_error(monkeypatch):
    monkeypatch.setattr(tuner_client, "BODY_TIMEOUT", 0.02)

    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(_frame("never completes")[: tuner_client.HEADER_SIZE])
        await tuner_client.recv_message_timeout(reader, timeout=0.01)

    with pytest.raises(ConnectionError):
        asyncio.run(run())


def test_drain_returns_all_buffered_messages():
    async def run():
        reader = asyncio.StreamReader()
        reader.feed_data(_frame("one") + _frame("two"))
        return await tuner_client.drain_messages(reader, timeout=0.01)

    messages = asyncio.run(run())
    assert [m.payload for m in messages] == ["one", "two"]
