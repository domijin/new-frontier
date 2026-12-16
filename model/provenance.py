"""Provenance: the record of how the agent learned something.

A provenance record always names an observation. That observation lives in
the journal, which means the chain "this number is true because I saw this
evidence" can be walked end to end, and the isolation check can verify that
the chain is not broken.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class ProvenanceError(ValueError):
    """A parameter was missing, or had incomplete, provenance."""


class ProvenanceKind(str, Enum):
    """How a parameter was learned."""

    #: Read straight out of a published document (an observation of the
    #: server's own white-box documentation).
    CONTRACT_DOC = "contract_doc"
    #: Measured by probing the live API.
    OBSERVATION = "observation"
    #: Derived by the agent from other parameters.
    INFERENCE = "inference"


@dataclass(frozen=True)
class Provenance:
    """Where a parameter came from."""

    kind: ProvenanceKind
    observation_id: str
    citation: str
    method: str
    confidence: float = 1.0
    observed_at: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.observation_id or not self.observation_id.strip():
            raise ProvenanceError(
                "provenance must name the observation that produced the parameter"
            )
        if not self.citation or not self.citation.strip():
            raise ProvenanceError("provenance must cite where the evidence is")
        if not self.method or not self.method.strip():
            raise ProvenanceError("provenance must say how the parameter was derived")
        if not 0.0 <= self.confidence <= 1.0:
            raise ProvenanceError(
                f"confidence must be between 0 and 1, got {self.confidence!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "observation_id": self.observation_id,
            "citation": self.citation,
            "method": self.method,
            "confidence": self.confidence,
            "observed_at": self.observed_at,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Provenance:
        kind = payload.get("kind", ProvenanceKind.CONTRACT_DOC.value)
        try:
            kind_enum = ProvenanceKind(str(kind))
        except ValueError:
            kind_enum = ProvenanceKind.CONTRACT_DOC
        return cls(
            kind=kind_enum,
            observation_id=str(payload.get("observation_id", "")),
            citation=str(payload.get("citation", "")),
            method=str(payload.get("method", "")),
            confidence=float(payload.get("confidence", 1.0)),
            observed_at=str(payload.get("observed_at", "")),
            notes=str(payload.get("notes", "")),
        )
