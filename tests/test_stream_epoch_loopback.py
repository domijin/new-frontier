"""Exercise a real ticket and WebSocket handshake across a server epoch change."""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

import pytest

from client.config import ClientConfig
from client.http import SpaceRaceClient
from client.stream import CompanyStream


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored_epoch", "server_epoch"), [(1, 2), (2, 2)])
async def test_reset_requires_a_fresh_ticket_and_replays_the_lower_sequence(
    monkeypatch, stored_epoch, server_epoch,
):
    websocket_server = pytest.importorskip("websockets.asyncio.server")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    requests, tickets, resets = [], [], []

    async def http(connection, request):
        if request.path != "/v1/company/ws-ticket":
            return None
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        ticket = f"ticket-{len(tickets) + 1}"
        tickets.append(ticket)
        return connection.respond(HTTPStatus.OK, json.dumps({"ticket": ticket}))

    async def socket(connection):
        query = parse_qs(urlsplit(connection.request.path).query)
        requests.append((query["ticket"][0], int(query["after_seq"][0])))
        await connection.send(json.dumps({
            "kind": "hello", "company_id": "synthetic-company", "current_tick": 3,
            "stream_epoch": server_epoch, "latest_seq": 3, "min_available_seq": 1,
        }))
        for seq in range(requests[-1][1] + 1, 4):
            await connection.send(json.dumps({"kind": "telemetry_pulse", "seq": seq, "tick": seq, "data": {}}))
        await connection.wait_closed()

    async with websocket_server.serve(socket, "127.0.0.1", 0, process_request=http) as server:
        port = server.sockets[0].getsockname()[1]
        config = ClientConfig(
            base_url=f"http://127.0.0.1:{port}", token="synthetic-token", ws_reconnect_schedule_s=(0,),
        )
        async with SpaceRaceClient(config) as client, asyncio.timeout(3):
            stream = CompanyStream(client, epoch=stored_epoch, last_seq=7,
                                   on_epoch_reset=lambda *pair: resets.append(pair))
            async with aclosing(stream.frames()) as frames:
                assert [(await anext(frames)).seq for _ in range(3)] == [1, 2, 3]
        assert resets == [(stored_epoch, server_epoch)]
        assert requests == [("ticket-1", 7), ("ticket-2", 0)]
        assert (stream.epoch, stream.last_seq) == (server_epoch, 3)
