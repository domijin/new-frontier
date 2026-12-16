#!/usr/bin/env python3
"""Build the model's parameter store from the observation journal.

The store is not written by hand. It is derived from the journal: every
parameter cites the observation that produced it, and that observation
records the endpoint and the extraction method. If the server changes a
number, the fact extraction stops matching, the fact observation becomes a
``fact_missing`` record, and the parameter disappears from the store instead
of quietly going stale.

    python scripts/build_parameter_store.py --journal observations/journal.jsonl
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from model.parameters import Parameter, ParameterRegistry  # noqa: E402
from model.provenance import Provenance, ProvenanceKind  # noqa: E402
from model.store import DEFAULT_JOURNAL_PATH, DEFAULT_STORE_PATH, load_journal  # noqa: E402
from probe.facts import FACTS  # noqa: E402

#: Prefixes that make a fact a model parameter. Everything else is context
#: that is recorded in the journal but does not become a rule.
PARAMETER_PREFIXES = ("time.", "cap.", "scoring.", "market.", "macro.", "company.")


def build(
    journal_path: Path = DEFAULT_JOURNAL_PATH, store_path: Path = DEFAULT_STORE_PATH
) -> tuple[ParameterRegistry, list[str]]:
    """Build the registry from the journal."""
    records = load_journal(journal_path)
    facts: dict[str, dict] = {}
    for record in records:
        if record.get("kind") != "fact":
            continue
        name = str((record.get("response") or {}).get("fact", ""))
        if name:
            facts[name] = record  # the latest observation of a fact wins

    registry = ParameterRegistry()
    problems: list[str] = []

    for fact in FACTS:
        if not fact.name.startswith(PARAMETER_PREFIXES):
            continue
        record = facts.get(fact.name)
        if record is None:
            problems.append(f"{fact.name}: no fact observation in the journal")
            continue
        value = (record.get("response") or {}).get("value")
        if value is None:
            problems.append(f"{fact.name}: the fact observation has no value")
            continue
        provenance = Provenance(
            kind=ProvenanceKind.CONTRACT_DOC,
            observation_id=str(record.get("id", "")),
            citation=str((record.get("request") or {}).get("source", "")),
            method=str(record.get("excerpt", "")),
            confidence=float((record.get("response") or {}).get("confidence", 0.9)),
            observed_at=str(record.get("ts", "")),
            notes=fact.description,
        )
        registry.add(
            Parameter(
                name=fact.name,
                value=value,
                unit=fact.unit,
                description=fact.description,
                provenance=provenance,
            )
        )

    return registry, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", default=str(DEFAULT_JOURNAL_PATH))
    parser.add_argument("--store", default=str(DEFAULT_STORE_PATH))
    parser.add_argument("--strict", action="store_true", help="fail on any missing fact")
    args = parser.parse_args(argv)

    registry, problems = build(Path(args.journal), Path(args.store))
    if problems:
        for problem in problems:
            print(f"missing: {problem}", file=sys.stderr)
        if args.strict:
            return 1

    from model.store import save_registry

    save_registry(registry, Path(args.store))
    print(f"wrote {len(registry)} parameters to {args.store}")
    if problems:
        print(f"({len(problems)} fact(s) missing from the journal)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
