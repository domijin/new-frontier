"""Black-box isolation scanner for this repository.

The point of this repository is that it was written *without* looking at the
game server's private implementation: everything the agent knows came from
the server's published contract and from black-box probing of the live API.
That claim is only worth anything if it is mechanically enforced, so this
module fails the build when:

1. The repository contains a copy of the private server's internals -- its
   internal package identifiers, its private blueprint filenames, a vendored
   copy of its sources, or a copy of its source-manifest (including the
   sha256 digests such a manifest carries).
2. The ``model`` package holds a parameter that has no provenance record, or
   whose provenance points at an observation that is not in the journal.

Design note -- why the forbidden strings are built from fragments
-----------------------------------------------------------------
This file must not contain the literal strings it searches for. If it did, the
scanner would need to exempt itself (and every other rule file) from the
scan, and a rule with a hole cut for its own definition is a rule that can be
defeated by parking a copy next to it. Assembling the strings at import time
keeps the scan total: every file in the repository, this one included, is
checked with exactly the same rules.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

# ---------------------------------------------------------------------------
# Forbidden identifiers
# ---------------------------------------------------------------------------

_ID_FRAGMENTS: tuple[tuple[str, ...], ...] = (
    ("space", "_y_", "sim"),
    ("proxy", ".", "economy"),
    ("proxy", ".", "contracts"),
    ("proxy", ".", "market"),
    ("proxy", "/", "economy"),
    ("proxy", "/", "contracts"),
    ("proxy", "/", "market"),
)


def forbidden_identifiers() -> list[str]:
    """Literal strings that must never appear anywhere in this repository."""
    return ["".join(parts) for parts in _ID_FRAGMENTS]


# ---------------------------------------------------------------------------
# Forbidden path shapes
# ---------------------------------------------------------------------------

#: Tuples of path segments that must not appear consecutively in any path.
#: A one-element tuple matches a single path segment anywhere in the path.
_PATH_RULES: tuple[tuple[str, ...], ...] = (
    ("".join(("space", "_y_", "sim")),),
    ("proxy", "economy"),
    ("proxy", "contracts"),
    ("proxy", "market"),
)

#: Private blueprint/design-document filename stems that must not be vendored.
_BLUEPRINT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^00-" + r"replica-" + r"blueprint"),
    re.compile(r"^0[0-9]+-" + r".*-" + r"official"),
    re.compile(r"^11-" + r".*-" + r"build-" + r"spec"),
    re.compile(r"^11-build-spec"),
)

#: Filenames that look like a vendored source manifest.
_MANIFEST_NAME_RE = re.compile(r"manifest", re.IGNORECASE)

#: JSON keys that hold a digest map in a source manifest.
_MANIFEST_JSON_KEYS = frozenset(
    {"digests", "source_manifest", "file_digests", "source_files", "sources"}
)

_SHA256_RE = re.compile(r"\b[0-9a-f]{64}\b")

#: The denylist file itself holds digests, so it is exempt from the
#: "digest appears in the repository" rule (and only from that rule).
DENYLIST_RELPATH = "isolation/denylist.json"

#: Where the model keeps its parameter store, and where the journal lives.
PARAMETER_STORE_RELPATH = "model/state/parameters.json"
JOURNAL_RELPATH = "observations/journal.jsonl"

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".tox",
        "build",
        "dist",
    }
)
_SKIP_SUFFIXES = frozenset({".pyc", ".pyo", ".so", ".dylib", ".dll", ".class", ".jar"})

_MAX_SCAN_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class Violation:
    """One isolation breach."""

    rule: str
    path: str
    detail: str

    def __str__(self) -> str:  # pragma: no cover - formatting only
        return f"[{self.rule}] {self.path}: {self.detail}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _iter_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix in _SKIP_SUFFIXES:
                continue
            if path.is_symlink():
                continue
            yield path


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:  # pragma: no cover - defensive
        return str(path)


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > _MAX_SCAN_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:  # pragma: no cover - defensive
        return None
    if b"\x00" in raw[:8192]:
        return None  # binary
    return raw.decode("utf-8", errors="replace")


def _read_json(path: Path) -> Any:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _read_jsonl(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    text = _read_text(path)
    if text is None:
        return
    for lineno, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield lineno, record


def load_denylist(root: Path) -> set[str]:
    """Digests that must never appear in the repository (from the denylist)."""
    data = _read_json(root / DENYLIST_RELPATH)
    if not isinstance(data, dict):
        return set()
    digests = data.get("manifest_digests") or []
    if not isinstance(digests, list):
        return set()
    return {str(d).strip().lower() for d in digests if isinstance(d, str) and d.strip()}


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def _rule_identifier_in_content(root: Path, path: Path, text: str) -> list[Violation]:
    rel = _rel(root, path)
    hits = [ident for ident in forbidden_identifiers() if ident in text]
    if not hits:
        return []
    return [
        Violation(
            "content.private_identifier",
            rel,
            f"contains private server identifier {hits[0]!r}",
        )
    ]


def _rule_blueprint_in_content(root: Path, path: Path, text: str) -> list[Violation]:
    rel = _rel(root, path)
    out: list[Violation] = []
    for line in text.splitlines():
        stripped = line.strip().strip("\"'`,;()[]{}<>")
        stem = stripped.rsplit(".", 1)[0]
        for pattern in _BLUEPRINT_PATTERNS:
            if pattern.search(stem):
                out.append(
                    Violation(
                        "content.private_blueprint_name",
                        rel,
                        f"references private blueprint/design document {stem!r}",
                    )
                )
                break
    return out


def _rule_vendored_path(root: Path, path: Path) -> list[Violation]:
    rel = _rel(root, path)
    parts = rel.split("/")
    for rule in _PATH_RULES:
        span = len(rule)
        for i in range(len(parts) - span + 1):
            if tuple(parts[i : i + span]) == rule:
                return [
                    Violation(
                        "path.vendored_server_source",
                        rel,
                        f"path contains private server package path {'/'.join(rule)!r}",
                    )
                ]
    return []


def _rule_blueprint_filename(root: Path, path: Path) -> list[Violation]:
    rel = _rel(root, path)
    stem = path.name.rsplit(".", 1)[0]
    for pattern in _BLUEPRINT_PATTERNS:
        if pattern.search(stem):
            return [
                Violation(
                    "path.private_blueprint_file",
                    rel,
                    f"filename matches private blueprint/design document {stem!r}",
                )
            ]
    return []


def _rule_manifest_file(root: Path, path: Path) -> list[Violation]:
    rel = _rel(root, path)
    if _MANIFEST_NAME_RE.search(path.name):
        return [
            Violation(
                "path.vendored_manifest",
                rel,
                "filename looks like a vendored source manifest",
            )
        ]
    parts = rel.split("/")
    for i in range(len(parts) - 1):
        if parts[i] == "proxy" and "manifest" in parts[i + 1].lower():
            return [
                Violation(
                    "path.vendored_manifest",
                    rel,
                    "filename looks like a vendored source manifest",
                )
            ]
    return []


def _rule_manifest_structure(root: Path, path: Path) -> list[Violation]:
    """Catch a vendored manifest by its shape, not only by its name."""
    rel = _rel(root, path)
    if path.suffix.lower() != ".json":
        return []
    data = _read_json(path)
    if not isinstance(data, dict):
        return []
    for key in _MANIFEST_JSON_KEYS:
        value = data.get(key)
        if isinstance(value, dict) and any(
            isinstance(v, str) and _SHA256_RE.fullmatch(v.strip().lower()) for v in value.values()
        ):
            return [
                Violation(
                    "content.source_manifest_digests",
                    rel,
                    f"JSON carries a sha256 digest map under {key!r}",
                )
            ]
        if isinstance(value, list) and any(
            isinstance(v, str) and _SHA256_RE.fullmatch(v.strip().lower()) for v in value
        ):
            return [
                Violation(
                    "content.source_manifest_digests",
                    rel,
                    f"JSON carries a sha256 digest list under {key!r}",
                )
            ]
    return []


def _rule_denied_digest(root: Path, path: Path, text: str, denied: set[str]) -> list[Violation]:
    rel = _rel(root, path)
    if rel == DENYLIST_RELPATH:
        return []
    for digest in _SHA256_RE.findall(text):
        if digest in denied:
            return [
                Violation(
                    "content.denied_manifest_digest",
                    rel,
                    f"contains denied source-manifest digest {digest}",
                )
            ]
    return []


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------


def scan(root: Path | str = ".", *, include_provenance: bool = True) -> list[Violation]:
    """Scan a repository tree for isolation breaches."""
    root = Path(root).resolve()
    denied = load_denylist(root)
    violations: list[Violation] = []

    for path in _iter_files(root):
        violations.extend(_rule_vendored_path(root, path))
        violations.extend(_rule_blueprint_filename(root, path))
        violations.extend(_rule_manifest_file(root, path))
        violations.extend(_rule_manifest_structure(root, path))

        text = _read_text(path)
        if text is None:
            continue
        violations.extend(_rule_identifier_in_content(root, path, text))
        violations.extend(_rule_blueprint_in_content(root, path, text))
        violations.extend(_rule_denied_digest(root, path, text, denied))

    if include_provenance:
        violations.extend(scan_provenance(root))
    return violations


def scan_provenance(root: Path | str = ".") -> list[Violation]:
    """Check that every model parameter carries a resolvable provenance record."""
    root = Path(root).resolve()
    violations: list[Violation] = []

    store_path = root / PARAMETER_STORE_RELPATH
    if not store_path.is_file():
        return [
            Violation(
                "provenance.parameter_store_missing",
                PARAMETER_STORE_RELPATH,
                "the model must publish its parameter store with provenance records",
            )
        ]

    journal_path = root / JOURNAL_RELPATH
    observation_ids: set[str] = set()
    if not journal_path.is_file():
        violations.append(
            Violation(
                "provenance.journal_missing",
                JOURNAL_RELPATH,
                "no observation journal, so no parameter can be provenanced",
            )
        )
    else:
        for _lineno, record in _read_jsonl(journal_path):
            ident = record.get("id")
            if isinstance(ident, str) and ident:
                observation_ids.add(ident)

    data = _read_json(store_path)
    if not isinstance(data, dict):
        return violations + [
            Violation(
                "provenance.parameter_store_unreadable",
                PARAMETER_STORE_RELPATH,
                "parameter store is not a JSON object",
            )
        ]

    parameters = data.get("parameters")
    if not isinstance(parameters, list) or not parameters:
        return violations + [
            Violation(
                "provenance.no_parameters",
                PARAMETER_STORE_RELPATH,
                "parameter store declares no parameters",
            )
        ]

    for index, parameter in enumerate(parameters):
        if not isinstance(parameter, dict):
            violations.append(
                Violation(
                    "provenance.parameter_malformed",
                    PARAMETER_STORE_RELPATH,
                    f"parameter at index {index} is not an object",
                )
            )
            continue

        name = parameter.get("name")
        label = name if isinstance(name, str) and name else f"index {index}"
        if not isinstance(name, str) or not name:
            violations.append(
                Violation(
                    "provenance.parameter_unnamed",
                    PARAMETER_STORE_RELPATH,
                    f"parameter at index {index} has no name",
                )
            )
        if "value" not in parameter:
            violations.append(
                Violation(
                    "provenance.parameter_valueless",
                    PARAMETER_STORE_RELPATH,
                    f"parameter {label!r} has no value",
                )
            )

        provenance = parameter.get("provenance")
        if not isinstance(provenance, dict):
            violations.append(
                Violation(
                    "provenance.missing_record",
                    PARAMETER_STORE_RELPATH,
                    f"parameter {label!r} has no provenance record",
                )
            )
            continue

        observation_id = provenance.get("observation_id")
        if not isinstance(observation_id, str) or not observation_id.strip():
            violations.append(
                Violation(
                    "provenance.missing_observation",
                    PARAMETER_STORE_RELPATH,
                    f"parameter {label!r} has no observation id in its provenance",
                )
            )
        elif observation_ids and observation_id not in observation_ids:
            violations.append(
                Violation(
                    "provenance.unresolved_observation",
                    PARAMETER_STORE_RELPATH,
                    f"parameter {label!r} cites observation {observation_id!r}, "
                    "which is not in the journal",
                )
            )

        if not provenance.get("citation"):
            violations.append(
                Violation(
                    "provenance.missing_citation",
                    PARAMETER_STORE_RELPATH,
                    f"parameter {label!r} has no citation",
                )
            )
        if not provenance.get("method"):
            violations.append(
                Violation(
                    "provenance.missing_method",
                    PARAMETER_STORE_RELPATH,
                    f"parameter {label!r} does not say how it was derived",
                )
            )
    return violations


# ---------------------------------------------------------------------------
# Self test -- proof that the rules actually fire
# ---------------------------------------------------------------------------


def _fixture_identifiers() -> list[str]:
    return forbidden_identifiers()


def _fixture_blueprint_names() -> list[str]:
    return [
        "00-" + "replica-" + "blueprint" + ".md",
        "01-" + "frame-" + "official" + ".md",
        "11-" + "build-" + "spec" + ".md",
    ]


def _plant(root: Path, relpath: str, content: str) -> None:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _clean_fixture_repo(root: Path) -> None:
    """A miniature repository that passes every rule."""
    _plant(
        root,
        PARAMETER_STORE_RELPATH,
        json.dumps(
            {
                "parameters": [
                    {
                        "name": "fixture.parameter",
                        "value": 1,
                        "provenance": {
                            "observation_id": "obs-000001",
                            "citation": "https://example.invalid/doc",
                            "method": "fixture",
                        },
                    }
                ]
            }
        ),
    )
    _plant(
        root,
        JOURNAL_RELPATH,
        json.dumps({"id": "obs-000001", "kind": "contract_doc"}) + "\n",
    )


def _fixtures() -> list[tuple[str, str, Any]]:
    """(name, expected rule, callable(root) -> None) triples."""
    fixtures: list[tuple[str, str, Any]] = []

    def ident_content(root: Path) -> None:
        _plant(root, "vendor/economy.py", "import " + _fixture_identifiers()[0] + "\n")

    def ident_dotted(root: Path) -> None:
        _plant(root, "notes.md", "see " + _fixture_identifiers()[2] + " for details\n")

    def vendored_pkg(root: Path) -> None:
        _plant(root, "vendor/" + _fixture_identifiers()[0] + "/core.py", "x = 1\n")

    def vendored_proxy(root: Path) -> None:
        _plant(root, "vendor/" + "proxy" + "/" + "economy" + "/pricing.py", "x = 1\n")

    def blueprint_file(root: Path) -> None:
        _plant(root, "docs/" + _fixture_blueprint_names()[0], "# private\n")

    def blueprint_official(root: Path) -> None:
        _plant(root, "docs/" + _fixture_blueprint_names()[1], "# private\n")

    def blueprint_spec(root: Path) -> None:
        _plant(root, "docs/" + _fixture_blueprint_names()[2], "# private\n")

    def manifest_file(root: Path) -> None:
        _plant(
            root,
            "docs/proxy/manifest.json",
            json.dumps({"digests": {"core.py": "a" * 64}}),
        )

    def manifest_shape(root: Path) -> None:
        _plant(
            root,
            "bundle/index.json",
            json.dumps({"digests": {"core.py": "b" * 64}}),
        )

    def denied_digest(root: Path) -> None:
        (root / "isolation").mkdir(parents=True, exist_ok=True)
        (root / "isolation" / "denylist.json").write_text(
            json.dumps({"manifest_digests": ["c" * 64]}), encoding="utf-8"
        )
        _plant(root, "notes.md", "digest " + "c" * 64 + "\n")

    def param_no_provenance(root: Path) -> None:
        _plant(
            root,
            PARAMETER_STORE_RELPATH,
            json.dumps({"parameters": [{"name": "cap.actions", "value": 64}]}),
        )

    def param_unresolved(root: Path) -> None:
        _plant(
            root,
            PARAMETER_STORE_RELPATH,
            json.dumps(
                {
                    "parameters": [
                        {
                            "name": "cap.actions",
                            "value": 64,
                            "provenance": {
                                "observation_id": "obs-does-not-exist",
                                "citation": "https://example.invalid",
                                "method": "made up",
                            },
                        }
                    ]
                }
            ),
        )

    def param_no_store(root: Path) -> None:
        (root / PARAMETER_STORE_RELPATH).unlink()

    fixtures += [
        ("identifier in source", "content.private_identifier", ident_content),
        ("dotted identifier in notes", "content.private_identifier", ident_dotted),
        ("vendored package directory", "path.vendored_server_source", vendored_pkg),
        ("vendored proxy package", "path.vendored_server_source", vendored_proxy),
        ("private blueprint filename", "path.private_blueprint_file", blueprint_file),
        ("official blueprint filename", "path.private_blueprint_file", blueprint_official),
        ("build-spec filename", "path.private_blueprint_file", blueprint_spec),
        ("vendored manifest path", "path.vendored_manifest", manifest_file),
        ("manifest digest map", "content.source_manifest_digests", manifest_shape),
        ("denied manifest digest", "content.denied_manifest_digest", denied_digest),
        ("parameter without provenance", "provenance.missing_record", param_no_provenance),
        ("parameter with dangling observation", "provenance.unresolved_observation", param_unresolved),
        ("missing parameter store", "provenance.parameter_store_missing", param_no_store),
    ]
    return fixtures


def run_self_test(verbose: bool = True) -> int:
    """Plant one violation at a time and confirm the scanner catches it."""
    failures = 0
    with tempfile.TemporaryDirectory(prefix="nf-isolation-") as tmp:
        base = Path(tmp)
        clean = base / "clean"
        clean.mkdir()
        _clean_fixture_repo(clean)
        clean_violations = scan(clean)
        if clean_violations:
            failures += 1
            print("FAIL  clean fixture repository was flagged:")
            for violation in clean_violations:
                print(f"        {violation}")

        for name, expected_rule, plant in _fixtures():
            workdir = base / name.replace(" ", "_")
            workdir.mkdir()
            _clean_fixture_repo(workdir)
            plant(workdir)
            violations = scan(workdir)
            rules = {violation.rule for violation in violations}
            if expected_rule in rules:
                if verbose:
                    print(f"PASS  {name} -> {expected_rule}")
            else:
                failures += 1
                print(f"FAIL  {name} -> expected {expected_rule}, got {sorted(rules) or 'nothing'}")
                for violation in violations:
                    print(f"        {violation}")
    if failures:
        print(f"\nself-test FAILED: {failures} problem(s)")
        return 1
    print("\nself-test passed: every planted violation was caught")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m isolation.scanner",
        description="Fail the build if this repository contains private server internals "
        "or a model parameter without provenance.",
    )
    parser.add_argument("--root", default=".", help="repository root to scan (default: .)")
    parser.add_argument("--json", action="store_true", help="emit findings as JSON")
    parser.add_argument(
        "--skip-provenance",
        action="store_true",
        help="only run the source-copy rules (not the model provenance rules)",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="plant one violation at a time and prove each rule fires",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2

    violations = scan(root, include_provenance=not args.skip_provenance)
    if args.json:
        print(
            json.dumps(
                [
                    {"rule": v.rule, "path": v.path, "detail": v.detail} for v in violations
                ],
                indent=2,
            )
        )
    elif violations:
        print(f"isolation check FAILED: {len(violations)} violation(s)\n")
        for violation in violations:
            print(f"  {violation}")
    else:
        print("isolation check passed: no private server internals, every model parameter provenanced")

    return 1 if violations else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
