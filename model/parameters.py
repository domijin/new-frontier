"""Parameters and the registry that holds them.

The registry is the gate: a parameter without complete provenance cannot
enter it, and a parameter whose name is already taken cannot replace a
different one silently. That is what makes "every parameter has provenance"
a property of the running system rather than a promise in a document.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Iterator, Mapping

from .provenance import Provenance, ProvenanceError

Value = float | int | bool | str


@dataclass(frozen=True)
class Parameter:
    """A single number (or flag) the agent uses, with its evidence."""

    name: str
    value: Value
    unit: str
    provenance: Provenance
    description: str = ""

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ProvenanceError("a parameter needs a name")
        if not isinstance(self.provenance, Provenance):
            raise ProvenanceError(
                f"parameter {self.name!r} needs a Provenance record, "
                f"got {type(self.provenance).__name__}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "unit": self.unit,
            "description": self.description,
            "provenance": self.provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Parameter:
        provenance = payload.get("provenance")
        if not isinstance(provenance, Mapping):
            raise ProvenanceError(
                f"parameter {payload.get('name', '<unnamed>')!r} has no provenance record"
            )
        return cls(
            name=str(payload["name"]),
            value=payload.get("value"),
            unit=str(payload.get("unit", "")),
            description=str(payload.get("description", "")),
            provenance=Provenance.from_dict(dict(provenance)),
        )


class ParameterRegistry:
    """A name-to-parameter map that refuses unprovenanced entries."""

    def __init__(self, parameters: Iterable[Parameter] = ()) -> None:
        self._parameters: dict[str, Parameter] = {}
        for parameter in parameters:
            self.add(parameter)

    # -- writing ----------------------------------------------------------

    def add(self, parameter: Parameter, *, replace: bool = False) -> Parameter:
        """Add a parameter, refusing duplicates and bad provenance."""
        if not isinstance(parameter, Parameter):
            raise ProvenanceError(
                f"expected a Parameter, got {type(parameter).__name__}"
            )
        if not isinstance(parameter.provenance, Provenance):
            raise ProvenanceError(
                f"parameter {parameter.name!r} has no provenance record"
            )
        if parameter.name in self._parameters and not replace:
            raise ProvenanceError(
                f"parameter {parameter.name!r} is already registered; "
                "pass replace=True to change it"
            )
        self._parameters[parameter.name] = parameter
        return parameter

    # -- reading ----------------------------------------------------------

    def get(self, name: str) -> Parameter:
        try:
            return self._parameters[name]
        except KeyError:
            raise KeyError(
                f"no parameter named {name!r} "
                f"(known: {', '.join(sorted(self._parameters)[:12])})"
            ) from None

    def value(self, name: str, default: Any = None) -> Any:
        """The parameter's value, or a default if it is unknown."""
        parameter = self._parameters.get(name)
        return default if parameter is None else parameter.value

    def number(self, name: str, default: Any = None) -> float:
        """The parameter's value as a float."""
        value = self.value(name, default)
        if value is None:
            raise KeyError(f"parameter {name!r} is unknown")
        return float(value)

    def __contains__(self, name: object) -> bool:
        return name in self._parameters

    def __iter__(self) -> Iterator[Parameter]:
        return iter(self._parameters.values())

    def __len__(self) -> int:
        return len(self._parameters)

    def all(self) -> dict[str, Parameter]:
        return dict(self._parameters)

    def names(self) -> list[str]:
        return sorted(self._parameters)

    # -- serialisation ----------------------------------------------------

    def to_list(self) -> list[dict[str, Any]]:
        return [parameter.to_dict() for parameter in self._parameters.values()]

    @classmethod
    def from_list(cls, payloads: Iterable[Mapping[str, Any]]) -> ParameterRegistry:
        return cls(Parameter.from_dict(payload) for payload in payloads)

    # -- integrity --------------------------------------------------------

    def unresolved(
        self, observation_ids: set[str] | None
    ) -> list[str]:
        """Parameters whose provenance cites an observation we do not have.

        With ``observation_ids`` of ``None`` this only checks that every
        parameter has a provenance record at all.
        """
        problems: list[str] = []
        for parameter in self._parameters.values():
            provenance = parameter.provenance
            if not isinstance(provenance, Provenance):
                problems.append(f"{parameter.name}: no provenance record")
                continue
            if not provenance.observation_id:
                problems.append(f"{parameter.name}: provenance has no observation id")
                continue
            if observation_ids is not None and provenance.observation_id not in observation_ids:
                problems.append(
                    f"{parameter.name}: cites observation "
                    f"{provenance.observation_id!r}, which is not in the journal"
                )
        return problems
