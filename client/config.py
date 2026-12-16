"""Client configuration: where the server is and how hard to retry."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from .errors import MissingToken

#: The public, always-on Space Race server. A local instance (or a private
#: deployment) is selected by pointing ``base_url`` at it.
DEFAULT_BASE_URL = "https://space-race.durableintel.com"

#: HTTP retry schedule published by ``/docs/protocol`` for 429/502/503/504.
HTTP_RETRY_SCHEDULE_S: tuple[float, ...] = (0.35, 0.8, 1.6)

#: WebSocket reconnect schedule published by ``/docs/protocol`` §4.1.
WS_RECONNECT_SCHEDULE_S: tuple[float, ...] = (0.5, 1.0, 2.0, 5.0)


@dataclass(frozen=True)
class ClientConfig:
    """Everything the transport needs to talk to one server."""

    base_url: str = DEFAULT_BASE_URL
    token: str | None = None
    timeout_s: float = 20.0
    connect_timeout_s: float = 10.0
    max_retries: int = 4
    http_retry_schedule_s: tuple[float, ...] = HTTP_RETRY_SCHEDULE_S
    ws_reconnect_schedule_s: tuple[float, ...] = WS_RECONNECT_SCHEDULE_S
    user_agent: str = "new-frontier/0.1 (black-box Space Race agent)"
    verify_tls: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ClientConfig:
        """Build a config from the environment.

        ``NEW_FRONTIER_BASE_URL`` / ``NEW_FRONTIER_TOKEN`` take precedence;
        ``SPACERACE_BASE_URL`` / ``SPACERACE_API_TOKEN`` are accepted as
        aliases because that is what the published ICDs use.
        """
        env = env if env is not None else os.environ
        base = (
            env.get("NEW_FRONTIER_BASE_URL")
            or env.get("SPACERACE_BASE_URL")
            or DEFAULT_BASE_URL
        )
        token = env.get("NEW_FRONTIER_TOKEN") or env.get("SPACERACE_API_TOKEN") or None
        return cls(base_url=base.rstrip("/"), token=token or None)

    @property
    def ws_base_url(self) -> str:
        """The ``wss://`` (or ``ws://``) form of the base URL."""
        if self.base_url.startswith("https://"):
            return "wss://" + self.base_url[len("https://") :]
        if self.base_url.startswith("http://"):
            return "ws://" + self.base_url[len("http://") :]
        return self.base_url

    def require_token(self) -> str:
        """Return the bearer token, or fail loudly."""
        if not self.token:
            raise MissingToken(
                "no API token configured; set NEW_FRONTIER_TOKEN or SPACERACE_API_TOKEN"
            )
        return self.token
