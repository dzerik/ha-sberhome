"""Use real Home Assistant registries and one fake Gateway account."""

import json

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sberhome.const import CONF_ENABLED_DEVICE_UIDS, DOMAIN
from custom_components.sberhome.diagnostics import async_get_config_entry_diagnostics
from custom_components.sberhome.websocket_api._common import find_ha_device
from tests.stereo_fixtures import DIGEST, cloud_snapshot, member, parent

IDENTIFIERS = {("sber_stereo_pair", DIGEST)}
ONLY_PARENT = {CONF_ENABLED_DEVICE_UIDS: ["cloud-uuid"]}


async def test_speaker_unlink_preserves_sboom_and_legacy_select(hass, setup_sberhome, fake_cloud):
    cloud_snapshot(fake_cloud)
    home = await setup_sberhome(options={CONF_ENABLED_DEVICE_UIDS: ["cloud-uuid", "a" * 24]})
    sboom = MockConfigEntry(domain="sboom_ha")
    sboom.add_to_hass(hass)
    devices = dr.async_get(hass)
    registry = er.async_get(hass)
    speaker = devices.async_get_or_create(
        config_entry_id=sboom.entry_id, identifiers={("sber_speaker", "a" * 24)}, name="SBoom"
    )
    player = registry.async_get_or_create(
        "media_player", "sboom_ha", "local", config_entry=sboom, device_id=speaker.id
    )
    old = registry.async_get_entity_id("select", DOMAIN, "L_position")
    registry.async_update_entity(old, disabled_by=None)
    await hass.config_entries.async_reload(home.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(old).state == "left"
    await home.runtime_data.async_disable_device("L")
    await hass.async_block_till_done()
    assert registry.async_get(old) is None
    assert devices.async_get(speaker.id).config_entries == {sboom.entry_id}
    assert registry.async_get(player.entity_id) == player
    assert hass.states.get(entity(hass)).attributes["left_entity_id"] == player.entity_id


def entity(hass, domain="sensor", key="topology", digest=DIGEST):
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"stereo_{digest}_{key}")


@pytest.mark.parametrize("sboom_first", [False, True])
async def test_shared_device_in_both_setup_orders(hass, setup_sberhome, fake_cloud, sboom_first):
    cloud_snapshot(fake_cloud)
    registry = dr.async_get(hass)
    sboom = MockConfigEntry(domain="sboom_ha", title="Boom")
    sboom.add_to_hass(hass)

    def create():
        return registry.async_get_or_create(
            config_entry_id=sboom.entry_id, identifiers=IDENTIFIERS, name="SBoom"
        )

    if sboom_first:
        create()
    entry = await setup_sberhome(options=ONLY_PARENT)
    coordinator = entry.runtime_data
    pair = find_ha_device(hass, coordinator, "P")
    assert pair and pair.identifiers == IDENTIFIERS
    assert registry.async_get_device(identifiers={(DOMAIN, "cloud-uuid")}) is None
    assert create().id == pair.id
    # HA applies suggested_area at creation only. An existing area is user's choice.
    assert bool(pair.area_id) is not sboom_first
    assert "P" not in coordinator._hub_device_ids()
    sensor = entity(hass)
    state = hass.states.get(sensor)
    assert state.state == "confirmed"
    assert state.attributes["left_name"] == state.attributes["right_name"] == "Boom"
    assert "left_entity_id" not in state.attributes
    assert hass.states.get(entity(hass, "binary_sensor", "online")).state == "on"
    registry.async_update_device(pair.id, name_by_user="User")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert find_ha_device(hass, entry.runtime_data, "P").name_by_user == "User"
    assert entity(hass) == sensor
    assert len(er.async_entries_for_device(er.async_get(hass), pair.id)) == 2


async def test_late_pair_lost_child_and_replacement(hass, setup_sberhome, fake_cloud):
    cloud_snapshot(fake_cloud, R=None)
    entry = await setup_sberhome(options=ONLY_PARENT)
    coord = entry.runtime_data
    assert not entity(hass) and find_ha_device(hass, coord, "P") is None

    async def refresh(**kwargs):
        cloud_snapshot(fake_cloud, **kwargs)
        await coord.async_refresh()
        await hass.async_block_till_done()

    await refresh()
    sensor = entity(hass)
    assert hass.states.get(sensor).state == "confirmed"
    await refresh(
        R=None, P=parent(reported_state=[{"key": "online", "type": "BOOL", "bool_value": False}])
    )
    assert hass.states.get(sensor).state == "incomplete"
    assert "right_name" not in hass.states.get(sensor).attributes
    assert hass.states.get(entity(hass, "binary_sensor", "online")).state == "off"
    await refresh(R=member("R", "b" * 24, "left"), P=parent(reported_state=[]))
    assert hass.states.get(sensor).state == "conflict"
    assert hass.states.get(entity(hass, "binary_sensor", "online")).state == "unknown"
    await refresh(R=member("R", "e" * 24, "right"))
    new = coord.stereo_pairs["P"].pair_id
    assert new != DIGEST and hass.states.get(sensor).state == "unavailable"
    assert hass.states.get(entity(hass, digest=new)).state == "confirmed"
    await refresh()
    assert hass.states.get(sensor).state == "confirmed"
    assert hass.states.get(entity(hass, digest=new)).state == "unavailable"
    await refresh(P=None)
    assert hass.states.get(sensor).state == "unavailable"
    await refresh()
    assert entity(hass) == sensor and hass.states.get(sensor).state == "confirmed"


async def test_physical_channel_and_diagnostic_aliases(hass, setup_sberhome, fake_cloud):
    cloud_snapshot(fake_cloud)
    entry = await setup_sberhome(
        options={
            CONF_ENABLED_DEVICE_UIDS: ["cloud-uuid", "a" * 24, "b" * 24],
            "audio_output": {"a" * 24: False},
        }
    )
    registry = er.async_get(hass)
    sensor = registry.async_get_entity_id("sensor", DOMAIN, "L_stereo_channel")
    assert hass.states.get(sensor).state == "left"
    select = registry.async_get_entity_id("select", DOMAIN, "L_position")
    assert registry.async_get(select).disabled and hass.states.get(select) is None
    diagnostic = await async_get_config_entry_diagnostics(hass, entry)
    data = json.dumps(diagnostic, default=str)
    assert all(value not in data for value in ("cloud-uuid", "a" * 24, "b" * 24, DIGEST))
    assert diagnostic["stereo_pairs"] == [
        {"status": "confirmed", "parent": "pair_1", "left": "pair_1_left", "right": "pair_1_right"}
    ]
