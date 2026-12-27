"""Adapt SberHome's Gateway vocabulary and panel messages to the shared validator."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from salute_client.home.dto.attrs import AttrKey
from salute_client.home.dto.enums import AttributeValueType
from salute_mapper.gateway_registry import KNOWN_REPORTED_KEYS

from .._salute_diagnostics.schema import (
    GatewaySchema,
    IssueType,
    ValidationIssue,
)
from .._salute_diagnostics.schema import (
    Severity as Severity,
)
from .._salute_diagnostics.schema import (
    ValidationCollector as _ValidationCollector,
)


def _known_attr_keys() -> frozenset[str]:
    """Collect every string-valued constant declared on :class:`AttrKey`."""
    out: set[str] = set()
    for name in vars(AttrKey):
        if name.startswith("_"):
            continue
        value = getattr(AttrKey, name)
        if isinstance(value, str):
            out.add(value)
    return frozenset(out)


def _describe(
    kind: IssueType, key: str | None, value_type: str | None, expected: str | None
) -> str:
    """Keep the original descriptions for panel consumers."""
    if kind == "unknown_attr_key":
        return f"Неизвестный атрибут Gateway «{key}»."
    if kind == "unknown_value_type":
        return (
            f"Unknown AttributeValueType '{value_type}'.  This is a breaking API change: "
            "typed accessors won't know how to read it."
        )
    return f"type='{value_type}' declares '{expected}' but the field is absent from the payload."


_SCHEMA = GatewaySchema(
    known_keys=KNOWN_REPORTED_KEYS | _known_attr_keys(),
    known_types=frozenset(t.value for t in AttributeValueType),
    describe=_describe,
)


def validate_reported_state(
    *, device_id: str, reported_state: Iterable[dict[str, Any]]
) -> list[ValidationIssue]:
    """Classify every issue in one device's inbound snapshot."""
    return _SCHEMA.validate(device_id, reported_state)


class ValidationCollector(_ValidationCollector):
    """Report Gateway diagnostics using the registry shipped with SberHome."""

    def __init__(self, maxlen: int = 500) -> None:
        super().__init__(_SCHEMA, maxlen)
