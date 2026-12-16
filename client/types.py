"""Typed models for the published Space Race wire contract.

Every model here mirrors a shape the server publishes: the nine
``CompanyStreamPacket`` kinds from ``/docs/protocol`` §5, the control frames
(``hello``, ``stream_lagged``), and the handful of HTTP bodies the client
uses. Payload models allow extra fields on purpose -- the server adds fields
between releases, and a client that rejects them would break for reasons that
have nothing to do with the game.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PacketKind = Literal[
    "action_receipt",
    "command_queued",
    "telemetry_pulse",
    "recon_geoscan",
    "assay_discovery",
    "flight_playback",
    "order_fill",
    "event",
    "dm_received",
]


class _Wire(BaseModel):
    """Base for wire models: tolerant of fields the server adds later."""

    model_config = ConfigDict(extra="allow")


# ---------------------------------------------------------------------------
# Stream envelopes and control frames
# ---------------------------------------------------------------------------


class HelloFrame(_Wire):
    """The first frame every WebSocket connection receives."""

    kind: Literal["hello"] = "hello"
    company_id: str
    current_tick: int
    home_spaceport_id: str | None = None
    stream_epoch: int = 0
    latest_seq: int = 0
    min_available_seq: int = 0
    retention_window_ticks: int | None = None
    buffer_evicted_before_seq: int | None = None
    buffer_evicted_before_tick: int | None = None


class StreamLaggedFrame(_Wire):
    """Sent when the consumer falls behind the broadcast channel."""

    kind: Literal["stream_lagged"] = "stream_lagged"
    skipped: int = 0
    latest_seq: int = 0
    min_available_seq: int = 0
    hint: str = ""


class StreamFrame(_Wire):
    """A data frame: ``{seq, tick, kind, data}``."""

    seq: int
    tick: int
    kind: str
    data: dict[str, Any] = Field(default_factory=dict)

    def payload(self) -> Any:
        """Parse ``data`` into the typed model for this frame's kind."""
        model = PAYLOAD_MODELS.get(self.kind)
        if model is None:
            return self.data
        return model.model_validate(self.data)


class StreamPage(_Wire):
    """The body of ``GET /v1/company/stream`` (HTTP cursor recovery)."""

    company_id: str | None = None
    current_tick: int | None = None
    stream_epoch: int = 0
    retention_window_ticks: int | None = None
    min_available_seq: int = 0
    latest_seq: int = 0
    buffer_evicted_before_seq: int | None = None
    buffer_evicted_before_tick: int | None = None
    has_more: bool = False
    packets: list[StreamFrame] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Packet payloads
# ---------------------------------------------------------------------------


class ActionReceipt(_Wire):
    """``action_receipt`` -- the actual outcome of a queued action."""

    company_id: str | None = None
    ok: bool = True
    summary: str = ""
    created_id: str | None = None
    tick: int | None = None
    command_id: str | None = None
    target_node: str | None = None
    queued_for_pass_tick: int | None = None
    execute_tick: int | None = None


class CommandQueued(_Wire):
    """``command_queued`` -- an off-Earth action waiting for a pass window."""

    command_id: str | None = None
    target_node: str | None = None
    queued_tick: int | None = None
    queued_for_pass_tick: int | None = None
    execute_tick: int | None = None


class HomeWeather(_Wire):
    """Live synoptic conditions at the company's home spaceport."""

    spaceport_id: str | None = None
    wind_shear_ms: float = 0.0
    cloud_cover: float = 0.0
    lightning_risk: float = 0.0
    clearance: str = "clear"
    next_clear_eta_ticks: int = 0


class AssemblyTelemetry(_Wire):
    """One assembly's slice of a telemetry pulse."""

    assembly_id: str | None = None
    label: str | None = None
    blueprint_id: str | None = None
    node_id: str | None = None
    in_transit: bool = False
    link_tier: str | None = None
    health: float | None = None
    health_bucket: str | None = None
    battery_kwh: float | None = None
    fuel_t: float | None = None
    power_ratio: float | None = None
    bus_temp_k: float | None = None
    alive: bool | None = None
    power_ok: bool | None = None
    fault_flag: bool | None = None
    has_fault: bool | None = None
    next_pass_tick: int | None = None
    status: str | None = None


class TelemetryPulse(_Wire):
    """``telemetry_pulse`` -- once per tick, the company's KPI snapshot."""

    tick: int = 0
    cash: float = 0.0
    credit_debt: float = 0.0
    beamed_power_revenue_usd: float = 0.0
    orbital_compute_revenue_usd: float = 0.0
    home_spaceport_id: str | None = None
    home_weather: HomeWeather | None = None
    in_transit_count: int = 0
    command_queue_len: int = 0
    assemblies: list[AssemblyTelemetry] = Field(default_factory=list)


class GeoScanCell(_Wire):
    """One cell of a surface swath."""

    body_id: str | None = None
    lat_deg: float = 0.0
    lon_deg: float = 0.0
    scanned_tick: int | None = None
    noise_sigma: float | None = None
    grades: dict[str, float] = Field(default_factory=dict)
    terrain_slope_deg: float | None = None
    boulder_hazard: float | None = None
    horizon_sun_mask: float | None = None
    co2_atm_available: bool | None = None


class ReconGeoscan(_Wire):
    """``recon_geoscan`` -- buffered swath cells flushed down during a pass."""

    body_id: str | None = None
    pass_bandwidth_kbps: float | None = None
    cells_count: int = 0
    cells: list[GeoScanCell] = Field(default_factory=list)


class AssayDiscovery(_Wire):
    """``assay_discovery`` -- a node's survey level advanced and downlinked."""

    node_id: str | None = None
    survey_level: int | None = None
    direct_survey: bool | None = None
    revealed_deposits: dict[str, float] = Field(default_factory=dict)
    discovered_quirk: str | None = None


class FlightPlayback(_Wire):
    """``flight_playback`` -- a live RK4 flight downlinked over a pass."""

    id: str | None = None
    tick: int | None = None
    company_id: str | None = None
    company_name: str | None = None
    assembly_id: str | None = None
    assembly_label: str | None = None
    body_id: str | None = None
    from_node: str | None = None
    to_node: str | None = None
    phase: str | None = None
    outcome: str | None = None
    diagnostic: str | None = None
    flight_time_s: float | None = None
    peak_q_pa: float | None = None
    peak_mach: float | None = None
    peak_g_load: float | None = None
    peak_heat_wm2: float | None = None
    achieved_apoapsis_m: float | None = None
    achieved_periapsis_m: float | None = None
    booster_recovered: bool | None = None
    booster_touchdown_ms: float | None = None
    booster_pad_error_m: float | None = None
    delta_v_expended_ms: float | None = None
    propellant_used_t: float | None = None
    propellant_remaining_t: float | None = None
    events: list[str] = Field(default_factory=list)


class OrderFill(_Wire):
    """``order_fill`` -- a resting limit order filled in the batch clearing."""

    id: str | None = None
    tick: int | None = None
    node_id: str | None = None
    commodity: str | None = None
    buyer_id: str | None = None
    seller_id: str | None = None
    price: float = 0.0
    quantity: float = 0.0


class EventPacket(_Wire):
    """``event`` -- a company-targeted or private alert."""

    tick: int | None = None
    company_id: str | None = None
    severity: str | None = None
    category: str | None = None
    message: str = ""


class DmReceived(_Wire):
    """``dm_received`` -- a private inter-company direct message."""

    id: str | None = None
    tick: int | None = None
    sender_id: str | None = None
    recipient_id: str | None = None
    topic: str | None = None
    body: str = ""


PAYLOAD_MODELS: dict[str, type[_Wire]] = {
    "action_receipt": ActionReceipt,
    "command_queued": CommandQueued,
    "telemetry_pulse": TelemetryPulse,
    "recon_geoscan": ReconGeoscan,
    "assay_discovery": AssayDiscovery,
    "flight_playback": FlightPlayback,
    "order_fill": OrderFill,
    "event": EventPacket,
    "dm_received": DmReceived,
}

#: The nine data packet kinds published by ``/docs/protocol`` §5.
PACKET_KINDS: tuple[str, ...] = tuple(PAYLOAD_MODELS)


# ---------------------------------------------------------------------------
# HTTP bodies
# ---------------------------------------------------------------------------


class ActionsResponse(_Wire):
    """``POST /v1/company/actions`` -- enqueue confirmation only."""

    ok: bool = True
    company_id: str | None = None
    queued: int = 0
    deduplicated: bool = False


class WsTicket(_Wire):
    """``POST /v1/company/ws-ticket`` -- a single-use, 60 s ticket."""

    ok: bool = True
    ticket: str
    expires_in_seconds: int = 60
    scope: str | None = None


class Health(_Wire):
    """``GET /v1/health``."""

    status: str = "ok"
    world_id: str | None = None
    tick: int = 0
    default_match_ticks: int = 0
    tick_ms: int = 0
    paused: bool = False
    registration_locked: bool = False
    companies: int = 0


class EventInfo(_Wire):
    """``GET /v1/event`` -- match metadata."""

    title: str | None = None
    tagline: str | None = None
    world_name: str | None = None
    date: str | None = None
    starting_cash: float = 0.0
    sim_hours_per_tick: float = 0.0
    retention_window_ticks: int | None = None
    default_match_ticks: int = 0
    paused: bool = False
    persistent_mode: bool = True
    registration_locked: bool = False
    submissions_locked: bool = False
    site_password_enabled: bool = False
    total_companies: int = 0
    enrolled_teams: int = 0
    submission_endpoint: str | None = None
    submission_asks: dict[str, Any] = Field(default_factory=dict)
    docs_urls: dict[str, str] = Field(default_factory=dict)


class WhoAmI(_Wire):
    """``GET /v1/company/whoami`` -- the zero-cost handshake."""

    company_id: str | None = None
    name: str | None = None
    tick: int = 0
    cash_usd: float = 0.0
    net_economic_value: float = 0.0
    physical_off_earth_assets_value: float = 0.0
    beamed_power_revenue_usd: float = 0.0
    orbital_compute_revenue_usd: float = 0.0
    connected: bool = False
    retention_window_ticks: int | None = None
    home_spaceport_id: str | None = None
    home_spaceport: dict[str, Any] | None = None
    stream_latest_seq: int = 0


class LeaderboardRow(_Wire):
    """One row of the NEV leaderboard."""

    rank: int = 0
    score: dict[str, Any] = Field(default_factory=dict)


class Leaderboard(_Wire):
    """``GET /v1/leaderboard``."""

    tick: int = 0
    axis: str | None = None
    epoch_index: int | None = None
    epoch_length_ticks: int | None = None
    epoch_start_tick: int | None = None
    available_axes: list[str] = Field(default_factory=list)
    leaderboard: list[LeaderboardRow] = Field(default_factory=list)
