"""Join the Gateway inventory to local bridge exports without loading another integration."""

from __future__ import annotations

from base64 import urlsafe_b64encode
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from salute_client.home.dto.device import DeviceDto
from salute_mapper.discovery import identify
from salute_mapper.gateway_entities import resolve_device_category
from salute_mapper.origin import ExportIndex, HubDevice

from ..const import DOMAIN


def _gateway_suffix(value: str) -> str:
    """Canonical Gateway identifier for a local value. Do not decode remote IDs."""
    return urlsafe_b64encode(value.encode()).decode("ascii").rstrip("=")


@dataclass(frozen=True, slots=True)
class BridgeInventory:
    """Identifiers that can establish absence even when the hub has no children."""

    login: str = field(repr=False)
    known: frozenset[str]

    def controller(self, rows: list[HubDevice]) -> HubDevice | None:
        """The mapper confirms a hub only after it recognizes at least one child."""
        suffix = _gateway_suffix(self.login)
        roots = [
            row
            for row in rows
            if not row.parent_id
            and row.scope
            and (row.category == "hub" or row.model == "hub")
            and (row.external_id or "").partition("::")[2] == suffix
        ]
        return roots[0] if len(roots) == 1 else None

    def absent(self, rows: list[HubDevice]) -> set[str]:
        """An exact ID anywhere in the inventory rules out a claim of absence.

        A wrong parent or namespace is not enough to prove presence either.
        Only the mapper can positively identify a child of the selected hub.
        """
        observed = {(row.external_id or "").partition("::")[2] for row in rows}
        return {eid for eid in self.known if _gateway_suffix(f"{self.login}-{eid}") not in observed}


@dataclass(frozen=True, slots=True)
class ExportSnapshot:
    index: ExportIndex
    bridges: list[BridgeInventory | None]
    rows: list[HubDevice]


def local_exports(hass: HomeAssistant, devices: Mapping[str, DeviceDto]) -> ExportIndex:
    """Compare complete inventories once per request, including exports selected by label rules."""
    return export_snapshot(hass, devices).index


def export_snapshot(hass: HomeAssistant, devices: Mapping[str, DeviceDto]) -> ExportSnapshot:
    """Read each Bridge entry once. Older versions can lack confirmation metadata."""
    exports = ExportIndex()
    bridges: list[BridgeInventory | None] = []
    for entry in hass.config_entries.async_entries("sber_mqtt_bridge"):
        bridge = getattr(getattr(entry, "runtime_data", None), "bridge", None)
        if bridge is None:
            continue
        confirmed = getattr(bridge, "cloud_known_entities", None)
        known = set(confirmed or ())
        enabled = getattr(bridge, "enabled_entity_ids", None)
        login = entry.data.get("sber_login")
        entities = getattr(bridge, "entities", None)
        overrides = getattr(bridge, "redefinitions", None) or {}
        trusted = set()
        for key in enabled or ():
            entity = entities.get(key) if entities is not None else None
            if key in known and entity is not None:
                trusted.add(key)
            hardware = getattr(entity, "linked_device", None) or {}
            name = getattr(entity, "name", "")
            if name == getattr(entity, "original_name", None):
                name = hardware.get("name") or name
            exports.add(
                key,
                known=key in trusted,
                bridge_id=entry.entry_id,
                mqtt_login=login if isinstance(login, str) else None,
                prefix=getattr(bridge, "ha_serial_prefix", None),
                hardware_serial=(hardware.get("serial_number") or "").strip()
                or (hardware.get("mac") or "").strip(),
                name=overrides.get(key, {}).get("name") or name,
                category=getattr(entity, "category", "") or "",
                manufacturer=hardware.get("manufacturer") or "Unknown",
                model=hardware.get("model") or "Unknown",
            )
        bridges.append(
            BridgeInventory(login, frozenset(trusted))
            if isinstance(login, str)
            and login
            and confirmed is not None
            and enabled is not None
            and entities is not None
            else None
        )
    rows = [
        HubDevice(
            key=key,
            category=resolve_device_category(dto) or "",
            manufacturer=(dto.device_info.manufacturer if dto.device_info else None) or "",
            model=(dto.device_info.model if dto.device_info else None) or "",
            name=dto.display_name or "",
            parent_id=dto.parent_id,
            external_id=dto.external_id,
        )
        for key, dto in devices.items()
    ]
    exports.index_hubs(rows)
    return ExportSnapshot(exports, bridges, rows)


def origin_fields(
    hass: HomeAssistant,
    exports: ExportIndex,
    dto: DeviceDto,
    raw: dict[str, Any] | None,
    category: str | None,
) -> dict[str, Any]:
    """Never include arbitrary partner metadata, MACs or installation markers in the summary."""
    manufacturer = dto.device_info.manufacturer if dto.device_info else None
    legacy = manufacturer == "HA-SberBridge"
    registered = None
    if legacy and dto.id and "." in dto.id:
        registered = er.async_get(hass).async_get(dto.id)
    partner = raw.get("partner_meta") if isinstance(raw, dict) else None
    marker = partner.get("ha_serial_number") if isinstance(partner, Mapping) else None
    origin = exports.resolve(
        {"serial_number": dto.serial_number, "id": dto.id, "external_id": dto.external_id},
        marker=marker if isinstance(marker, str) else None,
        signature=(
            dto.display_name or "",
            category or "",
            (dto.device_info.model if dto.device_info else None) or "",
        ),
        legacy=registered is not None and registered.platform != DOMAIN,
    )
    own = origin.status in {"confirmed", "legacy"}
    return {
        "manufacturer": manufacturer,
        "is_bridge": legacy or own,
        "bridge_name": manufacturer if legacy else "Sber MQTT Bridge" if own else None,
        "is_own_loop": own,
        "bridge_source_entity_id": origin.source,
        "loop_status": origin.status,
        "loop_reason": origin.reason,
        "gateway_fields": {
            "external_id": bool(dto.external_id),
            "partner_meta": isinstance(partner, Mapping),
            "ha_serial_number": isinstance(marker, str) and bool(marker),
        },
    }


def discovery_fields(dto: DeviceDto, raw: dict[str, Any] | None) -> dict[str, Any]:
    """Display evidence only. Existing entity routing remains authoritative."""
    profile = identify(raw or dto)
    return {
        "kind": profile.kind,
        "family": profile.family,
        "display_model": profile.display_model,
        "model_source": profile.model_source,
        "sources": list(profile.sources),
        "conflicts": list(profile.conflicts),
        "attributes": len(profile.declared),
        "commands": len(profile.commands),
        "uninitialized": len(profile.uninitialized),
    }
