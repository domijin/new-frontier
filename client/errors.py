"""Errors raised by the client.

The HTTP status meanings come from the error catalogue in ``/docs/protocol``
§6: unknown action fields are ``400``, a missing or expired credential is
``401``, a metered stand the company cannot afford is ``402``, the
broadcast/admin plane is ``403`` for team tokens, unknown routes are ``404``,
and rate limits are ``429``.
"""

from __future__ import annotations

from typing import Any


class SpaceRaceError(Exception):
    """Base class for every error this client raises."""


class MissingToken(SpaceRaceError):
    """An operation needed a company token and none was configured."""


class TransportError(SpaceRaceError):
    """The request never produced an HTTP response (timeout, reset, DNS)."""


class ApiError(SpaceRaceError):
    """The server returned an HTTP error."""

    def __init__(self, status: int, payload: Any = None, *, url: str = "") -> None:
        self.status = status
        self.payload = payload
        self.url = url
        detail = payload if isinstance(payload, str) else repr(payload)
        super().__init__(f"HTTP {status} for {url or '<request>'}: {detail}")


class BadRequest(ApiError):
    """400 -- malformed request, unknown field, or out-of-range parameter."""


class Unauthorized(ApiError):
    """401 -- missing/invalid token, expired WebSocket ticket, or site gate."""


class PaymentRequired(ApiError):
    """402 -- not enough cash for a metered operation."""


class Forbidden(ApiError):
    """403 -- the team token reached the broadcast/admin plane."""


class NotFound(ApiError):
    """404 -- unknown route or unknown company."""


class Conflict(ApiError):
    """409 -- the request conflicts with server state."""


class RateLimited(ApiError):
    """429 -- per-company rate limit, quota, or a queue/socket cap.

    ``retry_after_seconds`` and ``retry_after_ticks`` are exposed when the
    server supplies them, because the published backoff advice is to honour
    them rather than to guess.
    """

    def __init__(
        self,
        status: int,
        payload: Any = None,
        *,
        url: str = "",
        retry_after_seconds: float | None = None,
        retry_after_ticks: int | None = None,
    ) -> None:
        super().__init__(status, payload, url=url)
        self.retry_after_seconds = retry_after_seconds
        self.retry_after_ticks = retry_after_ticks

    @property
    def wait_seconds(self) -> float | None:
        """How long the server asked us to wait, if it said."""
        if self.retry_after_seconds is not None:
            return self.retry_after_seconds
        return None


class ServiceUnavailable(ApiError):
    """503 -- a stateless worker timed out or the breaker is open."""


class ContractError(SpaceRaceError):
    """The request did not match the published contract.

    Raised by the local schema check before anything is sent, so that a
    malformed batch is caught without spending a tick.
    """


class StreamError(SpaceRaceError):
    """The WebSocket stream failed in a way the caller has to handle."""


class StreamLagged(StreamError):
    """The server dropped packets because this consumer fell behind."""

    def __init__(self, skipped: int, latest_seq: int, min_available_seq: int, hint: str = "") -> None:
        self.skipped = skipped
        self.latest_seq = latest_seq
        self.min_available_seq = min_available_seq
        self.hint = hint
        super().__init__(
            f"stream lagged: {skipped} packet(s) skipped, "
            f"latest_seq={latest_seq}, min_available_seq={min_available_seq}"
        )


class StreamEpochReset(StreamError):
    """The server restarted or moved to a new stream epoch.

    The published ingestor rule is to reset the cursor to zero and rebuild
    state from one cold-recovery snapshot.
    """

    def __init__(self, old_epoch: int, new_epoch: int, latest_seq: int) -> None:
        self.old_epoch = old_epoch
        self.new_epoch = new_epoch
        self.latest_seq = latest_seq
        super().__init__(
            f"stream epoch changed {old_epoch} -> {new_epoch} (latest_seq={latest_seq}); "
            "reset the cursor and resync"
        )
