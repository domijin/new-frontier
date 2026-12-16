"""Rules derived from the parameter registry.

A rule is a named group of fields, and every field names the parameter it
came from. That indirection is what lets the isolation check verify the whole
rule surface: if a rule holds a number, the number has a parameter, and the
parameter has a provenance record.

No number is written literally in this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .parameters import ParameterRegistry


@dataclass(frozen=True)
class RuleField:
    """One rule value and the parameter it is derived from."""

    value: Any
    parameter_name: str
    unit: str = ""
    note: str = ""


class RuleSet:
    """A named group of rule fields."""

    name: str

    def __init__(self, name: str, fields: Mapping[str, RuleField]) -> None:
        self.name = name
        self.fields: dict[str, RuleField] = dict(fields)

    def field(self, key: str) -> RuleField:
        try:
            return self.fields[key]
        except KeyError:
            raise KeyError(f"{self.name} has no field {key!r}") from None

    def value(self, key: str) -> Any:
        return self.field(key).value

    def parameter_names(self) -> list[str]:
        return sorted({rule_field.parameter_name for rule_field in self.fields.values()})

    def __getitem__(self, key: str) -> Any:
        return self.value(key)

    def __contains__(self, key: object) -> bool:
        return key in self.fields

    def as_dict(self) -> dict[str, Any]:
        return {key: rule_field.value for key, rule_field in self.fields.items()}


@dataclass
class ScoringRules(RuleSet):
    """How net economic value is assembled."""

    fields: dict[str, RuleField] = field(default_factory=dict)

    def __init__(self, fields: Mapping[str, RuleField]) -> None:
        super().__init__("scoring", fields)


@dataclass
class CapRules(RuleSet):
    """The server's per-company and per-tick limits."""

    fields: dict[str, RuleField] = field(default_factory=dict)

    def __init__(self, fields: Mapping[str, RuleField]) -> None:
        super().__init__("caps", fields)


@dataclass
class TimeRules(RuleSet):
    """Tick cadence, retention window and ticket lifetime."""

    fields: dict[str, RuleField] = field(default_factory=dict)

    def __init__(self, fields: Mapping[str, RuleField]) -> None:
        super().__init__("time", fields)


@dataclass
class MarketRules(RuleSet):
    """Prices, spreads, impact and the civilizational demand curves."""

    fields: dict[str, RuleField] = field(default_factory=dict)

    def __init__(self, fields: Mapping[str, RuleField]) -> None:
        super().__init__("market", fields)


@dataclass
class CompanyRules(RuleSet):
    """The company's money: starting capital, credit, metered stand fees."""

    fields: dict[str, RuleField] = field(default_factory=dict)

    def __init__(self, fields: Mapping[str, RuleField]) -> None:
        super().__init__("company", fields)


@dataclass
class Rules:
    """Everything the agent knows, grouped."""

    scoring: ScoringRules
    caps: CapRules
    time: TimeRules
    market: MarketRules
    company: CompanyRules

    def parameter_names(self) -> list[str]:
        names: set[str] = set()
        for ruleset in (
            self.scoring,
            self.caps,
            self.time,
            self.market,
            self.company,
        ):
            names.update(ruleset.parameter_names())
        return sorted(names)

    def as_dict(self) -> dict[str, dict[str, Any]]:
        return {
            "scoring": self.scoring.as_dict(),
            "caps": self.caps.as_dict(),
            "time": self.time.as_dict(),
            "market": self.market.as_dict(),
            "company": self.company.as_dict(),
        }


def _fields(registry: ParameterRegistry, names: Mapping[str, str]) -> dict[str, RuleField]:
    """Build rule fields from the registry.

    ``names`` maps a rule field name to a parameter name. The parameter's
    own unit and description come along for the ride.
    """
    out: dict[str, RuleField] = {}
    for field_name, parameter_name in names.items():
        parameter = registry.get(parameter_name)
        out[field_name] = RuleField(
            value=parameter.value,
            parameter_name=parameter_name,
            unit=parameter.unit,
            note=parameter.description,
        )
    return out


#: Scoring.
_SCORING = {
    "active_infra_multiplier": "scoring.active_infra_multiplier",
    "wreck_multiplier": "scoring.wreck_multiplier",
    "wreck_health_threshold": "scoring.wreck_health_threshold",
}

#: Caps. The values here are the conservative reading of a contract that
#: contradicts itself; the probe layer is what settles them.
_CAPS = {
    "actions_per_batch": "cap.actions_per_batch",
    "actions_per_tick": "cap.actions_per_tick",
    "spot_trade_tonnes": "cap.spot_trade_tonnes",
    "resting_market_orders": "cap.resting_market_orders",
    "assemblies": "cap.assemblies",
    "kits": "cap.kits",
    "blueprints": "cap.blueprints",
    "flight_programs": "cap.flight_programs",
    "site_programs": "cap.site_programs",
    "websockets": "cap.websockets",
    "launches_per_tick": "cap.launches_per_tick",
    "p2p_listings": "cap.p2p_listings",
    "p2p_proposals": "cap.p2p_proposals",
    "power_subscriptions": "cap.power_subscriptions",
    "logistics_pipelines": "cap.logistics_pipelines",
}

#: Time.
_TIME = {
    "sim_hours_per_tick": "time.sim_hours_per_tick",
    "tick_ms": "time.tick_ms",
    "match_ticks": "time.match_ticks",
    "retention_window_ticks": "time.retention_window_ticks",
    "ws_ticket_ttl_s": "time.ws_ticket_ttl_s",
    "http_retry_schedule_s": "time.http_retry_schedule_s",
    "ws_reconnect_schedule_s": "time.ws_reconnect_schedule_s",
}

#: Market.
_MARKET = {
    "bid_ask_spread": "market.bid_ask_spread",
    "impact_k_chemicals": "market.impact_k_chemicals",
    "impact_k_metals": "market.impact_k_metals",
    "clearing_fee_bps": "market.clearing_fee_bps",
    "batch_clearing_interval_ticks": "market.batch_clearing_interval_ticks",
    "earth_import_markup": "market.earth_import_markup",
    "demand_saturation": "macro.demand_saturation",
    "base_price_beamed_energy": "macro.base_price_beamed_energy",
    "base_price_orbital_compute": "macro.base_price_orbital_compute",
    "base_price_zero_g_manufacturing": "macro.base_price_zero_g_manufacturing",
    "base_price_rare_metals": "macro.base_price_rare_metals",
}

#: Company money.
_COMPANY = {
    "starting_cash": "company.starting_cash",
    "max_credit_line": "company.max_credit_line",
    "credit_line_post_orbit": "company.credit_line_post_orbit",
    "credit_interest_per_tick": "company.credit_interest_per_tick",
    "credit_origination_fee": "company.credit_origination_fee",
    "hitl_flight_fee_usd": "company.hitl_flight_fee_usd",
    "hitl_autonomy_fee_usd": "company.hitl_autonomy_fee_usd",
    "hitl_max_runs_per_10_ticks": "company.hitl_max_runs_per_10_ticks",
    "hitl_team_concurrency": "company.hitl_team_concurrency",
}


def build_rules(registry: ParameterRegistry) -> Rules:
    """Assemble the rule sets from the registry."""
    return Rules(
        scoring=ScoringRules(_fields(registry, _SCORING)),
        caps=CapRules(_fields(registry, _CAPS)),
        time=TimeRules(_fields(registry, _TIME)),
        market=MarketRules(_fields(registry, _MARKET)),
        company=CompanyRules(_fields(registry, _COMPANY)),
    )
