"""Typed HTTP + WebSocket client for the Space Race contract.

This package knows only what the server publishes: the endpoints listed in
``/v1/schema`` and ``/docs/protocol``, the bearer-token auth scheme, the
single-use WebSocket ticket flow, and the nine stream packet kinds. Nothing
here encodes anything about the server's private implementation.
"""

from __future__ import annotations

from .config import ClientConfig
from .errors import (
    ApiError,
    BadRequest,
    Conflict,
    Forbidden,
    MissingToken,
    NotFound,
    PaymentRequired,
    RateLimited,
    ServiceUnavailable,
    SpaceRaceError,
    TransportError,
    Unauthorized,
)
from .http import SpaceRaceClient
from .stream import CompanyStream, StreamEpochReset, StreamLagged

__all__ = [
    "ApiError",
    "BadRequest",
    "ClientConfig",
    "CompanyStream",
    "Conflict",
    "Forbidden",
    "MissingToken",
    "NotFound",
    "PaymentRequired",
    "RateLimited",
    "ServiceUnavailable",
    "SpaceRaceClient",
    "SpaceRaceError",
    "StreamEpochReset",
    "StreamLagged",
    "TransportError",
    "Unauthorized",
]
