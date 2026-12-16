"""The context a strategy needs: the world model and what the server published."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class StrategyContext:
    """Published world data plus the company's home spaceport."""

    catalog: dict[str, Any] = field(default_factory=dict)
    macro: dict[str, Any] = field(default_factory=dict)
    home_spaceport_id: str | None = None

    # -- catalog ----------------------------------------------------------

    def spaceports(self) -> list[dict[str, Any]]:
        return list(self.catalog.get("earth_spaceports") or [])

    def spaceport(self, spaceport_id: str | None = None) -> dict[str, Any]:
        wanted = spaceport_id or self.home_spaceport_id
        for entry in self.spaceports():
            if entry.get("id") == wanted:
                return entry
        return {}

    def modules_by_kind(self) -> dict[str, dict[str, Any]]:
        return {
            str(module.get("kind")): module
            for module in self.catalog.get("modules") or []
            if module.get("kind")
        }

    def module(self, kind: str) -> dict[str, Any]:
        return self.modules_by_kind().get(kind, {})

    def node(self, node_id: str) -> dict[str, Any]:
        for entry in self.catalog.get("nodes") or []:
            if entry.get("id") == node_id:
                return entry
        return {}

    # -- prices -----------------------------------------------------------

    def spot_price(self, node_id: str, commodity: str) -> float:
        """The mid price for a commodity at a node."""
        hubs = self.catalog.get("spot_prices_by_hub") or {}
        if node_id in hubs:
            return float((hubs[node_id] or {}).get(commodity, 0.0))
        earth = self.catalog.get("spot_prices_earth") or {}
        return float(earth.get(commodity, 0.0))

    def earth_multiplier(self, commodity: str) -> float:
        market = (self.catalog.get("economy") or {}).get("market") or {}
        multipliers = market.get("earth_price_multipliers") or {}
        return float(multipliers.get(commodity, 1.0))

    def macro_sector(self, sector: str) -> dict[str, Any]:
        sectors = (
            (self.macro.get("macro_economy") or {}).get("sectors")
            or self.macro.get("sectors")
            or {}
        )
        return sectors.get(sector) or {}

    def macro_price(self, sector: str) -> float:
        return float(self.macro_sector(sector).get("clearing_price_usd", 0.0))

    # -- costing ----------------------------------------------------------

    def build_cost(self, module_kinds: list[str], *, spaceport_id: str | None = None) -> float:
        """What a cash build of these modules costs at an Earth spaceport.

        The catalog publishes each module's ``import_cost``; the spaceport's
        ``manufacturing_cost_mult`` scales it.
        """
        multiplier = float(self.spaceport(spaceport_id).get("manufacturing_cost_mult", 1.0))
        total = 0.0
        for kind in module_kinds:
            total += float(self.module(kind).get("import_cost", 0.0))
        return total * multiplier
