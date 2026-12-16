"""A single decision, with the reasoning attached."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Decision:
    """One proposed move."""

    #: "build", "launch", "trade" or "keep".
    kind: str
    #: Why this move, in one sentence.
    rationale: str
    #: The action to queue, if this decision is a move rather than a stance.
    action: dict[str, Any] | None = None
    #: The parameters (and observation ids) this decision rests on.
    citations: list[str] = field(default_factory=list)
    #: What the decision is expected to add to net economic value.
    expected_nev_delta: float = 0.0
    #: How sure the agent is, from 0 to 1.
    confidence: float = 0.0
    #: What the move costs in cash.
    cost: float = 0.0
    #: Anything the agent should watch out for.
    risks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "rationale": self.rationale,
            "action": self.action,
            "citations": list(self.citations),
            "expected_nev_delta": self.expected_nev_delta,
            "confidence": self.confidence,
            "cost": self.cost,
            "risks": list(self.risks),
        }

    def describe(self) -> str:
        head = f"[{self.kind}] {self.rationale}"
        if self.action:
            head += f"  action={self.action.get('kind')}"
        if self.citations:
            head += f"  cites={','.join(self.citations[:4])}"
        if self.expected_nev_delta:
            head += f"  nev_delta={self.expected_nev_delta:+.0f}"
        return head
