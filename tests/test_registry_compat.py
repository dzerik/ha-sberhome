"""Legacy and scoped device registries must preserve other integrations."""

from types import SimpleNamespace
from unittest.mock import Mock

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.sberhome.const import DOMAIN
from custom_components.sberhome.devices.registry_maintenance import remove_unlinked_devices


def test_unlink_legacy_shared_device_keeps_the_other_player(monkeypatch):
    # Before registries were scoped to one config entry a speaker could have two owners.
    device = SimpleNamespace(
        id="paired",
        config_entries={"home", "sboom"},
        name="pair",
        name_by_user=None,
    )
    registry = Mock(
        spec=["async_get_device", "async_get", "async_update_device", "async_remove_device"]
    )
    registry.async_get_device.return_value = device
    registry.async_get.return_value = device
    entities = Mock()
    rows = [
        SimpleNamespace(config_entry_id="home", entity_id="sensor.pair"),
        SimpleNamespace(config_entry_id="sboom", entity_id="media_player.pair"),
    ]
    monkeypatch.setattr(dr, "async_get", lambda _hass: registry)
    monkeypatch.setattr(er, "async_get", lambda _hass: entities)
    monkeypatch.setattr(er, "async_entries_for_device", lambda *_args, **_kwargs: rows)
    cache = Mock()
    cache.get_device.return_value = None
    remove_unlinked_devices(object(), cache, {"speaker"}, "home", {})
    registry.async_get_device.assert_called_once_with(identifiers={(DOMAIN, "speaker")})
    entities.async_remove.assert_called_once_with("sensor.pair")
    registry.async_update_device.assert_called_once_with("paired", remove_config_entry_id="home")
    registry.async_remove_device.assert_not_called()
