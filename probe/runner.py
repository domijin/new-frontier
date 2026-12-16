"""The probe runner: issue things, read things, write down what happened."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from client.actions import Action, build_batch
from client.contract import Contract
from client.errors import SpaceRaceError
from client.http import SpaceRaceClient
from client.types import StreamFrame

from .journal import Observation, ObservationJournal, sha256_text

#: The public documents a participant is given. These are the ground truth
#: this agent is allowed to read.
PUBLIC_DOCUMENTS: tuple[str, ...] = (
    "/SKILL.md",
    "/docs/protocol",
    "/docs/actions",
    "/docs/physics",
    "/docs/flight-vm",
    "/v1/schema",
    "/v1/catalog",
    "/v1/openapi.json",
)


@dataclass
class ProbeContext:
    """Everything an experiment needs: a client, a journal, and a contract."""

    client: SpaceRaceClient
    journal: ObservationJournal
    contract: Contract | None = None
    snapshot_dir: Path | None = None

    # -- contract ---------------------------------------------------------

    async def ensure_contract(self, *, refresh: bool = False) -> Contract:
        """Load (and cache) the published action contract."""
        if self.contract is None or refresh:
            schema = await self.client.schema()
            self.contract = Contract(schema)
            self.journal.append(
                kind="contract_doc",
                summary="loaded the published action contract",
                request={"method": "GET", "url": "/v1/schema"},
                response={
                    "version": self.contract.version,
                    "action_kinds": len(self.contract.specs),
                    "retention_window_ticks": self.contract.retention_window_ticks,
                    "sha256": sha256_text(json.dumps(schema, sort_keys=True)),
                },
                belief=(
                    f"The server publishes {len(self.contract.specs)} action kinds "
                    f"(contract version {self.contract.version})."
                ),
                tags=("contract", "schema"),
            )
        return self.contract

    # -- reading ----------------------------------------------------------

    async def read_document(
        self, path: str, *, belief: str = "", tags: Iterable[str] = ()
    ) -> Observation:
        """Fetch a published document and journal its hash."""
        status, text = await self.client.fetch_text(path)
        observation = self.journal.append(
            kind="contract_doc",
            summary=f"GET {path} -> {status}",
            request={"method": "GET", "url": path},
            response={
                "status": status,
                "bytes": len(text.encode("utf-8")),
                "sha256": sha256_text(text),
            },
            excerpt=_excerpt(text),
            belief=belief,
            tags=("contract", *tags),
        )
        if self.snapshot_dir is not None:
            self._snapshot(path, text)
        return observation

    def _snapshot(self, path: str, text: str) -> None:
        assert self.snapshot_dir is not None
        name = path.strip("/").replace("/", "_") or "root"
        target = self.snapshot_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    async def read_json(
        self,
        path: str,
        *,
        kind: str = "read",
        belief: str = "",
        tags: Iterable[str] = (),
        auth: bool = False,
    ) -> Observation:
        """Fetch a JSON endpoint and journal a summary of it."""
        data = await self.client._request("GET", path, auth=auth)
        payload = json.dumps(data, sort_keys=True)
        return self.journal.append(
            kind=kind,
            summary=f"GET {path}",
            request={"method": "GET", "url": path},
            response={
                "status": 200,
                "bytes": len(payload.encode("utf-8")),
                "sha256": sha256_text(payload),
                "keys": sorted(data.keys()) if isinstance(data, dict) else None,
            },
            excerpt=_summarise_json(data),
            belief=belief,
            tags=tags,
        )

    async def read_leaderboard(self, *, axis: str | None = None) -> Observation:
        """Read the NEV leaderboard."""
        board = await self.client.leaderboard(axis)
        return self.journal.append(
            kind="leaderboard_read",
            summary=f"GET /v1/leaderboard (axis={axis or 'default'})",
            request={"method": "GET", "url": "/v1/leaderboard", "axis": axis},
            response={
                "status": 200,
                "tick": board.tick,
                "rows": len(board.leaderboard),
                "axes": board.available_axes,
            },
            excerpt=_leaderboard_excerpt(board),
            belief="",
            tags=("leaderboard",),
        )

    # -- writing ----------------------------------------------------------

    async def submit(
        self, actions: Sequence[Action], intent: str, *, validate: bool = True
    ) -> Observation:
        """Queue actions and journal exactly what was sent and what came back."""
        if validate:
            contract = await self.ensure_contract()
            contract.validate_batch(actions)
        body = build_batch(actions)
        try:
            response = await self.client.submit_actions(body["actions"])
        except SpaceRaceError as exc:
            observation = self.journal.append(
                kind="action_send",
                summary=f"POST /v1/company/actions rejected for intent {intent!r}",
                request={"intent": intent, "actions": body["actions"], "idempotency_key": body["idempotency_key"]},
                response={"error": type(exc).__name__, "detail": str(exc)},
                belief="",
                tags=("action", "error"),
            )
            return observation
        observation = self.journal.append(
            kind="action_send",
            summary=(
                f"queued {response.queued} action(s) for intent {intent!r}"
                f"{' (deduplicated)' if response.deduplicated else ''}"
            ),
            request={
                "intent": intent,
                "actions": body["actions"],
                "idempotency_key": body["idempotency_key"],
            },
            response={
                "ok": response.ok,
                "queued": response.queued,
                "deduplicated": response.deduplicated,
                "company_id": response.company_id,
            },
            belief="",
            tags=("action",),
        )
        return observation

    def note(self, belief: str, *, kind: str = "belief", tags: Iterable[str] = ()) -> Observation:
        """Record a belief that did not come from a single request."""
        return self.journal.append(
            kind=kind,
            summary=belief.splitlines()[0][:120] if belief else "belief",
            request={},
            response={},
            belief=belief,
            tags=tags,
        )

    # -- streaming --------------------------------------------------------

    async def collect_stream(
        self, seconds: float, *, kinds: Sequence[str] | None = None
    ) -> list[Observation]:
        """Listen to the stream for a while and journal every frame."""
        from client.stream import CompanyStream

        wanted = set(kinds) if kinds else None
        observations: list[Observation] = []
        stream = CompanyStream(self.client)

        async def _run() -> None:
            async for frame in stream.frames():
                if wanted is not None and frame.kind not in wanted:
                    continue
                observations.append(
                    self.journal.append(
                        kind="stream_frame",
                        summary=f"{frame.kind} seq={frame.seq} tick={frame.tick}",
                        request={"source": "ws/company/stream"},
                        response={"seq": frame.seq, "tick": frame.tick, "kind": frame.kind},
                        excerpt=_excerpt(json.dumps(frame.data, sort_keys=True)),
                        belief="",
                        tags=("stream", frame.kind),
                    )
                )
                if len(observations) >= 500:
                    return

        try:
            await asyncio.wait_for(_run(), timeout=seconds)
        except (asyncio.TimeoutError, SpaceRaceError):
            pass
        return observations


def _excerpt(text: str, limit: int = 400) -> str:
    """A short, readable slice of a document body."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit] + " ..."


def _summarise_json(data: Any, limit: int = 400) -> str:
    if isinstance(data, dict):
        parts = []
        for key, value in list(data.items())[:12]:
            if isinstance(value, (dict, list)):
                parts.append(f"{key}=<{type(value).__name__}[{len(value)}]>")
            else:
                parts.append(f"{key}={value!r}")
        return ", ".join(parts)[:limit]
    return _excerpt(json.dumps(data, sort_keys=True), limit)


def _leaderboard_excerpt(board: Any) -> str:
    rows = []
    for row in board.leaderboard[:5]:
        score = row.score or {}
        rows.append(
            f"#{row.rank} {score.get('name', '?')} "
            f"nev={score.get('net_economic_value', score.get('nev', '?'))} "
            f"cash={score.get('cash', '?')}"
        )
    return "; ".join(rows)
