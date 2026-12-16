"""Fact extraction: turning the published contract into citable observations.

Each fact names the endpoint it came from and exactly how the value was
pulled out of it, so a reader can re-derive it. The probe records one
observation per fact; the model then cites those observation ids.

Prose documents are parsed with explicit patterns rather than read by eye:
if the server changes a table, the pattern stops matching and the fact
disappears, which is a far better failure than a stale number quietly
surviving in the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class Fact:
    """One extractable fact about the game."""

    name: str
    source: str
    extract: Callable[[Any], Any]
    method: str
    unit: str = ""
    description: str = ""
    confidence: float = 0.9
    payload: str = "json"  # "json" or "text"
    #: Whether the extracted value should be coerced to a number.
    numeric: bool = True


def _json_path(data: Any, *keys: str) -> Any:
    current = data
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _find(data: Any, key: str) -> Any:
    """The first value for ``key`` anywhere in a nested structure."""
    if isinstance(data, dict):
        if key in data:
            return data[key]
        for value in data.values():
            found = _find(value, key)
            if found is not None:
                return found
    elif isinstance(data, list):
        for item in data:
            found = _find(item, key)
            if found is not None:
                return found
    return None


def _text_pattern(pattern: str, group: int = 1) -> Callable[[Any], Any]:
    compiled = re.compile(pattern)

    def _extract(text: Any) -> Any:
        if not isinstance(text, str):
            return None
        match = compiled.search(text)
        return match.group(group) if match else None

    return _extract


def _number(text: Any) -> Any:
    if isinstance(text, (int, float)):
        return text
    if isinstance(text, str):
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _strip_commas(value: Any) -> Any:
    """'2,048' -> 2048."""
    if isinstance(value, str):
        return value.replace(",", "")
    return value


def _scale(factor: float) -> Callable[[Callable[[Any], Any]], Callable[[Any], Any]]:
    """Scale an extractor's result, to bring it into the declared unit.

    Used as ``_scale(1_000_000.0)(_text_pattern(...))``: the document says
    "$2.5M", the parameter wants USD.
    """

    def _wrap(extractor: Callable[[Any], Any]) -> Callable[[Any], Any]:
        def _extract(text: Any) -> Any:
            number = _number(extractor(text))
            if number is None:
                return None
            return number * factor

        return _extract

    return _wrap


# ---------------------------------------------------------------------------
# The facts
# ---------------------------------------------------------------------------

FACTS: list[Fact] = [
    # -- time ------------------------------------------------------------
    Fact(
        name="time.sim_hours_per_tick",
        source="/v1/event",
        extract=lambda data: _json_path(data, "sim_hours_per_tick"),
        method="GET /v1/event -> sim_hours_per_tick",
        unit="simulated hours per tick",
        description="How much simulated time passes in one tick.",
    ),
    Fact(
        name="time.tick_ms",
        source="/v1/health",
        extract=lambda data: _json_path(data, "tick_ms"),
        method="GET /v1/health -> tick_ms",
        unit="milliseconds",
        description="The server's own statement of its wall-clock tick period.",
        confidence=1.0,
    ),
    Fact(
        name="time.match_ticks",
        source="/v1/health",
        extract=lambda data: _json_path(data, "default_match_ticks"),
        method="GET /v1/health -> default_match_ticks",
        unit="ticks",
        description="The length of a standard match.",
    ),
    Fact(
        name="time.ws_ticket_ttl_s",
        source="/docs/protocol",
        payload="text",
        extract=_text_pattern(r"single-use `?\{ok, ticket: \"wst-\.\.\.\", expires_in_seconds: (\d+)"),
        method="GET /docs/protocol -> the ws-ticket row of the endpoint table",
        unit="seconds",
        description="How long a WebSocket ticket stays valid.",
    ),
    Fact(
        name="time.http_retry_schedule_s",
        source="/docs/protocol",
        payload="text",
        extract=_text_pattern(r"backoff `?([\d.]+s -> [\d.]+s -> [\d.]+s)`?"),
        method="GET /docs/protocol -> the retry guidance in section 2",
        unit="seconds",
        numeric=False,
        description="The published HTTP backoff schedule.",
    ),
    Fact(
        name="time.ws_reconnect_schedule_s",
        source="/docs/protocol",
        payload="text",
        extract=_text_pattern(r"backoff \(`?([\d.]+s -> [\d.]+s -> [\d.]+s -> [\d.]+s)`?\)"),
        method="GET /docs/protocol -> the reconnect guidance in section 4.1",
        unit="seconds",
        numeric=False,
        description="The published WebSocket reconnect schedule.",
    ),
    Fact(
        name="time.retention_window_ticks",
        source="/docs/protocol",
        payload="text",
        extract=_text_pattern(r"COMPANY_HISTORY_WINDOW_TICKS = (\d+)"),
        method="GET /docs/protocol -> the retention window stated in the header",
        unit="ticks",
        description=(
            "The retention window the wire-protocol ICD states. The machine-readable "
            "schema reports 32 for the same window; the agent keeps the smaller "
            "value because the hello frame is authoritative at runtime and a wrong "
            "assumption here loses data, while a conservative one only costs a "
            "few extra backfills."
        ),
        confidence=0.8,
    ),
    Fact(
        name="context.retention_window_ticks_schema",
        source="/v1/schema",
        extract=lambda data: _json_path(data, "retention_window_ticks"),
        method="GET /v1/schema -> retention_window_ticks",
        unit="ticks",
        description=(
            "The retention window as the machine-readable schema reports it. This "
            "conflicts with the wire-protocol ICD, which says 16; both are "
            "recorded and the conflict is resolved at runtime from the hello frame."
        ),
        confidence=0.7,
    ),
    # -- caps ------------------------------------------------------------
    Fact(
        name="cap.actions_per_batch",
        source="/v1/openapi.json",
        extract=lambda data: _json_path(
            data, "components", "schemas", "ActionBatchRequest", "properties", "actions", "maxItems"
        ),
        method=(
            "GET /v1/openapi.json -> components.schemas.ActionBatchRequest."
            "properties.actions.maxItems"
        ),
        unit="actions",
        description=(
            "The machine-readable cap on one action batch. The prose reference "
            "claims 256; the machine-readable spec says 64, and the agent uses "
            "the smaller value until a probe settles which the server enforces."
        ),
        confidence=0.95,
    ),
    Fact(
        name="cap.actions_per_tick",
        source="/v1/openapi.json",
        extract=lambda data: _json_path(
            data, "components", "schemas", "ActionBatchRequest", "properties", "actions", "maxItems"
        ),
        method=(
            "GET /v1/openapi.json -> components.schemas.ActionBatchRequest."
            "properties.actions.maxItems (the queue depth is the same bound)"
        ),
        unit="actions per tick",
        description="How many actions may be queued for one tick.",
        confidence=0.8,
    ),
    Fact(
        name="cap.spot_trade_tonnes",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"Single `spot_trade` quantity \| `abs\(delta_tonnes\) <= ([\d.]+) t`"),
        method="GET /docs/actions -> the per-company caps table",
        unit="tonnes",
        description="The largest single spot trade.",
    ),
    Fact(
        name="cap.launches_per_tick",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"RK4 surface launches \(`launch_transit`\) \| `(\d+)` effective"),
        method="GET /docs/actions -> the per-company caps table",
        unit="launches per tick",
        description="How many surface launches a company may make in one tick.",
    ),
    Fact(
        name="cap.resting_market_orders",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"Resting P2P `post_market_order`s \| `<= (\d+)` per company"),
        method="GET /docs/actions -> the per-company caps table",
        unit="orders",
        description="How many P2P limit orders may rest at once.",
    ),
    Fact(
        name="cap.assemblies",
        source="/docs/actions",
        payload="text",
        extract=lambda text: _strip_commas(
            _text_pattern(
                r"Assemblies / stowed `PayloadKit`s / blueprints \| `([\d,]+)`"
            )(text)
        ),
        method="GET /docs/actions -> the per-company caps table",
        unit="assemblies",
        description="How many assemblies a company may own.",
    ),
    Fact(
        name="cap.kits",
        source="/docs/actions",
        payload="text",
        extract=lambda text: _strip_commas(
            _text_pattern(
                r"Assemblies / stowed `PayloadKit`s / blueprints \| `[\d,]+` \([^)]*\) / `([\d,]+)`"
            )(text)
        ),
        method="GET /docs/actions -> the per-company caps table",
        unit="kits",
        description="How many stowed payload kits a company may hold.",
    ),
    Fact(
        name="cap.blueprints",
        source="/docs/actions",
        payload="text",
        extract=lambda text: _strip_commas(
            _text_pattern(
                r"Assemblies / stowed `PayloadKit`s / blueprints \| `[\d,]+` \([^)]*\) / `[\d,]+` / `([\d,]+)`"
            )(text)
        ),
        method="GET /docs/actions -> the per-company caps table",
        unit="blueprints",
        description="How many blueprints a company may hold.",
    ),
    Fact(
        name="cap.flight_programs",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"Flight software \(`step`\) / site autonomy \(`step_site`\) programs \| `(\d+)`"),
        method="GET /docs/actions -> the per-company caps table",
        unit="programs",
        description="How many flight-software programs a company may upload.",
    ),
    Fact(
        name="cap.site_programs",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"Flight software \(`step`\) / site autonomy \(`step_site`\) programs \| `\d+` / `(\d+)`"),
        method="GET /docs/actions -> the per-company caps table",
        unit="programs",
        description="How many site-autonomy programs a company may upload.",
    ),
    Fact(
        name="cap.websockets",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"Concurrent company WebSockets \| `(\d+)` per company"),
        method="GET /docs/actions -> the per-company caps table",
        unit="sockets",
        description="How many WebSockets a company may hold open.",
    ),
    Fact(
        name="cap.p2p_listings",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"P2P service listings / open bilateral proposals / power subscriptions \| `(\d+)`"),
        method="GET /docs/actions -> the per-company caps table",
        unit="listings",
        description="How many P2P service listings a company may publish.",
    ),
    Fact(
        name="cap.p2p_proposals",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"P2P service listings / open bilateral proposals / power subscriptions \| `\d+` / `(\d+)`"),
        method="GET /docs/actions -> the per-company caps table",
        unit="proposals",
        description="How many open bilateral proposals a company may have.",
    ),
    Fact(
        name="cap.power_subscriptions",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"P2P service listings / open bilateral proposals / power subscriptions \| `\d+` / `\d+` / `(\d+)`"),
        method="GET /docs/actions -> the per-company caps table",
        unit="subscriptions",
        description="How many power subscriptions a company may hold.",
    ),
    Fact(
        name="cap.logistics_pipelines",
        source="/docs/actions",
        payload="text",
        extract=_text_pattern(r"Standing logistics pipelines \(`upsert_logistics_pipeline`\) \| `(\d+)`"),
        method="GET /docs/actions -> the per-company caps table",
        unit="pipelines",
        description="How many standing logistics pipelines a company may keep.",
    ),
    # -- scoring ---------------------------------------------------------
    Fact(
        name="scoring.active_infra_multiplier",
        source="/docs/physics",
        payload="text",
        extract=_text_pattern(
            r"Appraised Active Off-Earth Infrastructure \(([\d.]+)x active"
        ),
        method="GET /docs/physics -> the NEV formula",
        unit="multiplier",
        description="The multiplier applied to active off-Earth infrastructure in NEV.",
    ),
    Fact(
        name="scoring.wreck_multiplier",
        source="/docs/physics",
        payload="text",
        extract=_text_pattern(r"<= 5% health wrecks ([\d.]+)x"),
        method="GET /docs/physics -> the NEV formula",
        unit="multiplier",
        description="The multiplier applied to wrecks in NEV.",
    ),
    Fact(
        name="scoring.wreck_health_threshold",
        source="/docs/physics",
        payload="text",
        extract=_scale(0.01)(_text_pattern(r"<= ([\d.]+)% health wrecks")),
        method="GET /docs/physics -> the NEV formula",
        unit="health fraction",
        description="The health below which an assembly counts as a wreck.",
    ),
    # -- company money ---------------------------------------------------
    Fact(
        name="company.starting_cash",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "starting_cash"),
        method="GET /v1/catalog -> economy.company.starting_cash",
        unit="USD",
        description="The cash a company starts with.",
    ),
    Fact(
        name="company.max_credit_line",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "max_credit_line"),
        method="GET /v1/catalog -> economy.company.max_credit_line",
        unit="USD",
        description="The base credit line available to a company.",
    ),
    Fact(
        name="company.credit_interest_per_tick",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "credit_interest_per_tick"),
        method="GET /v1/catalog -> economy.company.credit_interest_per_tick",
        unit="fraction per tick",
        description="Interest charged on drawn credit each tick.",
    ),
    Fact(
        name="company.hitl_flight_fee_usd",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "hitl_flight_fee_usd"),
        method="GET /v1/catalog -> economy.company.hitl_flight_fee_usd",
        unit="USD per run",
        description="What one metered flight qualification run costs.",
    ),
    Fact(
        name="company.hitl_autonomy_fee_usd",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "hitl_autonomy_fee_usd"),
        method="GET /v1/catalog -> economy.company.hitl_autonomy_fee_usd",
        unit="USD per run",
        description="What one metered autonomy qualification run costs.",
    ),
    Fact(
        name="company.hitl_max_runs_per_10_ticks",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "hitl_max_runs_per_10_ticks"),
        method="GET /v1/catalog -> economy.company.hitl_max_runs_per_10_ticks",
        unit="runs",
        description="How many metered qualification runs fit in ten ticks.",
    ),
    Fact(
        name="company.hitl_team_concurrency",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "hitl_team_concurrency"),
        method="GET /v1/catalog -> economy.company.hitl_team_concurrency",
        unit="concurrent runs",
        description="How many qualification runs may run at once.",
    ),
    Fact(
        name="company.dsn_free_full_polls_per_window",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "dsn_free_full_polls_per_window"),
        method="GET /v1/catalog -> economy.company.dsn_free_full_polls_per_window",
        unit="polls",
        description="How many free cold-recovery polls fit in the DSN window.",
    ),
    Fact(
        name="company.dsn_window_ticks",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "dsn_window_ticks"),
        method="GET /v1/catalog -> economy.company.dsn_window_ticks",
        unit="ticks",
        description="The DSN metering window.",
    ),
    Fact(
        name="company.credit_line_post_orbit",
        source="/docs/actions",
        payload="text",
        extract=_scale(1_000_000.0)(
            _text_pattern(r"`\$1\.0M` base ceiling, `\$([\d.]+)M` post-orbit")
        ),
        method="GET /docs/actions -> the draw_credit row",
        unit="USD",
        description="The credit ceiling once the company has reached orbit.",
    ),
    Fact(
        name="company.credit_origination_fee",
        source="/docs/actions",
        payload="text",
        extract=_scale(0.01)(
            _text_pattern(r"`(\d+)%` origination fee \+ `0\.00015/tick` interest")
        ),
        method="GET /docs/actions -> the draw_credit row",
        unit="fraction",
        description="The fee charged when credit is drawn.",
    ),
    # -- market ----------------------------------------------------------
    Fact(
        name="market.bid_ask_spread",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "market", "bid_ask_spread"),
        method="GET /v1/catalog -> economy.market.bid_ask_spread",
        unit="fraction",
        description="The spread between the bid and the ask in the spot market.",
    ),
    Fact(
        name="market.impact_k_chemicals",
        source="/docs/physics",
        payload="text",
        extract=_text_pattern(r"AMM impact \(`k = ([\d.]+)` chemical propellants"),
        method="GET /docs/physics -> the terrestrial spot market paragraph",
        unit="fraction per tonne",
        description="The AMM impact coefficient for chemical propellants.",
    ),
    Fact(
        name="market.impact_k_metals",
        source="/docs/physics",
        payload="text",
        extract=_text_pattern(r"k = ([\d.]+)` xenon/metals/parts"),
        method="GET /docs/physics -> the terrestrial spot market paragraph",
        unit="fraction per tonne",
        description="The AMM impact coefficient for xenon, metals and parts.",
    ),
    Fact(
        name="market.clearing_fee_bps",
        source="/v1/market/macro",
        extract=lambda data: _json_path(data, "clearing_fee_bps"),
        method="GET /v1/market/macro -> clearing_fee_bps",
        unit="basis points",
        description="The fee taken on each P2P orderbook clearing.",
    ),
    Fact(
        name="market.batch_clearing_interval_ticks",
        source="/v1/market/macro",
        extract=lambda data: _json_path(data, "batch_clearing_interval_ticks"),
        method="GET /v1/market/macro -> batch_clearing_interval_ticks",
        unit="ticks",
        description="How often the P2P orderbook clears.",
    ),
    Fact(
        name="market.earth_import_markup",
        source="/v1/catalog",
        extract=lambda data: _json_path(data, "economy", "company", "earth_import_markup"),
        method="GET /v1/catalog -> economy.company.earth_import_markup",
        unit="multiplier",
        description="The markup applied to goods imported from Earth.",
    ),
    Fact(
        name="macro.demand_saturation",
        source="/docs/physics",
        payload="text",
        extract=_text_pattern(r"P\(Q_world\) = P_base / \(1\.0 \+ ([\d.]+) \* \(Q_world"),
        method="GET /docs/physics -> the export demand curves",
        unit="fraction",
        description="How fast the export price falls as world supply rises.",
    ),
    Fact(
        name="macro.base_price_beamed_energy",
        source="/v1/market/macro",
        extract=lambda data: _json_path(
            data, "macro_economy", "sectors", "beamed_energy", "base_price_usd"
        ),
        method="GET /v1/market/macro -> macro_economy.sectors.beamed_energy.base_price_usd",
        unit="USD per MWh",
        description="The base price of beamed energy.",
    ),
    Fact(
        name="macro.base_price_orbital_compute",
        source="/v1/market/macro",
        extract=lambda data: _json_path(
            data, "macro_economy", "sectors", "orbital_compute", "base_price_usd"
        ),
        method="GET /v1/market/macro -> macro_economy.sectors.orbital_compute.base_price_usd",
        unit="USD per PFLOP-tick",
        description="The base price of orbital compute.",
    ),
    Fact(
        name="macro.base_price_zero_g_manufacturing",
        source="/v1/market/macro",
        extract=lambda data: _json_path(
            data, "macro_economy", "sectors", "zero_g_manufacturing", "base_price_usd"
        ),
        method="GET /v1/market/macro -> macro_economy.sectors.zero_g_manufacturing.base_price_usd",
        unit="USD per tonne",
        description="The base price of zero-g manufacturing.",
    ),
    Fact(
        name="macro.base_price_rare_metals",
        source="/v1/market/macro",
        extract=lambda data: _json_path(
            data, "macro_economy", "sectors", "rare_metals", "base_price_usd"
        ),
        method="GET /v1/market/macro -> macro_economy.sectors.rare_metals.base_price_usd",
        unit="USD per tonne",
        description="The base price of rare metals.",
    ),
]


def facts_by_source() -> dict[str, list[Fact]]:
    """Group the facts by the endpoint they are extracted from."""
    grouped: dict[str, list[Fact]] = {}
    for fact in FACTS:
        grouped.setdefault(fact.source, []).append(fact)
    return grouped
