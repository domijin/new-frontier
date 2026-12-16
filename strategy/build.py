"""What to build.

The opening move of a company is not obvious from the contract alone: the
starter launcher's propellant type is not published, so the agent has to
read its own company state before it can fuel anything. The strategy says so
explicitly rather than guessing, and asks for what it needs.
"""

from __future__ import annotations

from typing import Any

from model.rules import Rules
from model.world import WorldState

from .context import StrategyContext
from .decision import Decision

#: The module set for a first off-Earth asset: something that makes power,
#: something that stores it, and a frame to hold them.
FIRST_ORBITAL_MODULES = ("frame_orbital", "solar_array", "battery_bank")


def propose_builds(
    world: WorldState, rules: Rules, context: StrategyContext
) -> list[Decision]:
    """Decide what, if anything, to build."""
    decisions: list[Decision] = []

    if world.off_earth_assemblies():
        # Something is already off Earth; new construction is a second-order
        # question compared with keeping the first asset alive.
        return decisions

    spaceport = context.spaceport()
    if not spaceport:
        return [
            Decision(
                kind="keep",
                rationale=(
                    "The home spaceport is unknown, so the build cost and the launch "
                    "corridor cannot be computed; read the company state first."
                ),
                citations=["context.home_spaceport_id"],
                confidence=0.2,
            )
        ]

    cost = context.build_cost(list(FIRST_ORBITAL_MODULES))
    cash_floor = float(rules.company["starting_cash"]) * 0.25

    if world.cash - cost < cash_floor:
        decisions.append(
            Decision(
                kind="keep",
                rationale=(
                    f"Building the first orbital asset costs about {cost:,.0f}, which "
                    f"would take the cash reserve below the {cash_floor:,.0f} floor; "
                    "hold off and earn first."
                ),
                citations=["company.starting_cash", "cap.cash_floor"],
                confidence=0.6,
            )
        )
        return decisions

    decisions.append(
        Decision(
            kind="build",
            rationale=(
                "Cash builds are only possible on Earth, so the first off-Earth asset "
                "is built at the home spaceport and launched afterwards."
            ),
            action={
                "kind": "register_blueprint",
                "name": "NF-Orbital-1",
                "frame": "frame_orbital",
                "modules": list(FIRST_ORBITAL_MODULES),
            },
            citations=["catalog.modules", "cap.blueprints"],
            expected_nev_delta=0.0,
            confidence=0.6,
            cost=0.0,
        )
    )

    decisions.append(
        Decision(
            kind="build",
            rationale=(
                f"Build the orbital asset on the ground at {spaceport.get('id')} for "
                f"about {cost:,.0f}; off-Earth construction would need a fabricator "
                "and a physical bill of materials the company does not have yet."
            ),
            action={
                "kind": "build_assembly",
                "blueprint_id": "NF-Orbital-1",
                "node_id": spaceport.get("id"),
                "use_local_fabrication": False,
                "label": "NF-Orbital-1",
            },
            citations=["catalog.modules.import_cost", "company.starting_cash"],
            expected_nev_delta=0.0,
            confidence=0.6,
            cost=cost,
            risks=[
                "the blueprint id may differ from the name given at registration",
                "the build must happen at an Earth spaceport to be paid in cash",
            ],
        )
    )

    decisions.append(
        Decision(
            kind="keep",
            rationale=(
                "The starter launcher's propellant type is not published anywhere in "
                "the contract, so the agent will not buy fuel until it has read the "
                "company state and knows which propellant the vehicle burns."
            ),
            citations=["context.launcher_unknown"],
            confidence=0.9,
        )
    )

    return decisions
