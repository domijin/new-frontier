"""The internal model: what the agent believes the game is.

Every number the agent uses lives in a parameter with a provenance record
naming the observation that produced it. Nothing in this package is allowed
to assert a fact about the game without pointing at the evidence -- the
registry refuses to hold a parameter whose provenance is incomplete, and the
isolation check refuses to let the package ship without one.

The model is also the test ground: a plan is replayed against it before
anything is sent to the server, so a bad plan costs a local error message
rather than a tick.
"""

from __future__ import annotations

from .parameters import Parameter, ParameterRegistry
from .provenance import Provenance, ProvenanceError, ProvenanceKind
from .replay import Replay, ReplayResult, ReplayViolation
from .rules import CapRules, MarketRules, Rules, ScoringRules, TimeRules, build_rules
from .world import WorldState

__all__ = [
    "CapRules",
    "MarketRules",
    "Parameter",
    "ParameterRegistry",
    "Provenance",
    "ProvenanceError",
    "ProvenanceKind",
    "Replay",
    "ReplayResult",
    "ReplayViolation",
    "Rules",
    "ScoringRules",
    "TimeRules",
    "WorldState",
    "build_rules",
]
