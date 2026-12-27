"""Gateway attribute checks and per-device diagnostic history, without client DTOs."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any, Literal

from ._history import Clock, History
from ._values import public_key

type IssueType = Literal["unknown_value_type", "missing_typed_value", "unknown_attr_key"]
type Severity = Literal["error", "warning", "info", "ok"]
type Describe = Callable[[IssueType, str | None, str | None, str | None], str]

_FIELDS = {
    "STRING": "string_value",
    "INTEGER": "integer_value",
    "FLOAT": "float_value",
    "BOOL": "bool_value",
    "ENUM": "enum_value",
    "JSON": "json_value",
    "COLOR": "color_value",
    "SCHEDULE": "schedule_value",
}
_BUTTON = re.compile(
    r"button_(\d+|top|bottom|left|right|top_left|top_right|bottom_left|bottom_right)_event"
)


@dataclass(frozen=True)
class ValidationIssue:
    """One diagnostic. No raw reading is retained."""

    ts: float
    device_id: str
    type: IssueType
    severity: Severity
    key: str | None
    description: str
    details: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _identifier(value: object) -> str | None:
    if value is None:
        return None
    return value[:256] if isinstance(value, str) and public_key(value) else "[redacted]"


@dataclass(frozen=True, slots=True)
class GatewaySchema:
    """Use the caller's registry and DTO vocabulary, with optional UI descriptions."""

    known_keys: frozenset[str]
    known_types: frozenset[str] = frozenset(_FIELDS)
    dynamic_keys: tuple[re.Pattern[str], ...] = (_BUTTON,)
    describe: Describe | None = None

    def validate(
        self, device_id: str, rows: Iterable[Mapping[str, Any]], *, now: float | None = None
    ) -> list[ValidationIssue]:
        """Test field presence only. Zero, False and unrelated default fields are normal."""
        ts = time.time() if now is None else now
        issues: list[ValidationIssue] = []

        def report(
            kind: IssueType, key: str | None, value_type: str | None, expected: str | None = None
        ) -> None:
            details: dict[str, Any] = {}
            if kind == "unknown_value_type":
                details["actual"] = value_type
            elif expected is not None:
                details["expected_field"] = expected
            message = self.describe(kind, key, value_type, expected) if self.describe else kind
            issues.append(
                ValidationIssue(
                    ts,
                    device_id,
                    kind,
                    "info" if kind == "unknown_attr_key" else "warning",
                    key,
                    message,
                    details,
                )
            )

        for row in rows:
            raw_key = row.get("key")
            value_type = _identifier(row.get("type"))
            key = _identifier(raw_key)
            if raw_key is not None and not (
                isinstance(raw_key, str)
                and (
                    raw_key in self.known_keys
                    or any(p.fullmatch(raw_key) for p in self.dynamic_keys)
                )
            ):
                report("unknown_attr_key", key, value_type)
            if value_type is None:
                continue
            if value_type not in self.known_types:
                report("unknown_value_type", key, value_type)
            elif (field := _FIELDS.get(value_type)) and field not in row:
                report("missing_typed_value", key, value_type, field)
        return issues


class _Recent(History[ValidationIssue]):
    """Keep individual issues but notify subscribers once per report."""

    def record(self, issues: list[ValidationIssue]) -> None:
        self._closed.extend(issues)
        self._notify(issues)

    def subscribe(self, callback: Callable[[list[ValidationIssue]], None]) -> Callable[[], None]:
        return self._listen(callback)

    def clear(self) -> None:
        self._closed.clear()


class ValidationCollector:
    """Maintain the latest report per device and a bounded chronological feed."""

    def __init__(
        self, schema: GatewaySchema, maxlen: int = 500, *, clock: Clock = time.time
    ) -> None:
        self._schema = schema
        self._clock = clock
        self._recent = _Recent(maxlen, clock)
        self._by_device: dict[str, list[ValidationIssue]] = {}

    @property
    def maxlen(self) -> int | None:
        return self._recent.maxlen

    def resize(self, new_maxlen: int) -> None:
        self._recent.resize(new_maxlen)

    def snapshot(self) -> dict[str, Any]:
        return {
            "recent": self._recent.snapshot(),
            "by_device": {k: [i.as_dict() for i in v] for k, v in self._by_device.items()},
        }

    def clear(self) -> None:
        self._recent.clear()
        self._by_device.clear()

    def subscribe(self, callback_fn: Callable[[list[ValidationIssue]], None]) -> Callable[[], None]:
        return self._recent.subscribe(callback_fn)

    def record(self, device_id: str, issues: list[ValidationIssue]) -> None:
        previous = self._by_device.get(device_id)
        current = deepcopy(issues)
        self._by_device[device_id] = current
        if not current:
            return
        # A reordered poll must be quiet, but retain every malformed report.
        if (
            previous
            and all(i.type == "unknown_attr_key" for i in current)
            and all(i.type == "unknown_attr_key" for i in previous)
            and {i.key for i in current} == {i.key for i in previous}
        ):
            return
        self._recent.record(current)

    def observe_reported_state(
        self, device_id: str, reported_state: Iterable[Mapping[str, Any]]
    ) -> list[ValidationIssue]:
        issues = self._schema.validate(device_id, reported_state, now=self._clock())
        self.record(device_id, issues)
        return issues
