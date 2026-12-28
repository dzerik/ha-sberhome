"""Gateway state changes and confirmations from snapshots or push messages."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from ._history import Active, Changes, Clock
from ._values import clean_value, public_key, redacted, safe_error


@dataclass(frozen=True)
class StateDiff:
    """Delta between two consecutive ``reported_state`` snapshots for one device."""

    ts: float
    device_id: str
    source: str
    """Origin of the snapshot: ``ws_push``, ``polling``, or ``inject``."""
    topic: str = ""
    """Sber topic when applicable (e.g. ``DEVICE_STATE``); empty for polling."""
    added: dict[str, Any] = field(default_factory=dict)
    """attr_key → full value dict (``{"type": ..., "*_value": ...}``)."""
    removed: dict[str, Any] = field(default_factory=dict)
    changed: dict[str, dict[str, Any]] = field(default_factory=dict)
    """changed[attr_key] = {"before": {...}, "after": {...}}."""
    is_initial: bool = False
    """True when this is the first snapshot ever seen for the device."""

    @property
    def is_empty(self) -> bool:
        """True when no attribute changed compared to the previous snapshot."""
        return not self.added and not self.removed and not self.changed

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return asdict(self)


def _state(items: Iterable[dict[str, Any]]) -> dict[str, Any]:
    return {item["key"]: clean_value(item) for item in items if public_key(item.get("key"))}


class DiffCollector(Changes[StateDiff]):
    def reset_device(self, device_id: str) -> None:
        self._reset(device_id)

    def get_last_state(self, device_id: str) -> dict[str, Any] | None:
        return self._last_state(device_id)

    def update(
        self,
        device_id: str,
        reported_state: Iterable[dict[str, Any]],
        *,
        source: str = "ws_push",
        topic: str = "",
    ) -> StateDiff | None:
        return self._update(
            device_id,
            _state(reported_state),
            StateDiff,
            device_id=device_id,
            source=source,
            topic=topic,
        )


CommandStatus = Literal["pending", "confirmed", "partial", "silent_rejection", "send_failed"]
SubscriberEvent = Literal["command_sent", "command_updated", "command_closed"]


@dataclass
class CommandRecord:
    """One tracked outbound command."""

    command_id: str
    device_id: str
    sent_at: float
    keys_sent: dict[str, Any]  # attr_key → sent value dict
    keys_confirmed: dict[str, Any] = field(default_factory=dict)
    """attr_key → confirmed value dict (what landed in reported_state)."""
    status: CommandStatus = "pending"
    closed_at: float | None = None
    context_id: str | None = None
    """HA context of the service call that produced the command."""
    requested_at: float | None = None
    """When the ``PUT`` was started; ``sent_at`` is when it returned."""
    http_ms: int | None = None
    """Duration of the ``PUT`` — cloud latency, separate from the device's."""
    confirmed_at: dict[str, float] = field(default_factory=dict)
    """attr_key → when the key showed up in reported_state."""
    confirmed_via: dict[str, str] = field(default_factory=dict)
    """attr_key → ``ws_push`` / ``polling``: which channel delivered the confirmation."""
    error: str | None = None
    """Why the ``PUT`` failed (status ``send_failed``)."""

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return asdict(self)

    def pending_keys(self) -> set[str]:
        """Keys still waiting to show up in reported_state."""
        return set(self.keys_sent) - set(self.keys_confirmed)


def _value_equals(sent: dict[str, Any], observed: dict[str, Any]) -> bool:
    """Both maps contain only the typed payload, without key or last_sync."""
    return sent == observed


class CommandTracker(Active[CommandRecord, SubscriberEvent]):
    """Track Gateway attributes by device. Command errors close without waiting."""

    def __init__(
        self,
        *,
        maxlen: int = 200,
        command_timeout: float = 10.0,
        clock: Clock = time.time,
        matches: Callable[[Any, Any], bool] = _value_equals,
    ) -> None:
        super().__init__(maxlen, clock, lambda row: row.command_id)
        self._command_timeout = command_timeout
        self._matches = matches

    def get(self, command_id: str) -> dict[str, Any] | None:
        return self._lookup(command_id)

    @property
    def command_timeout(self) -> float:
        """Return the configured timeout in seconds."""
        return self._command_timeout

    def set_command_timeout(self, seconds: float) -> None:
        """Update the timeout."""
        self._command_timeout = seconds

    def record_sent(
        self,
        device_id: str,
        desired_state: Iterable[dict[str, Any]],
        *,
        context_id: str | None = None,
        requested_at: float | None = None,
        error: str | None = None,
        now: float | None = None,
    ) -> CommandRecord | None:
        """Register an outbound ``PUT /devices/{device_id}/state``.

        Args:
            device_id: Target Sber device identifier.
            desired_state: The ``state`` array sent in the request —
                list of ``{"key": str, "type": ..., "*_value": ...}``.
                Items without ``key`` are ignored; an empty iterable
                does not produce a record (no confirmation is
                possible anyway).
            context_id: HA context of the originating service call.
            requested_at: When the ``PUT`` started; with it the record
                carries the HTTP duration.
            error: Set when the ``PUT`` failed — the record is closed at
                once as ``send_failed``.
            now: Current time (tests); defaults to ``self._clock()``.

        Returns:
            The new :class:`CommandRecord`, or ``None`` when
            ``desired_state`` has no ``key``-bearing items.
        """
        keys_sent = _state(desired_state)
        if not keys_sent:
            return None
        sent_at = self._clock() if now is None else now
        cmd = CommandRecord(
            command_id=uuid.uuid4().hex[:12],
            device_id=device_id,
            sent_at=sent_at,
            keys_sent=deepcopy(keys_sent),
            context_id=context_id,
            requested_at=requested_at,
            http_ms=round((sent_at - requested_at) * 1000) if requested_at is not None else None,
            error=safe_error(error),
        )
        if error is not None:
            cmd.status = "send_failed"
            cmd.closed_at = sent_at
            self._finish(cmd, "command_closed")
            return cmd
        self._active[cmd.command_id] = cmd
        self._notify("command_sent", cmd)
        return cmd

    def observe_reported_state(
        self,
        device_id: str,
        reported_state: Iterable[dict[str, Any]],
        *,
        source: str = "ws_push",
    ) -> list[str]:
        """Check any pending commands for this device against a new snapshot.

        Walks the active pool, finds commands that match ``device_id``,
        and confirms each key for which the observed value equals what
        was sent.  When every key of a command is confirmed, the
        command closes with ``status="confirmed"``.

        Returns:
            List of command_ids whose status changed in this call.
        """
        # Zero is the legacy explicit-sweep mode.
        if self._command_timeout > 0:
            self.sweep()
        observed_map = _state(reported_state)
        if not observed_map:
            return []

        affected: list[str] = []
        for cmd in list(self._active.values()):
            if cmd.device_id != device_id:
                continue
            newly_confirmed = False
            for key, sent_value in cmd.keys_sent.items():
                if key in cmd.keys_confirmed:
                    continue
                if key not in observed_map:
                    continue
                if redacted(sent_value) or redacted(observed_map[key]):
                    continue
                if self._matches(sent_value, observed_map[key]):
                    cmd.keys_confirmed[key] = deepcopy(observed_map[key])
                    cmd.confirmed_at[key] = self._clock()
                    cmd.confirmed_via[key] = source
                    newly_confirmed = True
            if not newly_confirmed:
                continue
            if cmd.keys_confirmed.keys() == cmd.keys_sent.keys():
                cmd.status = "confirmed"
                cmd.closed_at = self._clock()
                self._finish(cmd, "command_closed")
            else:
                self._notify("command_updated", cmd)
            affected.append(cmd.command_id)
        return affected

    def sweep(self) -> list[str]:
        """Close commands older than the timeout.

        Returns command_ids that were closed.
        """
        now = self._clock()
        closed_ids: list[str] = []
        for cmd in list(self._active.values()):
            if now - cmd.sent_at < self._command_timeout:
                continue
            if cmd.keys_confirmed:
                cmd.status = "partial"
            else:
                cmd.status = "silent_rejection"
            cmd.closed_at = now
            self._finish(cmd, "command_closed")
            closed_ids.append(cmd.command_id)
        return closed_ids
