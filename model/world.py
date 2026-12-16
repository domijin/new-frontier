"""What the agent believes about its own company right now.

This is the belief state, updated from the stream's telemetry pulses and the
company handshake. It is deliberately a *belief*: fields the server has not
told us about stay at their last known value, and every update records the
observation that caused it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from client.types import TelemetryPulse, WhoAmI

from .rules import Rules


@dataclass
class WorldState:
    """The agent's picture of its company."""

    tick: int = 0
    cash: float = 0.0
    credit_debt: float = 0.0
    beamed_power_revenue_usd: float = 0.0
    orbital_compute_revenue_usd: float = 0.0
    home_spaceport_id: str | None = None
    home_weather: dict[str, Any] = field(default_factory=dict)
    in_transit_count: int = 0
    command_queue_len: int = 0
    assemblies: list[dict[str, Any]] = field(default_factory=list)
    company_id: str | None = None
    company_name: str | None = None
    stream_latest_seq: int = 0
    updated_at: str = ""
    last_observation_id: str | None = None
    known: set[str] = field(default_factory=set)

    # -- updates ----------------------------------------------------------

    def apply_telemetry(
        self, pulse: TelemetryPulse, observation_id: str | None = None
    ) -> WorldState:
        """Fold a telemetry pulse into the belief state."""
        self.tick = pulse.tick or self.tick
        self.cash = pulse.cash
        self.credit_debt = pulse.credit_debt
        self.beamed_power_revenue_usd = pulse.beamed_power_revenue_usd
        self.orbital_compute_revenue_usd = pulse.orbital_compute_revenue_usd
        if pulse.home_spaceport_id:
            self.home_spaceport_id = pulse.home_spaceport_id
        if pulse.home_weather is not None:
            self.home_weather = pulse.home_weather.model_dump()
        self.in_transit_count = pulse.in_transit_count
        self.command_queue_len = pulse.command_queue_len
        self.assemblies = [assembly.model_dump() for assembly in pulse.assemblies]
        self.known.update(
            {
                "cash",
                "credit_debt",
                "revenue",
                "weather",
                "assemblies",
                "command_queue",
            }
        )
        self.last_observation_id = observation_id
        return self

    def apply_whoami(
        self, who: WhoAmI, observation_id: str | None = None
    ) -> WorldState:
        """Fold the company handshake into the belief state."""
        self.company_id = who.company_id or self.company_id
        self.company_name = who.name or self.company_name
        self.tick = who.tick or self.tick
        self.cash = who.cash_usd
        self.home_spaceport_id = who.home_spaceport_id or self.home_spaceport_id
        self.stream_latest_seq = who.stream_latest_seq
        self.known.update({"identity", "cash"})
        self.last_observation_id = observation_id
        return self

    # -- derived views ----------------------------------------------------

    @property
    def available_cash(self) -> float:
        """Cash plus the credit line that is not already drawn."""
        return self.cash

    def off_earth_assemblies(self) -> list[dict[str, Any]]:
        """Assemblies that are not on an Earth surface node."""
        return [
            assembly
            for assembly in self.assemblies
            if not str(assembly.get("node_id") or "").startswith("earth")
        ]

    def revenue_total(self) -> float:
        return self.beamed_power_revenue_usd + self.orbital_compute_revenue_usd

    def weather_clearance(self) -> str:
        return str(self.home_weather.get("clearance") or "unknown")

    def summary(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "cash": round(self.cash, 2),
            "credit_debt": round(self.credit_debt, 2),
            "revenue_total": round(self.revenue_total(), 2),
            "assemblies": len(self.assemblies),
            "off_earth": len(self.off_earth_assemblies()),
            "in_transit": self.in_transit_count,
            "command_queue": self.command_queue_len,
            "weather": self.weather_clearance(),
            "known_fields": sorted(self.known),
        }


def estimate_nev(
    world: WorldState, rules: Rules, *, off_earth_value: float = 0.0
) -> float:
    """A first-cut NEV estimate from the belief state.

    This is an estimate under the model's own scoring weights, not the
    server's number -- the difference between the two is exactly what a
    prospective prediction is for.
    """
    active_multiplier = float(rules.scoring["active_infra_multiplier"])
    wreck_multiplier = float(rules.scoring["wreck_multiplier"])
    wreck_threshold = float(rules.scoring["wreck_health_threshold"])

    active_value = 0.0
    wreck_value = 0.0
    for assembly in world.assemblies:
        health = assembly.get("health")
        if health is None:
            continue
        if float(health) <= wreck_threshold:
            wreck_value += 1.0
        else:
            active_value += 1.0

    return (
        world.cash
        + off_earth_value * active_multiplier
        + wreck_value * wreck_multiplier
        - world.credit_debt
    )
