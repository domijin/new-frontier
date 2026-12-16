"""Repository isolation checks.

This package holds the machinery that proves the repository stayed black-box:
no copy of the private game-server internals, and every model parameter
carrying a provenance record that resolves to a recorded observation.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "Violation",
    "forbidden_identifiers",
    "scan",
    "scan_provenance",
]


def __getattr__(name: str) -> Any:
    """Lazily re-export the scanner API.

    Imported lazily so that ``python -m isolation.scanner`` does not import
    the submodule twice (which Python warns about).
    """
    if name in __all__:
        from . import scanner

        return getattr(scanner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
