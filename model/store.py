"""Loading and saving the model's parameter store.

The store is the model's public face: a JSON file listing every parameter
with the observation that produced it. The isolation check reads it, the
agent loads it, and nothing else in the codebase is allowed to hold a number
that is not in it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .parameters import ParameterRegistry

DEFAULT_STORE_PATH = Path("model/state/parameters.json")
DEFAULT_JOURNAL_PATH = Path("observations/journal.jsonl")


def load_registry(path: Path | str = DEFAULT_STORE_PATH) -> ParameterRegistry:
    """Load the parameter store.

    A missing store is an error, not an empty registry: an agent with no
    provenanced parameters has no business making a move.
    """
    store = Path(path)
    if not store.is_file():
        raise FileNotFoundError(
            f"no parameter store at {store}; run scripts/build_parameter_store.py "
            "against a journal first"
        )
    payload = json.loads(store.read_text(encoding="utf-8"))
    parameters = payload.get("parameters") or []
    return ParameterRegistry.from_list(parameters)


def save_registry(
    registry: ParameterRegistry, path: Path | str = DEFAULT_STORE_PATH
) -> Path:
    """Write the parameter store."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "parameters": registry.to_list()}
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target


def load_journal(path: Path | str = DEFAULT_JOURNAL_PATH) -> list[dict[str, Any]]:
    """Every journal record, oldest first."""
    journal = Path(path)
    if not journal.is_file():
        return []
    records: list[dict[str, Any]] = []
    with journal.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if isinstance(payload, dict):
                records.append(payload)
    return records


def journal_ids(path: Path | str = DEFAULT_JOURNAL_PATH) -> set[str]:
    """The observation ids present in the journal."""
    return {
        str(record.get("id"))
        for record in load_journal(path)
        if record.get("id")
    }


def journal_records(
    path: Path | str = DEFAULT_JOURNAL_PATH,
) -> dict[str, dict[str, Any]]:
    """The journal keyed by observation id."""
    return {
        str(record["id"]): record
        for record in load_journal(path)
        if record.get("id")
    }
