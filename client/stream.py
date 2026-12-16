"""The WebSocket half of the client: the company stream.

The stream is the only place where the game's real-time evidence lives, and
it is ephemeral -- the server keeps a short rolling window of packets. So
this client implements the published ingestor rules rather than improvising:

* mint a single-use ticket, connect with ``after_seq`` so the server replays
  what was missed;
* treat ``hello`` as the cursor truth (epoch, latest seq, retention window);
* on an epoch change or a cursor that went backwards, reset to zero and
  rebuild -- the server restarted, and the old cursor means nothing;
* on ``stream_lagged``, backfill over the HTTP cursor immediately;
* reconnect with capped exponential backoff, minting a fresh ticket each
  time and resuming from the last sequence number seen.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import quote

import websockets
from websockets.exceptions import ConnectionClosed

from .config import ClientConfig
from .errors import StreamError
from .http import SpaceRaceClient
from .types import HelloFrame, StreamFrame, StreamLaggedFrame

try:  # websockets >= 14 keeps the modern client in its own namespace
    from websockets.asyncio.client import connect as _ws_connect
except ImportError:  # pragma: no cover - older websockets
    from websockets.client import connect as _ws_connect  # type: ignore[no-redef]

__all__ = ["CompanyStream", "StreamEpochReset", "StreamLagged"]

# Re-exported for callers that catch them by name.
from .errors import StreamEpochReset, StreamLagged  # noqa: E402


class CompanyStream:
    """A resilient reader of ``WS /ws/company/stream``."""

    def __init__(
        self,
        client: SpaceRaceClient,
        *,
        epoch: int | None = None,
        last_seq: int = 0,
        on_hello: Callable[[HelloFrame], None] | None = None,
        on_lagged: Callable[[StreamLaggedFrame], None] | None = None,
        on_epoch_reset: Callable[[int, int], None] | None = None,
    ) -> None:
        self.client = client
        self.config: ClientConfig = client.config
        self.epoch = epoch
        self.last_seq = last_seq
        self.hello: HelloFrame | None = None
        self.retention_window_ticks: int | None = None
        self.min_available_seq = 0
        self.latest_seq = 0
        self.connected = False
        self._on_hello = on_hello
        self._on_lagged = on_lagged
        self._on_epoch_reset = on_epoch_reset

    # -- cursor bookkeeping ----------------------------------------------

    def _observe_hello(self, hello: HelloFrame) -> None:
        """Apply the published epoch/gap rules to a hello frame."""
        previous_epoch = self.epoch
        previous_seq = self.last_seq

        self.hello = hello
        self.epoch = hello.stream_epoch
        self.latest_seq = hello.latest_seq
        self.min_available_seq = hello.min_available_seq
        if hello.retention_window_ticks:
            self.retention_window_ticks = hello.retention_window_ticks

        reset_reason = ""
        if previous_epoch is not None and hello.stream_epoch != previous_epoch:
            reset_reason = "epoch changed"
        elif previous_seq and hello.latest_seq < previous_seq:
            reset_reason = "cursor went backwards"

        if reset_reason:
            self.last_seq = 0
            if self._on_epoch_reset is not None:
                self._on_epoch_reset(
                    previous_epoch if previous_epoch is not None else -1, hello.stream_epoch
                )
        elif hello.buffer_evicted_before_seq is not None:
            # Packets between our cursor and the eviction point are gone for
            # good; the caller needs a cold-recovery snapshot.
            self.last_seq = 0

        if self._on_hello is not None:
            self._on_hello(hello)

    # -- backfill ---------------------------------------------------------

    async def backfill(self) -> list[StreamFrame]:
        """Recover packets over the HTTP cursor after a lag or a gap."""
        recovered: list[StreamFrame] = []
        while True:
            page = await self.client.company_stream(after_seq=self.last_seq, limit=1000)
            for packet in page.packets:
                if packet.seq > self.last_seq:
                    self.last_seq = packet.seq
                    recovered.append(packet)
            if page.has_more and page.packets:
                continue
            break
        return recovered

    # -- connection -------------------------------------------------------

    def _ws_url(self, ticket: str, after_seq: int | None) -> str:
        query = f"ticket={quote(ticket)}"
        if after_seq is not None:
            query += f"&after_seq={after_seq}"
        return f"{self.config.ws_base_url}/ws/company/stream?{query}"

    async def _open(self, ticket: str, after_seq: int | None) -> Any:
        url = self._ws_url(ticket, after_seq)
        try:
            return await _ws_connect(
                url,
                additional_headers=self._headers(),
                ping_interval=20,
                ping_timeout=20,
                max_size=32 * 1024 * 1024,
            )
        except TypeError:  # pragma: no cover - older websockets keyword
            return await _ws_connect(
                url,
                extra_headers=self._headers(),
                ping_interval=20,
                ping_timeout=20,
                max_size=32 * 1024 * 1024,
            )

    def _headers(self) -> dict[str, str]:
        headers = {"X-Spacerace-Source": "custom"}
        token = self.config.token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    # -- main loop --------------------------------------------------------

    async def frames(self) -> AsyncIterator[StreamFrame]:
        """Yield data frames forever, reconnecting as the contract requires."""
        attempt = 0
        schedule = self.config.ws_reconnect_schedule_s

        while True:
            try:
                ticket = await self.client.mint_ws_ticket()
                connection = await self._open(ticket.ticket, self.last_seq)
            except Exception as exc:  # noqa: BLE001 - reconnect on any transport failure
                delay = schedule[min(attempt, len(schedule) - 1)]
                attempt = min(attempt + 1, len(schedule) - 1)
                await self._sleep(delay)
                if isinstance(exc, asyncio.CancelledError):
                    raise
                continue

            attempt = 0
            self.connected = True
            try:
                async for message in connection:
                    frame = self._parse(message)
                    if frame is None:
                        continue
                    if frame.kind == "hello":
                        self._observe_hello(HelloFrame.model_validate(frame.data))
                        continue
                    if frame.kind == "stream_lagged":
                        lagged = StreamLaggedFrame.model_validate(frame.data)
                        if self._on_lagged is not None:
                            self._on_lagged(lagged)
                        for recovered in await self.backfill():
                            yield recovered
                        continue
                    if frame.seq > self.last_seq:
                        self.last_seq = frame.seq
                    yield frame
            except ConnectionClosed:
                pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a broken stream must not kill the agent
                raise StreamError(f"company stream failed: {exc}") from exc
            finally:
                self.connected = False
                try:
                    await connection.close()
                except Exception:  # noqa: BLE001 - closing a dead socket is fine
                    pass

            delay = schedule[min(attempt, len(schedule) - 1)]
            attempt = min(attempt + 1, len(schedule) - 1)
            await self._sleep(delay)

    def _parse(self, message: str | bytes) -> StreamFrame | None:
        try:
            raw = json.loads(message)
        except (ValueError, TypeError):
            return None
        if not isinstance(raw, dict):
            return None
        if raw.get("kind") == "hello":
            # A hello frame has no seq/tick; wrap it so the caller can tell
            # the control frames from the data frames.
            return StreamFrame(seq=-1, tick=-1, kind="hello", data=raw)
        if raw.get("kind") == "stream_lagged":
            return StreamFrame(seq=-1, tick=-1, kind="stream_lagged", data=raw)
        if "seq" not in raw or "kind" not in raw:
            return None
        return StreamFrame.model_validate(raw)

    @staticmethod
    async def _sleep(seconds: float) -> None:
        await asyncio.sleep(seconds * (0.85 + 0.3 * random.random()))
