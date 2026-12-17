"""Импорт через штатные параметры HA без установки SberStack UI."""

from __future__ import annotations

import pytest
import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.sberhome.const import (
    CONF_ENABLED_DEVICE_IDS,
    CONF_ENABLED_DEVICE_UIDS,
    CONF_SCAN_INTERVAL,
)

from .fake_cloud import FakeSberCloud, device


async def _open_import(hass, entry):
    options = hass.config_entries.options
    menu = await options.async_init(entry.entry_id)
    assert "devices" in menu["menu_options"]
    return await options.async_configure(menu["flow_id"], {"next_step_id": "devices"})


async def test_first_import_and_removal(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud
) -> None:
    fake_cloud.devices = [device("lamp"), device("other"), device("mystery", image_set_type="foo")]
    entry = await setup_sberhome(options={CONF_ENABLED_DEVICE_IDS: [], CONF_SCAN_INTERVAL: 45})
    assert hass.states.get("light.lamp") is None
    form = await _open_import(hass, entry)
    assert form["type"] is FlowResultType.FORM
    schema = form["data_schema"]
    with pytest.raises(vol.Invalid):
        schema({CONF_ENABLED_DEVICE_IDS: ["mystery"]})
    options = hass.config_entries.options
    result = await options.async_configure(form["flow_id"], {CONF_ENABLED_DEVICE_IDS: ["lamp"]})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options[CONF_ENABLED_DEVICE_UIDS] == ["SN-lamp"]
    assert entry.options[CONF_SCAN_INTERVAL] == 45
    assert hass.states.get("light.lamp") is not None
    assert hass.states.get("light.other") is None

    form = await _open_import(hass, entry)
    await options.async_configure(form["flow_id"], {CONF_ENABLED_DEVICE_IDS: []})
    await hass.async_block_till_done()
    assert entry.options[CONF_ENABLED_DEVICE_UIDS] == []
    assert hass.states.get("light.lamp") is None


async def test_import_preserves_invisible_and_unsupported_selections(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud
) -> None:
    fake_cloud.devices = [device("lamp"), device("other"), device("mystery", image_set_type="foo")]
    entry = await setup_sberhome(
        options={CONF_ENABLED_DEVICE_UIDS: ["SN-lamp", "SN-offline", "SN-mystery"]}
    )
    form = await _open_import(hass, entry)
    (key,) = form["data_schema"].schema
    assert key.description["suggested_value"] == ["lamp"]
    await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_ENABLED_DEVICE_IDS: ["other"]}
    )
    await hass.async_block_till_done()
    assert set(entry.options[CONF_ENABLED_DEVICE_UIDS]) == {"SN-other", "SN-offline", "SN-mystery"}


async def test_unchanged_implicit_selection_stays_implicit(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud
) -> None:
    fake_cloud.devices = [device("lamp")]
    entry = await setup_sberhome(options={})
    form = await _open_import(hass, entry)
    await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_ENABLED_DEVICE_IDS: ["lamp"]}
    )
    await hass.async_block_till_done()
    assert CONF_ENABLED_DEVICE_UIDS not in entry.options
    assert CONF_ENABLED_DEVICE_IDS not in entry.options


async def test_import_rejects_stale_form(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud
) -> None:
    fake_cloud.devices = [device("lamp"), device("other")]
    entry = await setup_sberhome(options={CONF_ENABLED_DEVICE_IDS: []})
    form = await _open_import(hass, entry)
    await entry.runtime_data.async_enable_device("other")
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_ENABLED_DEVICE_IDS: ["lamp"]}
    )
    assert result["reason"] == "devices_changed"
    assert entry.options[CONF_ENABLED_DEVICE_UIDS] == ["SN-other"]


async def test_empty_or_unloaded_entry_preserves_options(
    hass: HomeAssistant, setup_sberhome
) -> None:
    entry = await setup_sberhome(options={CONF_ENABLED_DEVICE_UIDS: ["SN-offline"]})
    assert (await _open_import(hass, entry))["reason"] == "no_devices"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await _open_import(hass, entry))["reason"] == "not_loaded"
    assert entry.options[CONF_ENABLED_DEVICE_UIDS] == ["SN-offline"]
