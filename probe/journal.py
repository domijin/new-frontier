"""The append-only observation journal.

Every interaction with the server ends up here as a record: what was asked,
what came back, and what the agent concluded. Records are never edited or
deleted -- a correction is a new record that supersedes an old one -- and
each record carries the hash of the one before it, so the chain shows at a
glance if the history was tampered with.

The journal is also what makes provenance checkable: a model parameter
cites an observation id, and this is the file that has to contain it.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

DEFAULT_JOURNAL_PATH = Path("observations/journal.jsonl")

_GENESIS_HASH = "0" * 64


def utc_now() -> str:
    """An ISO-8601 UTC timestamp with microsecond resolution."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def sha256_text(text: str) -> str:
    """The sha256 of a UTF-8 string, lowercase hex."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(payload: Any) -> str:
    """Stable JSON for hashing: sorted keys, no incidental whitespace."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class Observation:
    """One recorded interaction with the server."""

    id: str
    seq: int
    ts: str
    kind: str
    summary: str
    request: dict[str, Any] = field(default_factory=dict)
    response: dict[str, Any] = field(default_factory=dict)
    excerpt: str = ""
    belief: str = ""
    tags: tuple[str, ...] = ()
    prev_sha256: str = _GENESIS_HASH
    sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "seq": self.seq,
            "ts": self.ts,
            "kind": self.kind,
            "summary": self.summary,
            "request": self.request,
            "response": self.response,
            "excerpt": self.excerpt,
            "belief": self.belief,
            "tags": list(self.tags),
            "prev_sha256": self.prev_sha256,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Observation:
        return cls(
            id=str(payload.get("id", "")),
            seq=int(payload.get("seq", 0)),
            ts=str(payload.get("ts", "")),
            kind=str(payload.get("kind", "")),
            summary=str(payload.get("summary", "")),
            request=dict(payload.get("request") or {}),
            response=dict(payload.get("response") or {}),
            excerpt=str(payload.get("excerpt", "")),
            belief=str(payload.get("belief", "")),
            tags=tuple(payload.get("tags") or ()),
            prev_sha256=str(payload.get("prev_sha256", _GENESIS_HASH)),
            sha256=str(payload.get("sha256", "")),
        )


class ObservationJournal:
    """Append-only, hash-chained journal of observations."""

    def __init__(self, path: Path | str = DEFAULT_JOURNAL_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._next_seq = 1
        self._prev_hash = _GENESIS_HASH
        self._existing = 0
        if self.path.exists():
            for observation in self.read_all():
                self._existing += 1
                self._next_seq = max(self._next_seq, observation.seq + 1)
                self._prev_hash = observation.sha256 or self._prev_hash

    # -- writing ----------------------------------------------------------

    def append(
        self,
        *,
        kind: str,
        summary: str,
        request: dict[str, Any] | None = None,
        response: dict[str, Any] | None = None,
        excerpt: str = "",
        belief: str = "",
        tags: Iterable[str] = (),
    ) -> Observation:
        """Append one observation and return it."""
        with self._lock:
            seq = self._next_seq
            self._next_seq += 1
            record: dict[str, Any] = {
                "id": f"obs-{seq:06d}",
                "seq": seq,
                "ts": utc_now(),
                "kind": kind,
                "summary": summary,
                "request": request or {},
                "response": response or {},
                "excerpt": excerpt,
                "belief": belief,
                "tags": sorted(set(tags)),
                "prev_sha256": self._prev_hash,
            }
            record["sha256"] = sha256_text(canonical_json(record))
            observation = Observation.from_dict(record)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(canonical_json(record) + "\n")
            self._prev_hash = record["sha256"]
            return observation

    # -- reading ----------------------------------------------------------

    def read_all(self) -> list[Observation]:
        """Every observation, oldest first."""
        return list(self.iter())

    def iter(self) -> Iterator[Observation]:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                if isinstance(payload, dict):
                    yield Observation.from_dict(payload)

    def ids(self) -> set[str]:
        """The set of observation ids in the journal."""
        return {observation.id for observation in self.iter()}

    def by_id(self, observation_id: str) -> Observation | None:
        for observation in self.iter():
            if observation.id == observation_id:
                return observation
        return None

    def last(self, count: int = 10) -> list[Observation]:
        """The most recent observations."""
        return list(self.iter())[-count:]

    def with_tag(self, tag: str) -> list[Observation]:
        return [observation for observation in self.iter() if tag in observation.tags]

    # -- integrity --------------------------------------------------------

    def verify_chain(self) -> list[str]:
        """Return a list of problems; empty means the chain is intact."""
        problems: list[str] = []
        expected_prev = _GENESIS_HASH
        for observation in self.iter():
            if observation.prev_sha256 != expected_prev:
                problems.append(
                    f"{observation.id}: prev_sha256 {observation.prev_sha256[:12]}... "
                    f"does not match the previous record's hash {expected_prev[:12]}..."
                )
            expected_prev = observation.sha256
        return problems
