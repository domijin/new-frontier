"""The HTTP half of the client.

Retry policy follows the published guidance: ``GET`` endpoints, the
WebSocket-ticket mint, and ``POST /v1/company/actions`` *when the batch
carries a deterministic idempotency key* are safe to retry with the
published backoff (0.35s, 0.8s, 1.6s); metered test-stand calls are never
retried automatically, because a transport reset after the server received
the request could double-charge.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any, Mapping

import httpx

from .actions import Action, build_batch
from .config import ClientConfig
from .errors import (
    ApiError,
    BadRequest,
    Conflict,
    Forbidden,
    NotFound,
    PaymentRequired,
    RateLimited,
    ServiceUnavailable,
    TransportError,
    Unauthorized,
)
from .types import (
    ActionsResponse,
    EventInfo,
    Health,
    Leaderboard,
    StreamPage,
    WhoAmI,
    WsTicket,
)

_RETRY_STATUSES = frozenset({429, 502, 503, 504})


def _error_for(status: int, payload: Any, url: str) -> ApiError:
    """Map an HTTP status onto the right exception type."""
    if status == 400:
        return BadRequest(status, payload, url=url)
    if status == 401:
        return Unauthorized(status, payload, url=url)
    if status == 402:
        return PaymentRequired(status, payload, url=url)
    if status == 403:
        return Forbidden(status, payload, url=url)
    if status == 404:
        return NotFound(status, payload, url=url)
    if status == 409:
        return Conflict(status, payload, url=url)
    if status == 429:
        retry_after_seconds = None
        retry_after_ticks = None
        if isinstance(payload, Mapping):
            raw = payload.get("retry_after_seconds")
            if isinstance(raw, (int, float)):
                retry_after_seconds = float(raw)
            raw_ticks = payload.get("retry_after_ticks")
            if isinstance(raw_ticks, int):
                retry_after_ticks = raw_ticks
        return RateLimited(
            status,
            payload,
            url=url,
            retry_after_seconds=retry_after_seconds,
            retry_after_ticks=retry_after_ticks,
        )
    if status == 503:
        return ServiceUnavailable(status, payload, url=url)
    return ApiError(status, payload, url=url)


class SpaceRaceClient:
    """Async HTTP client for the Space Race company plane."""

    def __init__(
        self,
        config: ClientConfig | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config or ClientConfig()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            base_url=self.config.base_url,
            timeout=httpx.Timeout(
                self.config.timeout_s, connect=self.config.connect_timeout_s
            ),
            headers={
                "Accept-Encoding": "gzip",
                "User-Agent": self.config.user_agent,
                "X-Spacerace-Source": "custom",
            },
            verify=self.config.verify_tls,
        )

    # -- lifecycle --------------------------------------------------------

    async def __aenter__(self) -> SpaceRaceClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # -- plumbing ---------------------------------------------------------

    def _headers(self, auth: bool) -> dict[str, str]:
        headers: dict[str, str] = {}
        if auth:
            token = self.config.require_token()
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        auth: bool = True,
        retry: bool = False,
    ) -> Any:
        """Perform one HTTP call, with the published retry policy."""
        url = f"{self.config.base_url}{path}"
        schedule = self.config.http_retry_schedule_s
        attempts = self.config.max_retries + 1 if retry else 1
        last_error: Exception | None = None

        for attempt in range(attempts):
            try:
                response = await self._client.request(
                    method,
                    path,
                    params=dict(params) if params else None,
                    json=json_body,
                    headers=self._headers(auth),
                )
            except httpx.HTTPError as exc:
                last_error = TransportError(f"{method} {path} failed: {exc}")
                if attempt + 1 >= attempts:
                    raise last_error from exc
                await self._sleep(schedule[min(attempt, len(schedule) - 1)])
                continue

            if response.status_code in _RETRY_STATUSES and attempt + 1 < attempts:
                payload = self._safe_json(response)
                error = _error_for(response.status_code, payload, url)
                delay = self._retry_delay(error, attempt, schedule)
                await self._sleep(delay)
                continue

            if response.status_code >= 400:
                payload = self._safe_json(response)
                raise _error_for(response.status_code, payload, url)

            return self._safe_json(response)

        raise last_error or TransportError(f"{method} {path} failed")

    @staticmethod
    def _safe_json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return response.text

    @staticmethod
    async def _sleep(seconds: float) -> None:
        # A little jitter keeps a fleet of agents from retrying in lockstep.
        await asyncio.sleep(seconds * (0.85 + 0.3 * random.random()))

    def _retry_delay(
        self, error: ApiError, attempt: int, schedule: tuple[float, ...]
    ) -> float:
        if isinstance(error, RateLimited) and error.retry_after_seconds is not None:
            return float(error.retry_after_seconds)
        return schedule[min(attempt, len(schedule) - 1)]

    # -- public reads -----------------------------------------------------

    async def health(self) -> Health:
        """``GET /v1/health`` -- wait-free server status."""
        return Health.model_validate(await self._request("GET", "/v1/health", auth=False))

    async def event(self) -> EventInfo:
        """``GET /v1/event`` -- match metadata."""
        return EventInfo.model_validate(await self._request("GET", "/v1/event", auth=False))

    async def catalog(self) -> dict[str, Any]:
        """``GET /v1/catalog`` -- the static world model."""
        return await self._request("GET", "/v1/catalog", auth=False)

    async def schema(self) -> dict[str, Any]:
        """``GET /v1/schema`` -- the machine-readable action contract."""
        return await self._request("GET", "/v1/schema", auth=False)

    async def leaderboard(self, axis: str | None = None) -> Leaderboard:
        """``GET /v1/leaderboard`` -- NEV rankings."""
        params = {"axis": axis} if axis else None
        data = await self._request("GET", "/v1/leaderboard", params=params, auth=False)
        return Leaderboard.model_validate(data)

    async def fetch_text(self, path: str, *, auth: bool = False) -> tuple[int, str]:
        """Fetch a document as raw text.

        Used for the published ICDs, where the body itself is the evidence
        and the hash of the body is what the journal records.
        """
        url = f"{self.config.base_url}{path}"
        schedule = self.config.http_retry_schedule_s
        attempts = self.config.max_retries + 1
        for attempt in range(attempts):
            try:
                response = await self._client.get(path, headers=self._headers(auth))
            except httpx.HTTPError as exc:
                if attempt + 1 >= attempts:
                    raise TransportError(f"GET {path} failed: {exc}") from exc
                await self._sleep(schedule[min(attempt, len(schedule) - 1)])
                continue
            if response.status_code in _RETRY_STATUSES and attempt + 1 < attempts:
                await self._sleep(schedule[min(attempt, len(schedule) - 1)])
                continue
            if response.status_code >= 400:
                raise _error_for(
                    response.status_code, self._safe_json(response), url
                )
            return response.status_code, response.text
        raise TransportError(f"GET {path} failed")

    async def market_macro(self) -> dict[str, Any]:
        """``GET /v1/market/macro`` -- Earth civilizational demand curves."""
        return await self._request("GET", "/v1/market/macro", auth=False)

    async def market_orderbook(
        self, node_id: str | None = None, commodity: str | None = None
    ) -> dict[str, Any]:
        """``GET /v1/market/orderbook`` -- resting P2P limit orders."""
        params: dict[str, Any] = {}
        if node_id:
            params["node_id"] = node_id
        if commodity:
            params["commodity"] = commodity
        return await self._request(
            "GET", "/v1/market/orderbook", params=params or None, auth=False
        )

    async def whoami(self) -> WhoAmI:
        """``GET /v1/company/whoami`` -- the zero-cost handshake."""
        return WhoAmI.model_validate(await self._request("GET", "/v1/company/whoami"))

    async def company_summary(self) -> dict[str, Any]:
        """``GET /v1/company/summary`` -- compact empire KPI summary."""
        return await self._request("GET", "/v1/company/summary")

    async def company_events(self, since_tick: int | None = None) -> dict[str, Any]:
        """``GET /v1/company/events`` -- catch-up feed of recent events."""
        params = {"since_tick": since_tick} if since_tick is not None else None
        return await self._request("GET", "/v1/company/events", params=params)

    async def rfps(self) -> dict[str, Any]:
        """``GET /v1/rfps`` -- sealed-bid reverse auctions."""
        return await self._request("GET", "/v1/rfps", auth=False)

    async def p2p_listings(self) -> dict[str, Any]:
        """``GET /v1/p2p/listings`` -- commercial service listings."""
        return await self._request("GET", "/v1/p2p/listings", auth=False)

    async def company_stream(
        self, after_seq: int | None = None, limit: int = 200
    ) -> StreamPage:
        """``GET /v1/company/stream`` -- monotonic cursor gap recovery."""
        params: dict[str, Any] = {"limit": limit}
        if after_seq is not None:
            params["after_seq"] = after_seq
        data = await self._request("GET", "/v1/company/stream", params=params)
        return StreamPage.model_validate(data)

    # -- company mutations ------------------------------------------------

    async def mint_ws_ticket(self) -> WsTicket:
        """``POST /v1/company/ws-ticket`` -- a single-use, 60 s ticket.

        Safe to retry: the ticket is minted, not spent.
        """
        data = await self._request("POST", "/v1/company/ws-ticket", retry=True)
        return WsTicket.model_validate(data)

    async def submit_actions(self, actions: list[dict[str, Any] | Action]) -> ActionsResponse:
        """``POST /v1/company/actions`` -- enqueue actions for the next tick.

        ``200`` means *queued*, never *executed*: the outcome arrives later
        as an ``action_receipt`` frame on the stream.

        The idempotency key belongs to the *batch*, not to the individual
        actions -- the published request schema has ``actions`` and
        ``idempotency_key`` side by side at the top level, and the server
        rejects unknown fields inside an action.
        """
        payload = build_batch(actions)
        data = await self._request(
            "POST", "/v1/company/actions", json_body=payload, retry=True
        )
        return ActionsResponse.model_validate(data)

    async def flight_stand(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """``POST /v1/company/test-stand/flight`` -- metered, never auto-retried."""
        return await self._request(
            "POST", "/v1/company/test-stand/flight", json_body=dict(payload), retry=False
        )

    async def autonomy_stand(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """``POST /v1/company/test-stand/autonomy`` -- metered, never auto-retried."""
        return await self._request(
            "POST",
            "/v1/company/test-stand/autonomy",
            json_body=dict(payload),
            retry=False,
        )
