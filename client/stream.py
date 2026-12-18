"""The WebSocket half of the client: the company stream.

The stream is the only place where the game's real-time evidence lives, and
it is ephemeral -- the server keeps a short rolling window of packets. So
this client implements the published ingestor rules rather than improvising:

* mint a single-use ticket, connect with ``after_seq`` so the server replays
  what was missed;
* treat ``hello`` as the cursor truth (epoch, latest seq, retention window);
* on an epoch change or a cursor that went backwards, reset to zero and
  reopen with a fresh ticket and cursor;
* backfill over HTTP on lag or a forward gap, delivering each epoch/sequence once;
* reconnect with capped exponential backoff, minting a fresh ticket each
  time and resuming from the last sequence number seen.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from typing import Any
from urllib.parse import quote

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
    """A resilient reader of ``WS /ws/company/stream`` with one active consumer."""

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
        self._company_id: str | None = None
        self._generation = 0

    # -- cursor bookkeeping ----------------------------------------------

    def _check_company(self, company_id: str | None) -> None:
        if company_id is None:
            return
        if self._company_id is not None and company_id != self._company_id:
            raise StreamError("company stream changed company")
        self._company_id = company_id

    def _observe_window(self, epoch: int | None, latest: int | None, floor: int | None) -> bool:
        previous = self.epoch
        changed_epoch = epoch is not None and previous is not None and epoch != previous
        rolled_back = latest is not None and latest < self.last_seq
        if epoch is not None:
            self.epoch = epoch
        if latest is not None:
            self.latest_seq = latest
        if floor is not None:
            self.min_available_seq = floor
        if changed_epoch or rolled_back:
            self.last_seq = 0
            self._generation += 1
            if self._on_epoch_reset is not None:
                self._on_epoch_reset(
                    previous if previous is not None else -1,
                    self.epoch if self.epoch is not None else -1,
                )
            return True
        return False

    def _observe_hello(self, hello: HelloFrame) -> bool:
        """Return whether the old request cursor needs a fresh connection."""
        self._check_company(hello.company_id)
        self.hello = hello
        if hello.retention_window_ticks is not None:
            self.retention_window_ticks = hello.retention_window_ticks
        reset = self._observe_window(hello.stream_epoch, hello.latest_seq, hello.min_available_seq)
        if self._on_hello is not None:
            self._on_hello(hello)
        return reset

    # -- backfill ---------------------------------------------------------

    async def _backfill_frames(self, *, notified_floor: int = 0) -> AsyncIterator[StreamFrame]:
        while True:
            after = self.last_seq
            page = await self.client.company_stream(after_seq=after, limit=1000)
            self._check_company(page.company_id)
            fields = page.model_fields_set
            if self._observe_window(
                page.stream_epoch if "stream_epoch" in fields else None,
                page.latest_seq if "latest_seq" in fields else None,
                page.min_available_seq if "min_available_seq" in fields else None,
            ):
                # This page was requested with the old cursor. Restart without it.
                self.hello = None
                notified_floor = 0
                continue
            if page.retention_window_ticks is not None:
                self.retention_window_ticks = page.retention_window_ticks

            floor = page.min_available_seq
            if after > 0 and floor > max(after + 1, notified_floor):
                if self._on_lagged is not None:
                    self._on_lagged(StreamLaggedFrame(
                        skipped=floor - after - 1,
                        latest_seq=page.latest_seq,
                        min_available_seq=floor,
                        hint="Packets before the retention floor are unavailable.",
                    ))
                notified_floor = floor
            for packet in page.packets:
                if packet.seq <= self.last_seq:
                    continue
                if packet.seq != max(self.last_seq + 1, floor):
                    raise StreamError("noncontiguous HTTP stream recovery")
                self.last_seq = packet.seq
                yield packet
            if not page.has_more:
                return
            if self.last_seq == after:
                raise StreamError("HTTP stream pagination made no progress")

    async def backfill(self) -> list[StreamFrame]:
        """Recover a batch from the latest epoch and keep its cursor on success."""
        start = self.last_seq
        original_generation = generation = self._generation
        recovered: list[StreamFrame] = []
        try:
            async for packet in self._backfill_frames():
                if generation != self._generation:
                    recovered.clear()
                    generation = self._generation
                recovered.append(packet)
        except BaseException:
            # Nobody has received this batch, including when the request was cancelled.
            self.last_seq = start if original_generation == self._generation else 0
            raise
        return recovered if generation == self._generation else []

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
                        if self._observe_hello(HelloFrame.model_validate(frame.data)):
                            break
                        continue
                    is_lag_notice = frame.kind == "stream_lagged"
                    if is_lag_notice or frame.seq > self.last_seq + 1:
                        notified_floor = 0
                        if is_lag_notice:
                            lagged = StreamLaggedFrame.model_validate(frame.data)
                            notified_floor = lagged.min_available_seq
                            if self._on_lagged is not None:
                                self._on_lagged(lagged)
                        generation = self._generation
                        async with aclosing(self._backfill_frames(notified_floor=notified_floor)) as recovery:
                            async for recovered in recovery:
                                yield recovered
                        if generation != self._generation or frame.seq > self.last_seq + 1:
                            break
                        if is_lag_notice:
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
            legacy = raw.get("data")
            if isinstance(legacy, dict):
                for field in ("skipped", "latest_seq", "min_available_seq", "hint"):
                    if field in raw and field in legacy and raw[field] != legacy[field]:
                        raise StreamError("conflicting stream lag metadata")
                raw = legacy | raw
                after, floor = raw.get("after_seq"), raw.get("min_available_seq")
                if "skipped" not in raw and isinstance(after, int) and isinstance(floor, int):
                    raw["skipped"] = max(0, floor - after - 1)
            return StreamFrame(seq=-1, tick=-1, kind="stream_lagged", data=raw)
        if "seq" not in raw or "kind" not in raw:
            return None
        return StreamFrame.model_validate(raw)

    @staticmethod
    async def _sleep(seconds: float) -> None:
        await asyncio.sleep(seconds * (0.85 + 0.3 * random.random()))
