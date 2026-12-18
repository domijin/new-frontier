"""Participant stream recovery, using synthetic wire frames and credentials."""

from __future__ import annotations

import json
from contextlib import aclosing
from types import SimpleNamespace

import pytest

from client.config import ClientConfig
from client.errors import StreamError
from client.stream import CompanyStream
from client.types import StreamPage


def packet(seq: int, kind: str = "telemetry_pulse") -> dict:
    return {"seq": seq, "tick": seq, "kind": kind, "data": {"ok": True}}


def hello(*, epoch: int, latest: int, floor: int = 1, company: str = "synthetic-company") -> dict:
    return {
        "kind": "hello", "company_id": company, "current_tick": latest,
        "stream_epoch": epoch, "latest_seq": latest, "min_available_seq": floor,
        "buffer_evicted_before_seq": floor - 1 if floor > 1 else None,
        "retention_window_ticks": 32,
    }


def page(*packets, epoch: int = 1, latest: int = 6, floor: int = 1, more: bool = False) -> StreamPage:
    return StreamPage(
        company_id="synthetic-company", stream_epoch=epoch, latest_seq=latest,
        min_available_seq=floor, has_more=more, packets=packets,
    )


class ScriptedClient:
    config = ClientConfig(base_url="http://127.0.0.1:18081", token="synthetic-token")

    def __init__(self, pages=()):
        self.pages = iter(pages)
        self.requested = []
        self.tickets = 0

    async def mint_ws_ticket(self):
        self.tickets += 1
        return SimpleNamespace(ticket=f"ticket-{self.tickets}")

    async def company_stream(self, *, after_seq, limit):
        assert limit == 1000
        self.requested.append(after_seq)
        result = next(self.pages)
        if isinstance(result, Exception):
            raise result
        return result


class ScriptedSocket:
    def __init__(self, frames):
        self.messages = iter(json.dumps(frame) for frame in frames)
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self.messages)
        except StopIteration:
            raise StopAsyncIteration from None

    async def close(self):
        self.closed = True


def connect_script(monkeypatch, stream, *frame_batches):
    sockets = [ScriptedSocket(frames) for frames in frame_batches]
    requests = []

    async def op(ticket, after_seq):
        if len(requests) >= len(sockets):
            pytest.fail("unexpected reconnect")
        socket = sockets[len(requests)]
        requests.append((ticket, after_seq))
        return socket

    async def no_delay(_seconds):
        pass

    monkeypatch.setattr(stream, "_open", op)
    monkeypatch.setattr(stream, "_sleep", no_delay)
    return requests, sockets


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["flat", "nested", "both"])
async def test_expired_cursor_recovers_once_and_keeps_the_following_live_packet(monkeypatch, shape):
    first, receipt, live = packet(5), packet(6, "action_receipt"), packet(7)
    client = ScriptedClient([page(first, receipt, floor=5)])
    notices = []
    stream = CompanyStream(client, epoch=1, last_seq=2, on_lagged=notices.append)
    lag = {"kind": "stream_lagged"}
    if shape in {"flat", "both"}:
        lag.update(skipped=2, min_available_seq=5, latest_seq=6)
    if shape in {"nested", "both"}:
        lag["data"] = {"after_seq": 2, "min_available_seq": 5, "latest_seq": 6}

    requested, sockets = connect_script(monkeypatch, stream, [hello(epoch=1, latest=6, floor=5), lag, first, receipt, live])
    async with aclosing(stream.frames()) as frames:
        seen = [(await anext(frames)).model_dump() for _ in range(3)]
    assert seen == [first, receipt, live]
    assert [(n.skipped, n.min_available_seq, n.latest_seq) for n in notices] == [(2, 5, 6)]
    assert client.requested == [2]
    assert requested == [("ticket-1", 2)] and sockets[0].closed
    assert stream.last_seq == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", [4, 5])
async def test_historical_eviction_keeps_a_recoverable_cursor(monkeypatch, cursor):
    client = ScriptedClient()
    resets, notices = [], []
    stream = CompanyStream(client, epoch=1, last_seq=cursor,
                           on_epoch_reset=lambda *epochs: resets.append(epochs), on_lagged=notices.append)
    requested, _ = connect_script(monkeypatch, stream, [hello(epoch=1, latest=6, floor=5), packet(cursor + 1)])
    async with aclosing(stream.frames()) as frames:
        assert (await anext(frames)).seq == cursor + 1
    assert requested == [("ticket-1", cursor)]
    assert client.requested == resets == notices == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("current_epoch", "latest"), [(2, 10), (1, 3)])
async def test_epoch_change_or_rollback_reopens_with_a_fresh_ticket(monkeypatch, current_epoch, latest):
    client = ScriptedClient()
    resets = []
    stream = CompanyStream(client, epoch=1, last_seq=7, on_epoch_reset=lambda *pair: resets.append(pair))
    reset_hello = hello(epoch=current_epoch, latest=latest)
    requests, sockets = connect_script(
        monkeypatch, stream, [reset_hello, packet(latest + 1)], [reset_hello, packet(1), packet(2)]
    )
    async with aclosing(stream.frames()) as frames:
        assert [(await anext(frames)).seq for _ in range(2)] == [1, 2]
    assert requests == [("ticket-1", 7), ("ticket-2", 0)] and all(s.closed for s in sockets)
    assert resets == [(1, current_epoch)]
    assert (stream.epoch, stream.last_seq) == (current_epoch, 2)


@pytest.mark.asyncio
async def test_closing_stream_during_recovery_preserves_the_last_delivered_cursor(monkeypatch):
    client = ScriptedClient([page(packet(5), packet(6), floor=5, more=True)])
    stream = CompanyStream(client, epoch=1, last_seq=2)
    lag = {"kind": "stream_lagged", "skipped": 2, "min_available_seq": 5}
    resumed = hello(epoch=1, latest=6, floor=5)
    requests, _ = connect_script(monkeypatch, stream, [resumed, lag], [resumed, packet(6)])
    async with aclosing(stream.frames()) as frames:
        assert (await anext(frames)).seq == 5
    assert stream.last_seq == 5 and client.requested == [2]
    async with aclosing(stream.frames()) as frames:
        assert (await anext(frames)).seq == 6
    assert requests == [("ticket-1", 2), ("ticket-2", 5)]


@pytest.mark.asyncio
async def test_forward_gap_in_open_socket_recovers_before_delivering_new_packets(monkeypatch):
    client = ScriptedClient([page(packet(3), packet(4), latest=4)])
    stream = CompanyStream(client, epoch=1, last_seq=2)
    connect_script(monkeypatch, stream, [hello(epoch=1, latest=2), packet(4), packet(5)])
    async with aclosing(stream.frames()) as frames:
        assert [(await anext(frames)).seq for _ in range(3)] == [3, 4, 5]
    assert client.requested == [2]


@pytest.mark.asyncio
async def test_http_pages_restart_on_epoch_change_and_discard_old_batch():
    client = ScriptedClient([
        page(packet(3), packet(4), more=True),
        page(packet(5), epoch=2),
        page(packet(1), packet(2), epoch=2),
    ])
    resets = []
    stream = CompanyStream(client, epoch=1, last_seq=2, on_epoch_reset=lambda *pair: resets.append(pair))
    assert [packet.seq for packet in await stream.backfill()] == [1, 2]
    assert client.requested == [2, 4, 0]
    assert (stream.epoch, stream.last_seq, resets) == (2, 2, [(1, 2)])


@pytest.mark.asyncio
async def test_http_page_epoch_change_discards_queued_frames_from_the_old_socket(monkeypatch):
    client = ScriptedClient([page(packet(3), epoch=2, latest=3), page(packet(1), epoch=2, latest=1)])
    stream = CompanyStream(client, epoch=1, last_seq=2)
    requests, _ = connect_script(
        monkeypatch, stream,
        [hello(epoch=1, latest=3), {"kind": "stream_lagged"}, packet(9)],
        [hello(epoch=2, latest=2), packet(2)],
    )
    async with aclosing(stream.frames()) as frames:
        assert [(await anext(frames)).seq for _ in range(2)] == [1, 2]
    assert client.requested == [2, 0]
    assert requests == [("ticket-1", 2), ("ticket-2", 1)]


@pytest.mark.asyncio
@pytest.mark.parametrize("last_page", [OSError("transport ended"), page(packet(3), more=True)])
async def test_failed_or_stalled_batch_keeps_cursor_for_undelivered_packets(last_page):
    client = ScriptedClient([page(packet(3), more=True), last_page])
    stream = CompanyStream(client, epoch=1, last_seq=2)
    with pytest.raises((OSError, StreamError)):
        await stream.backfill()
    assert stream.last_seq == 2
    assert client.requested == [2, 3]


@pytest.mark.asyncio
async def test_standalone_http_backfill_reports_expiry_and_skips_overlapping_pages():
    client = ScriptedClient([page(packet(5), more=True, floor=5), page(packet(5), packet(6), floor=5)])
    notices = []
    stream = CompanyStream(client, epoch=1, last_seq=2, on_lagged=notices.append)
    assert [(packet.seq) for packet in await stream.backfill()] == [5, 6]
    assert len(notices) == 1 and notices[0].skipped == 2


@pytest.mark.asyncio
async def test_http_rollback_restarts_cursor_and_unknown_window_fields_do_not_reset():
    client = ScriptedClient([
        page(epoch=1, latest=2),
        StreamPage(packets=[packet(1), packet(2)]),
    ])
    stream = CompanyStream(client, epoch=1, last_seq=5)
    assert [packet.seq for packet in await stream.backfill()] == [1, 2]
    assert client.requested == [5, 0]
    assert (stream.epoch, stream.last_seq) == (1, 2)


def test_conflicting_flat_and_legacy_lag_fields_are_rejected():
    stream = CompanyStream(ScriptedClient())
    with pytest.raises(StreamError, match="conflicting"):
        stream._parse(json.dumps({
            "kind": "stream_lagged", "latest_seq": 9, "data": {"latest_seq": 8},
        }))


@pytest.mark.asyncio
async def test_backfill_rejects_a_page_for_another_company(monkeypatch):
    page_for_other = StreamPage(
        company_id="synthetic-rival", stream_epoch=1, latest_seq=6, min_available_seq=5,
        packets=[packet(5), packet(6)],
    )
    client = ScriptedClient([page_for_other])
    stream = CompanyStream(client, epoch=1, last_seq=2)
    connect_script(monkeypatch, stream, [hello(epoch=1, latest=6), {"kind": "stream_lagged"}])
    async with aclosing(stream.frames()) as frames:
        with pytest.raises(StreamError, match="changed company"):
            await anext(frames)
    assert stream.last_seq == 2


@pytest.mark.asyncio
async def test_empty_new_epoch_discards_the_incomplete_old_http_batch():
    client = ScriptedClient([
        page(packet(3), more=True),
        page(epoch=2, latest=0),
        page(epoch=2, latest=0),
    ])
    stream = CompanyStream(client, epoch=1, last_seq=2)
    assert await stream.backfill() == []
    assert (stream.epoch, stream.last_seq) == (2, 0)
    assert client.requested == [2, 3, 0]
