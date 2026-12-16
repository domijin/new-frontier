"""Prospective predictions: the only honest way to test a belief about a game.

Replaying a plan against the agent's own model proves that the model agrees
with itself, which is worth nothing. What tests a belief is a prediction
made *before* the move, written down, and then compared with what the server
actually did.

So each prediction records:

* what was predicted, with an uncertainty;
* the observations it was derived from, by id *and* by hash, so the evidence
  cannot be quietly swapped later;
* the contract version and the match configuration it was made against;
* the tick it was made on;
* and, once the outcome arrives, the error and the revision.

Calibration and evaluation data are kept apart. A hypothesis is only ever
formed from calibration observations, and a prediction is only scored against
held-out observations. A model tuned on the data it is then scored against
proves nothing.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_PREDICTION_LOG = Path("model/state/predictions.jsonl")

CALIBRATION = "calibration"
HOLDOUT = "holdout"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Evidence:
    """One observation a prediction was derived from."""

    observation_id: str
    sha256: str
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Evidence:
        return cls(
            observation_id=str(payload.get("observation_id", "")),
            sha256=str(payload.get("sha256", "")),
            note=str(payload.get("note", "")),
        )


@dataclass(frozen=True)
class MatchConfig:
    """The world a prediction was made against."""

    base_url: str
    world_id: str = ""
    contract_version: str = ""
    match_ticks: int = 0
    sim_hours_per_tick: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> MatchConfig:
        return cls(
            base_url=str(payload.get("base_url", "")),
            world_id=str(payload.get("world_id", "")),
            contract_version=str(payload.get("contract_version", "")),
            match_ticks=int(payload.get("match_ticks", 0)),
            sim_hours_per_tick=float(payload.get("sim_hours_per_tick", 0.0)),
        )


@dataclass
class Prediction:
    """A falsifiable claim about the server, recorded before it is tested."""

    id: str
    created_at: str
    tick: int
    parameter_name: str
    hypothesis: str
    predicted_value: float
    uncertainty: float
    uncertainty_kind: str = "absolute"
    contract_version: str = ""
    match_config: MatchConfig = field(default_factory=lambda: MatchConfig(base_url=""))
    evidence: tuple[Evidence, ...] = ()
    evidence_split: str = CALIBRATION
    status: str = "pending"  # pending | confirmed | refuted | abandoned
    outcome: Any = None
    error: float | None = None
    revision: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "created_at": self.created_at,
            "tick": self.tick,
            "parameter_name": self.parameter_name,
            "hypothesis": self.hypothesis,
            "predicted_value": self.predicted_value,
            "uncertainty": self.uncertainty,
            "uncertainty_kind": self.uncertainty_kind,
            "contract_version": self.contract_version,
            "match_config": self.match_config.to_dict(),
            "evidence": [item.to_dict() for item in self.evidence],
            "evidence_split": self.evidence_split,
            "status": self.status,
            "outcome": self.outcome,
            "error": self.error,
            "revision": self.revision,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Prediction:
        return cls(
            id=str(payload.get("id", "")),
            created_at=str(payload.get("created_at", "")),
            tick=int(payload.get("tick", 0)),
            parameter_name=str(payload.get("parameter_name", "")),
            hypothesis=str(payload.get("hypothesis", "")),
            predicted_value=float(payload.get("predicted_value", 0.0)),
            uncertainty=float(payload.get("uncertainty", 0.0)),
            uncertainty_kind=str(payload.get("uncertainty_kind", "absolute")),
            contract_version=str(payload.get("contract_version", "")),
            match_config=MatchConfig.from_dict(payload.get("match_config") or {}),
            evidence=tuple(
                Evidence.from_dict(item) for item in (payload.get("evidence") or [])
            ),
            evidence_split=str(payload.get("evidence_split", CALIBRATION)),
            status=str(payload.get("status", "pending")),
            outcome=payload.get("outcome"),
            error=payload.get("error"),
            revision=str(payload.get("revision", "")),
        )

    # -- grading ----------------------------------------------------------

    def within_uncertainty(self, outcome: float) -> bool:
        """Whether an observed outcome falls inside the stated uncertainty."""
        if self.uncertainty_kind == "relative":
            scale = abs(self.predicted_value) or 1.0
            return abs(outcome - self.predicted_value) <= self.uncertainty * scale
        return abs(outcome - self.predicted_value) <= self.uncertainty

    def grade(self, outcome: float) -> tuple[str, float]:
        """Grade an observation against this prediction."""
        error = float(outcome) - self.predicted_value
        status = "confirmed" if self.within_uncertainty(float(outcome)) else "refuted"
        return status, error


class PredictionLog:
    """Append-only log of predictions and their outcomes.

    Resolving a prediction appends a new record rather than editing the old
    one, so the history of what was believed, and when, survives.
    """

    def __init__(self, path: Path | str = DEFAULT_PREDICTION_LOG) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._counter = 1
        if self.path.exists():
            for record in self.events():
                number = _counter_from_id(str(record.get("id", "")))
                if number:
                    self._counter = max(self._counter, number + 1)

    # -- writing ----------------------------------------------------------

    def next_id(self) -> str:
        with self._lock:
            ident = f"pred-{self._counter:06d}"
            self._counter += 1
            return ident

    def record(self, prediction: Prediction) -> Prediction:
        """Append a prediction (or its resolution)."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(prediction.to_dict(), sort_keys=True, separators=(",", ":"))
                    + "\n"
                )
        return prediction

    def resolve(
        self,
        prediction_id: str,
        *,
        outcome: Any,
        error: float | None = None,
        status: str | None = None,
        revision: str = "",
        tick: int | None = None,
    ) -> Prediction | None:
        """Append the outcome of a prediction."""
        current = self.get(prediction_id)
        if current is None:
            return None
        if status is None:
            status = "confirmed" if error is None else "refuted"
        resolved = Prediction(
            id=current.id,
            created_at=current.created_at,
            tick=current.tick if tick is None else tick,
            parameter_name=current.parameter_name,
            hypothesis=current.hypothesis,
            predicted_value=current.predicted_value,
            uncertainty=current.uncertainty,
            uncertainty_kind=current.uncertainty_kind,
            contract_version=current.contract_version,
            match_config=current.match_config,
            evidence=current.evidence,
            evidence_split=current.evidence_split,
            status=status,
            outcome=outcome,
            error=error,
            revision=revision,
        )
        return self.record(resolved)

    # -- reading ----------------------------------------------------------

    def events(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        events: list[dict[str, Any]] = []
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
                    events.append(payload)
        return events

    def predictions(self) -> list[Prediction]:
        """The latest state of every prediction."""
        latest: dict[str, Prediction] = {}
        for event in self.events():
            prediction = Prediction.from_dict(event)
            latest[prediction.id] = prediction
        return list(latest.values())

    def get(self, prediction_id: str) -> Prediction | None:
        for prediction in self.predictions():
            if prediction.id == prediction_id:
                return prediction
        return None

    def pending(self) -> list[Prediction]:
        return [p for p in self.predictions() if p.status == "pending"]


def _counter_from_id(ident: str) -> int:
    if not ident.startswith("pred-"):
        return 0
    try:
        return int(ident[len("pred-") :])
    except ValueError:
        return 0


# ---------------------------------------------------------------------------
# Calibration / hold-out split
# ---------------------------------------------------------------------------


def split_observations(
    observation_ids: Iterable[str],
    *,
    calibration_fraction: float = 0.7,
    seed: str = "new-frontier",
) -> dict[str, str]:
    """Split observations into a calibration set and a held-out set.

    The split is deterministic in the observation id and the seed, so it is
    stable across runs and does not depend on the order the observations
    happened to be recorded in.
    """
    split: dict[str, str] = {}
    for observation_id in observation_ids:
        bucket = hashlib.sha256(f"{seed}:{observation_id}".encode("utf-8")).hexdigest()
        value = int(bucket[:8], 16) / 0xFFFFFFFF
        split[observation_id] = CALIBRATION if value < calibration_fraction else HOLDOUT
    return split


def evidence_for(
    observation_ids: Sequence[str],
    observations: Mapping[str, Mapping[str, Any]],
) -> tuple[Evidence, ...]:
    """Build evidence records from observations, with their hashes."""
    evidence: list[Evidence] = []
    for observation_id in observation_ids:
        record = observations.get(observation_id) or {}
        evidence.append(
            Evidence(
                observation_id=observation_id,
                sha256=str(record.get("sha256", "")),
                note=str(record.get("summary", "")),
            )
        )
    return tuple(evidence)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


@dataclass
class Evaluation:
    """How a set of predictions scored against held-out outcomes."""

    count: int = 0
    confirmed: int = 0
    refuted: int = 0
    mean_absolute_error: float = 0.0
    mean_signed_error: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate(
    predictions: Sequence[Prediction],
    outcomes: Mapping[str, float],
    *,
    split: str | None = HOLDOUT,
) -> Evaluation:
    """Score predictions against observed outcomes.

    By default only predictions that were made against held-out evidence
    are scored, so the number means something.
    """
    errors: list[float] = []
    confirmed = 0
    refuted = 0
    for prediction in predictions:
        if split is not None and prediction.evidence_split != split:
            continue
        if prediction.id not in outcomes:
            continue
        outcome = float(outcomes[prediction.id])
        status, error = prediction.grade(outcome)
        errors.append(error)
        if status == "confirmed":
            confirmed += 1
        else:
            refuted += 1
    if not errors:
        return Evaluation()
    return Evaluation(
        count=len(errors),
        confirmed=confirmed,
        refuted=refuted,
        mean_absolute_error=sum(abs(error) for error in errors) / len(errors),
        mean_signed_error=sum(errors) / len(errors),
    )
