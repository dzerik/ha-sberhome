"""HA-facing diagnostics for virtual Gateway devices."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .aiosber.service.stereo import Pair
from .const import SPEAKER_MERGE_DOMAIN, STEREO_MERGE_DOMAIN
from .coordinator import SberHomeConfigEntry, SberHomeCoordinator


def sboom_player(
    hass: HomeAssistant, identifier: tuple[str, str], unique_id: str | None = None
) -> er.RegistryEntry | None:
    """HA 2026.8+ can keep one device per config entry for a common identifier."""
    registry = dr.async_get(hass)
    matches = getattr(registry, "async_get_devices", None)
    if callable(matches):
        devices = matches(identifiers={identifier})
    else:
        device = registry.async_get_device(identifiers={identifier})
        devices = [device] if device else []
    players = [
        entity
        for device in devices
        for entity in er.async_entries_for_device(
            er.async_get(hass), device.id, include_disabled_entities=True
        )
        if entity.platform == "sboom_ha"
        and entity.domain == Platform.MEDIA_PLAYER
        and (unique_id is None or entity.unique_id == unique_id)
    ]
    return players[0] if len(players) == 1 else None


def member_links(hass: HomeAssistant, serial: str | None) -> dict[str, Any]:
    """Show only a real local player, never a cloud-only device or invented entity ID."""
    player = sboom_player(hass, (SPEAKER_MERGE_DOMAIN, serial)) if serial else None
    if not player:
        return {}
    entry = hass.config_entries.async_get_entry(player.config_entry_id or "")
    return {
        "ha_device_id": player.device_id,
        "entity_id": player.entity_id,
        "disabled": player.disabled,
        "loaded": bool(entry and entry.state == ConfigEntryState.LOADED),
    }


class _StereoEntity(CoordinatorEntity[SberHomeCoordinator]):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: SberHomeCoordinator, uid: str, digest: str, suffix: str
    ) -> None:
        super().__init__(coordinator)
        self._digest = digest
        self._attr_unique_id = f"stereo_{digest}_{suffix}"
        self._attr_translation_key = f"stereo_{suffix}"
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(STEREO_MERGE_DOMAIN, digest)},
            name=coordinator.devices[uid].display_name,
            manufacturer="Sber",
            model="stereopair",
            suggested_area=coordinator.state_cache.device_room(uid),
        )

    @property
    def _parent_id(self) -> str | None:
        coord = self.coordinator
        return next(
            (
                uid
                for uid, key in coord.stereo_bindings.items()
                if key == self._digest and uid in coord.entities
            ),
            None,
        )

    @property
    def available(self) -> bool:
        return super().available and self._parent_id is not None


class StereoConnectivity(_StereoEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def is_on(self) -> bool | None:
        parent = self._parent_id
        value = self.coordinator.devices[parent].reported_value("online") if parent else None
        return value if isinstance(value, bool) else None


class StereoTopology(_StereoEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["confirmed", "incomplete", "conflict"]
    _attr_icon = "mdi:speaker-multiple"

    @property
    def _pair(self) -> Pair | None:
        return self.coordinator.stereo_pairs.get(self._parent_id or "")

    @property
    def native_value(self) -> str | None:
        pair = self._pair
        return pair.status if pair else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes: dict[str, Any] = {}
        pair = self._pair
        if pair:
            for channel, uid in pair.members:
                speaker = self.coordinator.devices[uid]
                attributes[f"{channel}_name"] = speaker.display_name
                links = member_links(self.hass, speaker.serial_number)
                attributes.update({f"{channel}_{key}": value for key, value in links.items()})
        return attributes


@callback
def async_setup_stereo_entities(
    entry: SberHomeConfigEntry, platform: Platform, async_add_entities: AddEntitiesCallback
) -> None:
    """Discover late confirmations and replacements exactly once per platform."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def discover() -> None:
        added: list[_StereoEntity] = []
        for uid, pair in coordinator.stereo_pairs.items():
            digest = pair.pair_id
            if not digest or digest in known or uid not in coordinator.entities:
                continue
            known.add(digest)
            if platform == Platform.SENSOR:
                added.append(StereoTopology(coordinator, uid, digest, "topology"))
            else:
                added.append(StereoConnectivity(coordinator, uid, digest, "online"))
        if added:
            async_add_entities(added)

    discover()
    entry.async_on_unload(coordinator.async_add_listener(discover))
