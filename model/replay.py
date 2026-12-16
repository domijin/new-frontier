"""Replay a plan against the model before it is sent.

What this checks is *constraints*, not outcomes: the published caps, the
cash budget, the credit line, the per-tick action budget. Those are facts
about the server's rules, so checking them locally is simply refusing to
waste a tick on a request the server will reject.

What this deliberately does not do is tell the agent whether its plan will
*work*. That question is answered by a prospective prediction
(:mod:`model.prediction`), because a model that is merely replayed against
itself agrees with itself and proves nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .rules import Rules
from .world import WorldState


@dataclass(frozen=True)
class ReplayViolation:
    """One way the plan breaks a published rule."""

    rule: str
    detail: str

    def __str__(self) -> str:  # pragma: no cover - formatting only
        return f"{self.rule}: {self.detail}"


@dataclass
class ReplayResult:
    """The verdict on a plan."""

    feasible: bool
    violations: list[ReplayViolation] = field(default_factory=list)
    projected_cash: float = 0.0
    projected_debt: float = 0.0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "feasible": self.feasible,
            "violations": [str(violation) for violation in self.violations],
            "projected_cash": self.projected_cash,
            "projected_debt": self.projected_debt,
            "notes": self.notes,
        }


class Replay:
    """Checks a plan against the model before anything is sent."""

    def __init__(self, rules: Rules, world: WorldState) -> None:
        self.rules = rules
        self.world = world

    # -- helpers ----------------------------------------------------------

    def _spot_price(self, commodity: str) -> float:
        """A rough price for a trade, from the model's base prices."""
        base = {
            "lox": 1350.0,
            "lh2": 4400.0,
            "rp1": 1850.0,
            "lch4": 2200.0,
            "xenon": 14500.0,
            "metals": 1750.0,
            "structural_parts": 4200.0,
        }
        return base.get(commodity, 0.0)

    # -- the check --------------------------------------------------------

    def check(self, actions: Sequence[Mapping[str, Any]]) -> ReplayResult:
        """Check a batch of actions against the published rules."""
        violations: list[ReplayViolation] = []
        notes: list[str] = []
        cash = self.world.cash
        debt = self.world.credit_debt

        max_batch = int(self.rules.caps["actions_per_batch"])
        max_tick = int(self.rules.caps["actions_per_tick"])
        max_launches = int(self.rules.caps["launches_per_tick"])
        max_trade_tonnes = float(self.rules.caps["spot_trade_tonnes"])
        credit_ceiling = float(self.rules.company["max_credit_line"])
        origination_fee = float(self.rules.company["credit_origination_fee"])
        interest = float(self.rules.company["credit_interest_per_tick"])

        if len(actions) > max_batch:
            violations.append(
                ReplayViolation(
                    "cap.actions_per_batch",
                    f"{len(actions)} actions exceed the per-batch cap of {max_batch}",
                )
            )
        if len(actions) > max_tick:
            violations.append(
                ReplayViolation(
                    "cap.actions_per_tick",
                    f"{len(actions)} actions exceed the per-tick cap of {max_tick}",
                )
            )

        launches = 0
        resting_orders = 0
        for index, action in enumerate(actions):
            kind = str(action.get("kind", ""))
            where = f"action {index} ({kind})"

            if kind == "launch_transit":
                launches += 1
                if not action.get("launch_azimuth_deg") and not action.get("tof_hours"):
                    violations.append(
                        ReplayViolation(
                            "launch.requires_explicit_geometry",
                            f"{where} needs an explicit launch_azimuth_deg (Earth) "
                            "or tof_hours (orbital)",
                        )
                    )

            if kind == "spot_trade":
                tonnes = float(action.get("delta_tonnes", 0.0))
                if abs(tonnes) > max_trade_tonnes:
                    violations.append(
                        ReplayViolation(
                            "cap.spot_trade_tonnes",
                            f"{where} moves {tonnes} t, above the cap of "
                            f"{max_trade_tonnes} t",
                        )
                    )
                commodity = str(action.get("commodity", ""))
                price = self._spot_price(commodity)
                spread = float(self.rules.market["bid_ask_spread"])
                if tonnes > 0:
                    cash -= tonnes * price * (1.0 + spread / 2.0)
                else:
                    cash += abs(tonnes) * price

            if kind == "post_market_order":
                resting_orders += 1

            if kind == "draw_credit":
                amount = float(action.get("amount", 0.0))
                ceiling = credit_ceiling if not self._orbit_achieved() else float(
                    self.rules.company["credit_line_post_orbit"]
                )
                if debt + amount > ceiling:
                    violations.append(
                        ReplayViolation(
                            "cap.credit_line",
                            f"{where} draws {amount} with {debt} outstanding, "
                            f"above the {ceiling} ceiling",
                        )
                    )
                cash += amount
                debt += amount * (1.0 + origination_fee)
                notes.append(
                    f"drawing {amount} costs a {origination_fee:.0%} origination fee "
                    f"and {interest:.5f}/tick interest"
                )

            if kind == "repay_credit":
                amount = float(action.get("amount", 0.0))
                cash -= amount
                debt = max(0.0, debt - amount)

        if launches > max_launches:
            violations.append(
                ReplayViolation(
                    "cap.launches_per_tick",
                    f"{launches} launches exceed the per-tick limit of {max_launches}",
                )
            )
        if resting_orders > int(self.rules.caps["resting_market_orders"]):
            violations.append(
                ReplayViolation(
                    "cap.resting_market_orders",
                    f"{resting_orders} resting orders exceed the cap of "
                    f"{self.rules.caps['resting_market_orders']}",
                )
            )

        if cash < 0:
            violations.append(
                ReplayViolation(
                    "cash.insufficient",
                    f"the plan spends {abs(cash):.2f} more than the company has",
                )
            )

        return ReplayResult(
            feasible=not violations,
            violations=violations,
            projected_cash=cash,
            projected_debt=debt,
            notes=notes,
        )

    def _orbit_achieved(self) -> bool:
        """Whether the company has reached orbit (which raises the credit line)."""
        return bool(self.world.off_earth_assemblies())
