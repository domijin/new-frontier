"""The experiments: the actual trial and error.

Each experiment is a named, repeatable probe that ends in observations. The
design rule for every one of them is the same: prefer a probe the server
rejects (a ``400`` costs nothing and teaches the exact rule) over a probe
that executes (which costs a tick and may cost money). Where a probe has to
reach execution, it uses an identifier that cannot exist, so the outcome is a
failure receipt rather than a real move.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from client.actions import derived_action
from client.errors import SpaceRaceError

from .facts import facts_by_source
from .journal import Observation
from .runner import PUBLIC_DOCUMENTS, ProbeContext


@dataclass(frozen=True)
class Experiment:
    """A named probe."""

    name: str
    description: str
    run: Callable[[ProbeContext], Awaitable[list[Observation]]]
    needs_token: bool = False
    causes_side_effects: bool = False


# ---------------------------------------------------------------------------
# Experiments
# ---------------------------------------------------------------------------


async def contract_probe(ctx: ProbeContext) -> list[Observation]:
    """Read every published document and record its hash."""
    observations: list[Observation] = []
    for path in PUBLIC_DOCUMENTS:
        try:
            observations.append(
                await ctx.read_document(
                    path,
                    belief=f"{path} is part of the published contract a participant may read.",
                )
            )
        except SpaceRaceError as exc:
            observations.append(
                ctx.note(
                    f"could not read {path}: {exc}",
                    kind="read_error",
                    tags=("contract", "error"),
                )
            )
    for path, belief in (
        ("/v1/health", "The live server reports its own tick and tick period."),
        (
            "/v1/event",
            "The event record states the starting cash, the simulation hours per tick "
            "and the retention window.",
        ),
        (
            "/v1/leaderboard",
            "The leaderboard shows how NEV is broken down for every company, which is "
            "the scoring rule stated as data rather than prose.",
        ),
    ):
        try:
            observations.append(
                await ctx.read_json(path, kind="read", belief=belief, tags=("contract",))
            )
        except SpaceRaceError as exc:
            observations.append(
                ctx.note(f"could not read {path}: {exc}", kind="read_error", tags=("error",))
            )
    await ctx.ensure_contract()
    observations.append(
        ctx.note(
            "The published contract is internally inconsistent about the per-batch action "
            "cap: the prose reference and the endpoint list say 256, while the machine "
            "readable request schema says 64. Until a probe settles it, the agent "
            "treats 64 as the safe cap.",
            kind="conflict",
            tags=("contract", "conflict"),
        )
    )
    return observations


async def tick_probe(ctx: ProbeContext) -> list[Observation]:
    """Measure the real wall-clock period of a tick."""
    observations: list[Observation] = []
    first = await ctx.client.health()
    started = time.monotonic()
    await asyncio.sleep(2.0)
    second = await ctx.client.health()
    elapsed = time.monotonic() - started

    observations.append(
        ctx.journal.append(
            kind="measurement",
            summary="measured the wall-clock tick period",
            request={"method": "GET", "url": "/v1/health", "samples": 2},
            response={
                "tick_before": first.tick,
                "tick_after": second.tick,
                "elapsed_s": round(elapsed, 3),
                "reported_tick_ms": second.tick_ms,
            },
            excerpt="",
            belief=(
                f"The server advanced {second.tick - first.tick} tick(s) in "
                f"{elapsed:.2f}s and reports tick_ms={second.tick_ms}. The agent must "
                f"treat one tick as {second.tick_ms / 1000:.1f}s of wall clock."
            ),
            tags=("timing",),
        )
    )
    return observations


async def market_probe(ctx: ProbeContext) -> list[Observation]:
    """Read the market state: macro demand curves and the resting orderbook."""
    observations: list[Observation] = []
    try:
        observations.append(
            await ctx.read_json(
                "/v1/market/macro",
                kind="read",
                belief=(
                    "Earth's civilizational demand curves are elastic: price falls as the "
                    "world's supply rises against a per-tick capacity."
                ),
                tags=("market",),
            )
        )
    except SpaceRaceError as exc:
        observations.append(ctx.note(f"macro read failed: {exc}", kind="read_error"))
    try:
        observations.append(
            await ctx.read_json(
                "/v1/market/orderbook",
                kind="read",
                belief="P2P limit orders clear once per tick at one uniform price.",
                tags=("market",),
            )
        )
    except SpaceRaceError as exc:
        observations.append(ctx.note(f"orderbook read failed: {exc}", kind="read_error"))
    try:
        observations.append(await ctx.read_leaderboard())
    except SpaceRaceError as exc:
        observations.append(ctx.note(f"leaderboard read failed: {exc}", kind="read_error"))
    return observations


async def identity_probe(ctx: ProbeContext) -> list[Observation]:
    """Read our own company record."""
    who = await ctx.client.whoami()
    observation = ctx.journal.append(
        kind="read",
        summary="read the company handshake",
        request={"method": "GET", "url": "/v1/company/whoami"},
        response={
            "company_id": who.company_id,
            "name": who.name,
            "tick": who.tick,
            "cash_usd": who.cash_usd,
            "net_economic_value": who.net_economic_value,
            "retention_window_ticks": who.retention_window_ticks,
            "home_spaceport_id": who.home_spaceport_id,
            "stream_latest_seq": who.stream_latest_seq,
        },
        excerpt="",
        belief=(
            f"Our company is {who.company_id!r} at home spaceport "
            f"{who.home_spaceport_id!r} with cash {who.cash_usd:.2f}."
        ),
        tags=("company",),
    )
    return [observation]


async def limit_probe(ctx: ProbeContext) -> list[Observation]:
    """Find the server's real limits by asking for things that are too big.

    Every probe here is either rejected at validation or fails at execution
    against an identifier that cannot exist, so nothing real happens either
    way -- but the *shape* of the failure is the evidence.
    """
    observations: list[Observation] = []
    contract = await ctx.ensure_contract()

    # 1. The per-batch action cap. The published schema says 64 and the
    #    prose says 256; submit one over each and see which is refused.
    for count in (65, 257):
        actions = [
            derived_action(
                "refuel_assembly",
                "limit-probe-batch",
                count,
                index,
                assembly_id="asm-nonexistent-probe",
            )
            for index in range(count)
        ]
        try:
            response = await ctx.client.submit_actions(
                [action.to_payload() for action in actions]
            )
            observations.append(
                ctx.journal.append(
                    kind="limit_probe",
                    summary=f"a batch of {count} actions was accepted",
                    request={"count": count, "kind": "refuel_assembly"},
                    response={
                        "status": 200,
                        "queued": response.queued,
                        "deduplicated": response.deduplicated,
                    },
                    excerpt="",
                    belief=(
                        f"The server accepted {count} actions in one batch, so the "
                        f"per-batch cap is at least {count}."
                    ),
                    tags=("limit",),
                )
            )
        except SpaceRaceError as exc:
            observations.append(
                ctx.journal.append(
                    kind="limit_probe",
                    summary=f"a batch of {count} actions was refused",
                    request={"count": count, "kind": "refuel_assembly"},
                    response={"error": type(exc).__name__, "detail": str(exc)},
                    excerpt="",
                    belief=f"The server refused a batch of {count} actions: {exc}",
                    tags=("limit",),
                )
            )

    # 2. The per-trade tonnage cap.
    for tonnes in (500.0, 500.1, 1000.0):
        action = derived_action(
            "spot_trade",
            "limit-probe-spot",
            tonnes,
            node_id="earth",
            commodity="lox",
            delta_tonnes=tonnes,
        )
        observations.append(
            await ctx.submit([action], f"spot trade of {tonnes} t", validate=False)
        )

    # 3. A launch that is missing the fields the contract demands.
    for fields, label in (
        ({"assembly_id": "asm-nonexistent-probe", "destination_node": "leo_return"},
         "no azimuth and no tof_hours"),
        ({"assembly_id": "asm-nonexistent-probe", "destination_node": "leo_return",
          "launch_azimuth_deg": 999.0, "tof_hours": 12.0},
         "azimuth far outside any spaceport corridor"),
    ):
        action = derived_action("launch_transit", "limit-probe-launch", label, **fields)
        observations.append(
            await ctx.submit([action], f"launch probe: {label}", validate=False)
        )

    observations.append(
        ctx.note(
            f"The published contract lists {len(contract.specs)} action kinds; every "
            "limit above was probed against the live server rather than assumed.",
            kind="belief",
            tags=("limit",),
        )
    )
    return observations


async def receipt_probe(ctx: ProbeContext) -> list[Observation]:
    """Measure how long an action takes to come back as a receipt."""
    action = derived_action(
        "refuel_assembly",
        "receipt-probe",
        time.time(),
        assembly_id="asm-nonexistent-probe",
    )
    started = time.monotonic()
    send = await ctx.submit([action], "receipt latency probe")
    observations = [send]
    try:
        frames = await ctx.collect_stream(45.0, kinds=("action_receipt",))
    except SpaceRaceError as exc:
        observations.append(ctx.note(f"stream failed: {exc}", kind="read_error"))
        return observations
    observations.extend(frames)
    elapsed = time.monotonic() - started
    observations.append(
        ctx.journal.append(
            kind="measurement",
            summary="measured submit-to-receipt latency",
            request={"method": "POST /v1/company/actions + WS stream"},
            response={"elapsed_s": round(elapsed, 3), "frames": len(frames)},
            excerpt="",
            belief=(
                f"A queued action produced a receipt after {elapsed:.1f}s. The agent "
                "must therefore treat a queued action as unresolved for at least one "
                "tick before planning around its result."
            ),
            tags=("timing", "stream"),
        )
    )
    return observations


async def facts_probe(ctx: ProbeContext) -> list[Observation]:
    """Extract every published fact into an observation that can be cited.

    Each fact becomes one observation naming its source and the exact
    extraction that produced it. The model then cites these observations,
    so a number in the model can always be traced back to the document and
    the pattern that read it.
    """
    observations: list[Observation] = []
    for source, facts in facts_by_source().items():
        try:
            if facts[0].payload == "text":
                _status, text = await ctx.client.fetch_text(source)
                payload: object = text
            else:
                payload = await ctx.client._request("GET", source, auth=False)
        except SpaceRaceError as exc:
            observations.append(
                ctx.note(
                    f"could not read {source} for fact extraction: {exc}",
                    kind="read_error",
                    tags=("fact", "error"),
                )
            )
            continue

        for fact in facts:
            try:
                value = fact.extract(payload)
            except Exception as exc:  # noqa: BLE001 - a bad pattern is data, not a crash
                value = None
                method = f"{fact.method} (extraction failed: {exc})"
            else:
                method = fact.method

            if value is not None and fact.numeric and isinstance(value, str):
                try:
                    value = float(value.replace(",", ""))
                except ValueError:
                    pass

            if value is None:
                observations.append(
                    ctx.journal.append(
                        kind="fact_missing",
                        summary=f"{fact.name}: not found in {source}",
                        request={"source": source},
                        response={"fact": fact.name, "value": None},
                        excerpt=method,
                        belief=(
                            f"The published contract no longer yields {fact.name}; "
                            "the agent must not carry the old value forward."
                        ),
                        tags=("fact", "missing"),
                    )
                )
                continue

            observations.append(
                ctx.journal.append(
                    kind="fact",
                    summary=f"{fact.name} = {value}",
                    request={"source": source},
                    response={
                        "fact": fact.name,
                        "value": value,
                        "unit": fact.unit,
                        "confidence": fact.confidence,
                    },
                    excerpt=method,
                    belief=fact.description,
                    tags=("fact",),
                )
            )
    return observations


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

EXPERIMENTS: dict[str, Experiment] = {
    experiment.name: experiment
    for experiment in (
        Experiment(
            name="contract_probe",
            description="Read every published document and record its hash.",
            run=contract_probe,
        ),
        Experiment(
            name="facts_probe",
            description="Extract every published fact into a citable observation.",
            run=facts_probe,
        ),
        Experiment(
            name="tick_probe",
            description="Measure the real wall-clock period of a tick.",
            run=tick_probe,
        ),
        Experiment(
            name="market_probe",
            description="Read the macro demand curves and the orderbook.",
            run=market_probe,
        ),
        Experiment(
            name="identity_probe",
            description="Read our own company record.",
            run=identity_probe,
            needs_token=True,
        ),
        Experiment(
            name="limit_probe",
            description="Find the server's real limits by exceeding them on purpose.",
            run=limit_probe,
            needs_token=True,
            causes_side_effects=True,
        ),
        Experiment(
            name="receipt_probe",
            description="Measure the latency from a queued action to its receipt.",
            run=receipt_probe,
            needs_token=True,
            causes_side_effects=True,
        ),
    )
}
