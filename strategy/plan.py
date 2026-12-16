"""A plan: the decisions for one tick, and the actions they turn into."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from .decision import Decision


@dataclass
class Plan:
    """What the agent intends to do this tick."""

    tick: int
    decisions: list[Decision] = field(default_factory=list)
    rationale: str = ""

    def actions(self) -> list[dict[str, Any]]:
        """The actions this plan queues, in order."""
        return [
            decision.action
            for decision in self.decisions
            if decision.action is not None
        ]

    def expected_nev_delta(self) -> float:
        return sum(decision.expected_nev_delta for decision in self.decisions)

    def expected_cost(self) -> float:
        return sum(decision.cost for decision in self.decisions)

    def citations(self) -> list[str]:
        cited: list[str] = []
        for decision in self.decisions:
            cited.extend(decision.citations)
        return cited

    def rationale_text(self) -> str:
        lines = [self.rationale] if self.rationale else []
        lines.extend(decision.describe() for decision in self.decisions)
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "rationale": self.rationale,
            "expected_nev_delta": self.expected_nev_delta(),
            "expected_cost": self.expected_cost(),
            "decisions": [decision.to_dict() for decision in self.decisions],
        }

    @classmethod
    def from_decisions(
        cls, tick: int, decisions: Sequence[Decision], rationale: str = ""
    ) -> Plan:
        return cls(tick=tick, decisions=list(decisions), rationale=rationale)
