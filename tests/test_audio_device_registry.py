"""Audio entities join the real HA device without replacing its cloud metadata."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sberhome.audio_entities import (
    SberAudioEnabled,
    SberAudioPlayer,
    SberAudioStatus,
    SberAudioTest,
)
from custom_components.sberhome.const import DOMAIN


def _owner(entry: MockConfigEntry | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        entry=entry,
        states={"SN1": SimpleNamespace(name="Backend speaker alias", product="sberboom-r2")},
    )


async def test_backend_only_speaker_creates_valid_primary_device(hass: HomeAssistant) -> None:
    """The real registry rejects mixed primary/default DeviceInfo fields."""
    entry = MockConfigEntry(domain=DOMAIN, title="Sber account")
    entry.add_to_hass(hass)
    entity = SberAudioEnabled(_owner(entry), "SN1")
    entity.hass = hass
    registry = dr.async_get(hass)

    device = registry.async_get_or_create(config_entry_id=entry.entry_id, **entity.device_info)

    assert device.identifiers == {(DOMAIN, "SN1")}
    assert device.name == "Backend speaker alias"
    assert device.model == "sberboom-r2"
    assert device.manufacturer == "Sber"
    assert device.serial_number == "SN1"
    # Later audio entities link to the device created by the first one.
    other = SberAudioPlayer(_owner(entry), "SN1")
    other.hass = hass
    linked = registry.async_get_or_create(config_entry_id=entry.entry_id, **other.device_info)
    assert linked.id == device.id


@pytest.mark.parametrize(
    "entity_type", (SberAudioPlayer, SberAudioEnabled, SberAudioTest, SberAudioStatus)
)
async def test_existing_dto_device_metadata_is_preserved(
    hass: HomeAssistant,
    entity_type: type,
) -> None:
    """Link-only DeviceInfo prevents backend aliases replacing the existing DTO name/model."""
    entry = MockConfigEntry(domain=DOMAIN, title="Sber account")
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    existing = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN1")},
        name="Kitchen speaker from DTO",
        manufacturer="Sber",
        model="SBDV-00171",
        sw_version="1.105.38",
        serial_number="SN1",
    )
    existing = registry.async_update_device(existing.id, name_by_user="My kitchen")
    entity = entity_type(_owner(entry), "SN1")
    entity.hass = hass

    info = entity.device_info
    assert info == {"identifiers": {(DOMAIN, "SN1")}}
    linked = registry.async_get_or_create(config_entry_id=entry.entry_id, **info)

    assert linked.id == existing.id
    assert linked.name == "Kitchen speaker from DTO"
    assert linked.name_by_user == "My kitchen"
    assert linked.model == "SBDV-00171"
    assert linked.sw_version == "1.105.38"
    assert linked.serial_number == "SN1"


def test_unattached_entity_keeps_primary_device_info() -> None:
    """Direct entity tests and backend discovery do not need an attached HA instance."""
    entity = SberAudioEnabled(_owner(), "SN1")
    assert entity.device_info == {
        "identifiers": {(DOMAIN, "SN1")},
        "name": "Backend speaker alias",
        "manufacturer": "Sber",
        "model": "sberboom-r2",
        "serial_number": "SN1",
    }


@pytest.mark.parametrize("found", (True, False))
async def test_modern_registry_lookup_is_scoped_to_the_owner_entry(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, found: bool
) -> None:
    """Modern HA must never call the deprecated unscoped lookup, even on a miss."""
    entry = MockConfigEntry(domain=DOMAIN, title="Sber account")
    entry.add_to_hass(hass)
    requested = []

    def scoped_lookup(identifier: tuple[str, str], config_entry_id: str):
        requested.append((identifier, config_entry_id))
        return SimpleNamespace(name="Existing cloud name") if found else None

    # No legacy method: falling back to async_get_device would fail immediately.
    registry = SimpleNamespace(async_get_device_by_identifier=scoped_lookup)
    monkeypatch.setattr(dr, "async_get", lambda _hass: registry)
    entity = SberAudioPlayer(_owner(entry), "SN1")
    entity.hass = hass

    info = entity.device_info

    assert requested == [((DOMAIN, "SN1"), entry.entry_id)]
    if found:
        assert info == {"identifiers": {(DOMAIN, "SN1")}}
    else:
        assert info["name"] == "Backend speaker alias"
        assert info["model"] == "sberboom-r2"


async def test_modern_registry_without_fake_owner_entry_keeps_primary_info(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An incomplete direct-test owner cannot perform an ambiguous cross-entry lookup."""

    def scoped_lookup(*_args):
        pytest.fail("A scoped lookup needs the owning entry")

    registry = SimpleNamespace(async_get_device_by_identifier=scoped_lookup)
    monkeypatch.setattr(dr, "async_get", lambda _hass: registry)
    entity = SberAudioEnabled(_owner(), "SN1")
    entity.hass = hass

    assert entity.device_info["name"] == "Backend speaker alias"
