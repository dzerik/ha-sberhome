"""Verify MQTT exports against complete home inventories, independently of HA imports."""

import time
from base64 import urlsafe_b64encode
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from ..fake_cloud import device

LOGIN = "synthetic-controller"


def _external(value):
    return "scope::" + urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _child(uid, source, home="home-1"):
    return device(
        uid,
        name="Торшер",
        serial="",
        group_ids=[home],
        parent_id="root",
        external_id=_external(f"{LOGIN}-{source}"),
    )


@pytest.fixture
def inventory(hass, fake_cloud):
    entry = MockConfigEntry(domain="sber_mqtt_bridge", data={"sber_login": LOGIN})
    entry.add_to_hass(hass)
    entities = {key: SimpleNamespace(name="Торшер") for key in ("light.a", "light.b", "light.c")}
    entry.runtime_data = SimpleNamespace(
        bridge=SimpleNamespace(
            enabled_entity_ids=list(entities),
            entities=entities,
            cloud_known_entities=list(entities),
        )
    )
    fake_cloud.homes.append({"id": "home-2", "name": "Дача", "group_type": "HOME"})
    fake_cloud.devices = [
        device(
            "root",
            serial="",
            external_id=_external(LOGIN),
            device_info={"manufacturer": "Test", "model": "hub"},
        ),
        _child("a", "light.a"),
        _child("b", "light.b", "home-2"),
        device("other", name="Торшер", serial="light.c"),
    ]
    fake_cloud.devices[1]["name"]["name"] = "После переименования"
    return fake_cloud


async def test_inventory_uses_controller_and_home_without_imports(inventory, setup_sberhome, panel):
    entry = await setup_sberhome(options={"enabled_device_uids": []})
    before = entry.runtime_data.polling_count
    result = (await panel("bridge_inventory"))["result"]
    assert result["reason"] is None
    assert result["checked_at"] == entry.runtime_data.last_polling_at
    assert 0 < result["valid_for"] <= 900
    assert {h["id"] for h in result["homes"]} == {"home-1", "home-2"}
    assert result["found"] == {"light.a": "home-1", "light.b": "home-2"}
    assert result["missing"] == ["light.c"]
    assert LOGIN not in str(result) and "scope::" not in str(result)
    assert entry.runtime_data.polling_count == before


async def test_duplicate_identifier_cannot_prove_absence(inventory, setup_sberhome, panel):
    inventory.devices.append(_child("dup", "light.a"))
    await setup_sberhome()
    result = (await panel("bridge_inventory"))["result"]
    assert result["found"] == {"light.b": "home-2"}
    assert not result["missing"]


async def test_conflicting_serial_is_not_evidence(inventory, setup_sberhome, panel):
    inventory.devices[1]["serial_number"] = "light.c"
    await setup_sberhome()
    result = (await panel("bridge_inventory"))["result"]
    assert result["found"] == {"light.b": "home-2"}
    assert not result["missing"]


async def test_conflicting_parent_is_not_absence(inventory, setup_sberhome, panel):
    inventory.devices[2]["parent_id"] = "wrong"
    await setup_sberhome()
    result = (await panel("bridge_inventory"))["result"]
    assert result["found"] == {"light.a": "home-1"}
    assert result["missing"] == ["light.c"]


async def test_multiple_controllers_with_same_login_are_ambiguous(inventory, setup_sberhome, panel):
    inventory.devices.append({**inventory.devices[0], "id": "second"})
    await setup_sberhome()
    result = (await panel("bridge_inventory"))["result"]
    assert result["reason"] == "controller"
    assert not result["found"] and not result["missing"]


async def test_old_bridge_without_confirmation_metadata(hass, inventory, setup_sberhome, panel):
    [entry] = hass.config_entries.async_entries("sber_mqtt_bridge")
    del entry.runtime_data.bridge.cloud_known_entities
    await setup_sberhome()
    result = (await panel("bridge_inventory"))["result"]
    assert result["reason"] == "bridge"
    assert not result["found"] and not result["missing"]
    assert (await panel("get_devices"))["success"]


async def test_empty_controller_proves_absence(inventory, setup_sberhome, panel):
    inventory.devices = inventory.devices[:1]
    await setup_sberhome()
    result = (await panel("bridge_inventory"))["result"]
    assert result["reason"] is None
    assert result["missing"] == ["light.a", "light.b", "light.c"]


async def test_unknown_controller_cannot_prove_absence(inventory, setup_sberhome, panel):
    inventory.devices[0]["external_id"] = _external("other-controller")
    await setup_sberhome()
    result = (await panel("bridge_inventory"))["result"]
    assert result["reason"] == "controller"
    assert not result["found"] and not result["missing"]


async def test_inventory_requires_bridge(setup_sberhome, panel):
    await setup_sberhome()
    assert (await panel("bridge_inventory"))["result"]["reason"] == "bridge"


async def test_unreliable_inventory(inventory, setup_sberhome, panel):
    entry = await setup_sberhome()
    coord = entry.runtime_data
    good = coord.last_polling_at
    with patch("salute_client.home.service.device_service._DEVICES_PAGE_LIMIT", 4):
        await coord.async_refresh()
    result = (await panel("bridge_inventory"))["result"]
    assert result["reason"] == "partial" and result["checked_at"] == good
    assert not result["found"] and not result["missing"]
    coord._mark_poll_unavailable(Exception("offline"))
    coord.last_update_success = True  # A push does not repair the inventory.
    assert (await panel("bridge_inventory"))["result"]["reason"] == "failed"
    await coord.async_refresh()
    coord.inventory_updated_at = time.time() - 901
    result = (await panel("bridge_inventory"))["result"]
    assert result["reason"] == "stale" and not result["missing"]
