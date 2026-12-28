"""Cross-version registry lookups for live HA tests."""

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.sberhome.const import DOMAIN


def registered_devices(hass):
    registry = dr.async_get(hass)
    devices = (
        registry.devices if hasattr(registry, "async_get_devices") else registry.devices.values()
    )
    return {item.id: item for item in devices}


def owners(device):
    return {device.config_entry_id} if hasattr(device, "config_entry_id") else device.config_entries


def sole_device(registry, identifier):
    if hasattr(registry, "async_get_devices"):
        matches = list(registry.async_get_devices(identifiers={identifier}))
        assert len(matches) <= 1
        return matches[0] if matches else None
    return registry.async_get_device(identifiers={identifier})


def light_id(hass, unique_id="lamp"):
    return er.async_get(hass).async_get_entity_id("light", DOMAIN, unique_id)


def light_state(hass, unique_id):
    entity_id = light_id(hass, unique_id)
    return hass.states.get(entity_id) if entity_id else None
