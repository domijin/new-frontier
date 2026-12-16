"""The play: what to build, launch, trade and keep.

Each decision carries its reasoning and the parameters it rests on, so a plan
can be read by a human and audited against the model. A decision is a
proposal, not an action: the agent only turns it into an action after the
local replay has accepted it.
"""

from __future__ import annotations

from .decision import Decision
from .plan import Plan

__all__ = ["Decision", "Plan"]
