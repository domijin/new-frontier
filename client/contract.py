"""Schema-driven validation of outgoing actions.

``GET /v1/schema`` publishes the full action contract: for every action kind
its required fields, its optional fields, and the type (and often the range)
of each field. The server rejects a batch outright when it contains an
unknown field, so checking locally before sending is the difference between
"wasted a tick" and "made a move".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from .actions import Action
from .errors import ContractError

#: Field types that are enums in the published schema, mapped to the key
#: the schema lists them under in its ``enums`` block.
_ENUM_TYPES = {
    "Commodity": "commodities",
    "ModuleKind": "modules",
    "FlightPhase": "flight_phases",
    "PropellantType": "propellants",
    "TransferMode": "transfer_modes",
    "ServiceKind": "service_kinds",
}

#: Conditional requirements the schema states in prose rather than in the
#: ``required`` list. Each entry is (all-of, any-of) field-name groups.
_CONDITIONAL_REQUIREMENTS: dict[str, tuple[tuple[tuple[str, ...], ...], ...]] = {
    "launch_transit": (
        (
            ("destination_node",),
            ("target_body", "target_lat_deg", "target_lon_deg"),
        ),
    ),
}


@dataclass(frozen=True)
class ActionSpec:
    """The published contract for one action kind."""

    kind: str
    required: tuple[str, ...]
    fields: dict[str, str] = field(default_factory=dict)
    notes: str = ""


@dataclass(frozen=True)
class Range:
    """A numeric constraint extracted from a field's published type string."""

    low: float | None = None
    high: float | None = None
    low_inclusive: bool = True
    high_inclusive: bool = True
    absolute_max: float | None = None

    def check(self, value: float) -> str | None:
        if self.absolute_max is not None and abs(value) > self.absolute_max:
            return f"|{value}| exceeds {self.absolute_max}"
        if self.low is not None:
            if value < self.low or (value == self.low and not self.low_inclusive):
                bound = "<=" if self.low_inclusive else "<"
                return f"{value} violates {bound} {self.low}"
        if self.high is not None:
            if value > self.high or (value == self.high and not self.high_inclusive):
                bound = ">=" if self.high_inclusive else ">"
                return f"{value} violates {bound} {self.high}"
        return None


_RANGE_RE = re.compile(
    r"[\(\[]\s*(-?\d+(?:\.\d+)?)\s*(?:\.\.|,)\s*(-?\d+(?:\.\d+)?)\s*([\)\]])"
)
_ABS_RE = re.compile(r"\|\s*\w+\s*\|\s*<=\s*(-?\d+(?:\.\d+)?)")
_PLAIN_RANGE_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*\.\.\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_range(type_text: str) -> Range | None:
    """Extract a numeric range from a published field type string.

    The schema writes ranges in a few shapes; this understands the common
    ones and returns ``None`` when it does not recognise the text, so an
    unparsed field is simply not range-checked rather than wrongly rejected.
    """
    if not type_text:
        return None
    match = _RANGE_RE.search(type_text)
    if match:
        low, high, closing = match.groups()
        return Range(
            low=float(low),
            high=float(high),
            low_inclusive=not type_text[match.start()].endswith("("),
            high_inclusive=closing == "]",
        )
    match = _PLAIN_RANGE_RE.match(type_text)
    if match:
        low, high = match.groups()
        return Range(low=float(low), high=float(high))
    match = _ABS_RE.search(type_text)
    if match:
        return Range(absolute_max=float(match.group(1)))
    return None


def _base_type(type_text: str) -> str:
    """The leading type token, e.g. ``f64?`` -> ``f64``."""
    token = type_text.strip()
    token = token.split(" ", 1)[0]
    return token.rstrip("?")


class Contract:
    """The published action contract, loaded from ``/v1/schema``."""

    def __init__(self, schema: dict[str, Any]) -> None:
        self.raw = schema
        self.version = str(schema.get("version", "unknown"))
        self.retention_window_ticks = schema.get("retention_window_ticks")
        self.enums: dict[str, list[str]] = {
            name: list(values) for name, values in (schema.get("enums") or {}).items()
        }
        self.specs: dict[str, ActionSpec] = {}
        for entry in schema.get("actions") or []:
            if not isinstance(entry, dict):
                continue
            kind = entry.get("kind")
            if not kind:
                continue
            self.specs[kind] = ActionSpec(
                kind=kind,
                required=tuple(entry.get("required") or ()),
                fields=dict(entry.get("fields") or {}),
                notes=str(entry.get("notes") or ""),
            )

    # -- loading ----------------------------------------------------------

    @classmethod
    def from_schema(cls, schema: dict[str, Any]) -> Contract:
        return cls(schema)

    # -- introspection ----------------------------------------------------

    @property
    def action_kinds(self) -> list[str]:
        return sorted(self.specs)

    def spec(self, kind: str) -> ActionSpec:
        try:
            return self.specs[kind]
        except KeyError:
            raise ContractError(
                f"unknown action kind {kind!r}; the published contract lists "
                f"{len(self.specs)} kinds"
            ) from None

    def enum_values(self, enum_name: str) -> list[str]:
        return self.enums.get(enum_name, [])

    # -- validation -------------------------------------------------------

    def validate(self, action: Action) -> None:
        """Check one action against the published contract."""
        spec = self.spec(action.kind)
        provided = set(action.fields)

        missing = [
            name
            for name in spec.required
            if name != "kind" and name not in provided
        ]
        if missing:
            raise ContractError(
                f"action {action.kind!r} is missing required field(s): "
                f"{', '.join(sorted(missing))}"
            )

        unknown = sorted(provided - set(spec.fields))
        if unknown:
            raise ContractError(
                f"action {action.kind!r} carries unknown field(s): "
                f"{', '.join(unknown)}; the server rejects the whole batch"
            )

        for group in _CONDITIONAL_REQUIREMENTS.get(action.kind, ()):
            alternatives = []
            for requirement in group:
                if all(name in provided for name in requirement):
                    alternatives.append(requirement)
            if not alternatives:
                wanted = " or ".join(
                    "+".join(requirement) for requirement in group
                )
                raise ContractError(
                    f"action {action.kind!r} needs one of: {wanted}"
                )

        self._check_values(action.kind, spec, action.fields)

    def validate_batch(self, actions: Iterable[Action]) -> None:
        """Check a whole batch; the first problem found is reported."""
        for action in actions:
            self.validate(action)

    def _check_values(
        self, kind: str, spec: ActionSpec, fields: dict[str, Any]
    ) -> None:
        for name, value in fields.items():
            type_text = spec.fields.get(name, "")
            base = _base_type(type_text)
            if base in _ENUM_TYPES:
                allowed = self.enums.get(_ENUM_TYPES[base], [])
                if allowed and value not in allowed:
                    raise ContractError(
                        f"action {kind!r} field {name!r} has value {value!r}, "
                        f"which is not one of {base}: {allowed}"
                    )
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            constraint = parse_range(type_text)
            if constraint is None:
                continue
            problem = constraint.check(float(value))
            if problem:
                raise ContractError(f"action {kind!r} field {name!r}: {problem}")
