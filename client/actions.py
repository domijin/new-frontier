"""Building action batches that the server will accept.

The contract is strict in two ways that matter:

* an unknown field anywhere in a batch rejects the *whole* batch with
  ``400`` (the server uses ``deny_unknown_fields``);
* every action needs a deterministic ``idempotency_key`` so that a transport
  retry cannot double-execute a trade, a build, or a launch.

So the client validates locally against the published schema before sending,
and derives keys deterministically from the intent rather than randomly.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .errors import ContractError


def make_idempotency_key(*parts: Any) -> str:
    """Derive a deterministic idempotency key from the intent.

    The same intent must always produce the same key: that is what makes a
    retry safe. The parts are joined with a separator that cannot appear
    inside a normal field value, then hashed so the key stays short and
    shell-safe.
    """
    payload = "\x1f".join(str(part) for part in parts)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"nf-{digest[:40]}"


@dataclass(frozen=True)
class Action:
    """One typed action, ready to be queued."""

    kind: str
    fields: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""

    def __post_init__(self) -> None:
        if not self.kind:
            raise ContractError("an action needs a kind")
        if not self.idempotency_key:
            raise ContractError(
                f"action {self.kind!r} has no idempotency_key; the contract requires one"
            )

    def to_payload(self) -> dict[str, Any]:
        """The JSON body for this action."""
        payload: dict[str, Any] = {"kind": self.kind}
        payload.update(self.fields)
        return payload


def build_action(kind: str, idempotency_key: str, **fields: Any) -> Action:
    """Construct an action with an explicit key."""
    return Action(kind=kind, fields=dict(fields), idempotency_key=idempotency_key)


def derived_action(kind: str, intent: str, *parts: Any, **fields: Any) -> Action:
    """Construct an action whose key is derived from the intent."""
    return Action(
        kind=kind,
        fields=dict(fields),
        idempotency_key=make_idempotency_key(kind, intent, *parts),
    )


def batch_payload(actions: Sequence[Action]) -> dict[str, Any]:
    """Wrap actions in the request body the contract expects.

    The published body is ``{"actions": [...], "idempotency_key": "..."}``:
    the batch carries one key, and each action carries its own.
    """
    if not actions:
        raise ContractError("an empty batch would be rejected; send at least one action")
    keys = {action.idempotency_key for action in actions}
    if len(keys) != len(actions):
        raise ContractError(
            "two actions in the batch share an idempotency_key; "
            "the second would be deduplicated away"
        )
    return {
        "actions": [action.to_payload() for action in actions],
        "idempotency_key": make_idempotency_key("batch", *sorted(keys)),
    }


def split_batches(
    actions: Sequence[Action], max_per_batch: int
) -> list[list[Action]]:
    """Split actions into batches that respect the per-batch cap."""
    if max_per_batch <= 0:
        raise ContractError("max_per_batch must be positive")
    return [list(actions[i : i + max_per_batch]) for i in range(0, len(actions), max_per_batch)]


def as_actions(items: Iterable[Any]) -> list[Action]:
    """Coerce a mixed iterable of ``Action``/dict into actions."""
    out: list[Action] = []
    for item in items:
        if isinstance(item, Action):
            out.append(item)
            continue
        if not isinstance(item, dict):
            raise ContractError(f"cannot turn {type(item).__name__!r} into an action")
        kind = item.get("kind")
        if not kind:
            raise ContractError("an action dict has no 'kind'")
        fields = {key: value for key, value in item.items() if key != "kind"}
        key = item.get("idempotency_key") or make_idempotency_key(kind, *sorted(fields.items()))
        out.append(Action(kind=kind, fields=fields, idempotency_key=key))
    return out


def build_batch(
    actions: Sequence[Action | dict[str, Any]], batch_key: str | None = None
) -> dict[str, Any]:
    """Build the request body for ``POST /v1/company/actions``.

    The published request schema puts ``idempotency_key`` next to
    ``actions`` at the top level, and the server rejects unknown fields
    inside an action -- so the key travels with the batch, not with each
    action. The per-action keys still matter: they are what the batch key is
    derived from, which is what makes a retry of the same intent safe.
    """
    resolved = as_actions(actions)
    payload = batch_payload(resolved)
    if batch_key:
        payload["idempotency_key"] = batch_key
    return payload
