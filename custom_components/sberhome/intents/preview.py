"""Read-only scenario checks on a panel snapshot and the latest device reports."""

from __future__ import annotations

import operator
from typing import Any

from salute_client.home.dto.device import DeviceDto
from salute_scenarios.conditions import MAX_CONDITION_DEPTH
from salute_scenarios.spec import IntentSpec

from ..listeners import EventMeta, ListenerRegistry

_COMPARISONS = {
    "EQUAL": operator.eq,
    "NOT_EQUAL": operator.ne,
    "GREATER": operator.gt,
    "GREATER_OR_EQUAL": operator.ge,
    "LESS": operator.lt,
    "LESS_OR_EQUAL": operator.le,
}


def _evaluate(
    node: dict[str, Any], devices: dict[str, DeviceDto], depth: int = 0
) -> dict[str, Any]:
    """Compare reported values only. Missing evidence is distinct from a failed check."""
    kind = node.get("type")
    data = node.get("data") or {}
    unknown = {"type": kind, "match": None}
    if depth > MAX_CONDITION_DEPTH or node.get("unknown"):
        return unknown
    if kind == "group":
        children = [_evaluate(c, devices, depth + 1) for c in data.get("conditions", [])]
        relation = data.get("relation")
        if not children or relation not in ("AND", "OR"):
            return unknown
        # A failed check rules out AND. A single positive alternative suffices for OR.
        results = {c["match"] for c in children}
        decisive = relation == "OR"
        match = decisive if decisive in results else None if None in results else not decisive
        return {"type": relation, "match": match, "children": children}
    if kind not in ("device", "check_device"):
        # A schedule or an expected scenario execution status is not a device state.
        return unknown
    device = devices.get(data.get("device_id", ""))
    expected = data.get("attribute") or {}
    key = expected.get("key")
    result = {
        **unknown,
        "device": (device.display_name if device else None) or data.get("device_id"),
        "key": key,
    }
    report = device.reported(key) if device and key else None
    condition = data.get("operator", "EQUAL")
    if (
        not report
        or not report.type
        or report.type.value != expected.get("type")
        or (device and key != "online" and device.reported_value("online") is False)
    ):
        return result
    field = f"{report.type.value.lower()}_value"
    actual = report.to_dict().get(field)
    value = expected.get(field)
    # The gateway may serialize integer_value (int64) as a JSON string.
    if field == "integer_value":
        try:
            if isinstance(actual, str):
                actual = int(actual)
            if isinstance(value, str):
                value = int(value)
        except ValueError:
            return result
    numeric = type(actual) in (float, int) and type(value) in (float, int)
    if (
        actual is None
        or value is None
        or condition not in _COMPARISONS
        or (
            not numeric
            and (type(value) is not type(actual) or condition not in ("EQUAL", "NOT_EQUAL"))
        )
    ):
        return result
    return {
        **result,
        "actual": actual,
        "expected": value,
        "operator": condition,
        # A snapshot cannot prove that a value held for the specified duration.
        "match": None if data.get("delay_seconds") else _COMPARISONS[condition](actual, value),
    }


def preview_intent(
    spec: IntentSpec, devices: dict[str, DeviceDto], listeners: ListenerRegistry
) -> dict[str, Any]:
    """Preview listener matches for hypothetical events, without firing or marking them."""
    reasons: list[str | None] = [None]
    if spec.phrases:
        reasons.append("PHRASES")
    for trigger in spec.triggers:
        reason = {"device": "DEVICE", "time": "TIME", "group": "CONDITIONS"}.get(trigger.type)
        if reason and reason not in reasons:
            reasons.append(reason)
    return {
        "conditions": [_evaluate(t.to_dict(), devices) for t in spec.triggers],
        "listeners": [
            {
                "trigger_type": reason,
                "slugs": [
                    listener.slug
                    for listener in listeners.find_matching(
                        EventMeta(spec.id, spec.name.strip() or None, reason, spec.home_id)
                    )
                ],
            }
            for reason in reasons
        ],
    }
