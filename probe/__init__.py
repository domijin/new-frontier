"""The trial-and-error harness.

The probe package is how this agent learns: it issues actions, reads receipts,
watches the stream and the leaderboard, and writes down what it sent, what
came back, and what it now believes. The journal it writes is append-only
and hash-chained, so the record of how a belief was formed cannot be quietly
rewritten later.
"""

from __future__ import annotations

from .journal import Observation, ObservationJournal

__all__ = ["Observation", "ObservationJournal"]
