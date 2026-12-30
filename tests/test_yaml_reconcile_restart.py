"""Use the HA reload path, including real YAML packages and a lossy cloud response."""

import asyncio
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError

from custom_components.sberhome.const import DOMAIN

from .test_setup_live import INTENT

PATH = "/scenario/v2/scenario"


async def reload_yaml(hass):
    return await hass.services.async_call(
        DOMAIN, "reload_intents", {}, blocking=True, return_response=True
    )


async def test_restart_after_cloud_dropped_description(hass, setup_sberhome, fake_cloud):
    fake_cloud.on("POST", PATH, {"result": {"id": "cloud-1", "name": "Утро"}})
    entry = await setup_sberhome(options={}, config={"intents": [{**INTENT, "slug": "morning"}]})
    [create] = fake_cloud.sent("POST", PATH)
    body = fake_cloud.body(create)
    assert "slug=morning" in body["description"]
    fake_cloud.scenarios.append({**body, "id": "cloud-1", "description": ""})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert len(fake_cloud.sent("POST", PATH)) == 1
    assert not fake_cloud.sent("PUT", PATH + "/cloud-1")


async def test_reload_reads_ha_packages(hass, setup_sberhome, fake_cloud, tmp_path, monkeypatch):
    await setup_sberhome(options={})
    fake_cloud.on("POST", PATH, {"id": "cloud-1", "name": "Утро"})
    (tmp_path / "configuration.yaml").write_text(
        "homeassistant:\n  packages: !include_dir_named packages\n"
    )
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/sber.yaml").write_text(
        "sberhome:\n"
        "  intents:\n"
        "    - name: Утро\n"
        "      slug: morning\n"
        "      phrases: [доброе утро]\n"
        "      actions: [{type: ha_event_only}]\n"
        "  listeners:\n"
        "    - name: Время\n"
        "      filter: {trigger_type: TIME}\n"
    )
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    result = await reload_yaml(hass)
    assert (result["intents_count"], result["listeners_count"]) == (1, 1)
    assert len(fake_cloud.sent("POST", PATH)) == 1


async def test_concurrent_reload_cannot_create_twice(hass, setup_sberhome, fake_cloud):
    await setup_sberhome(options={})
    fake_cloud.on("POST", PATH, {"id": "cloud-1", "name": "Утро"})
    config = {DOMAIN: {"intents": [{**INTENT, "slug": "morning"}]}}
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        responses = await asyncio.gather(
            reload_yaml(hass), reload_yaml(hass), return_exceptions=True
        )
    assert len(fake_cloud.sent("POST", PATH)) == 1, responses
    assert sum(isinstance(item, HomeAssistantError) for item in responses) == 1
    # A missing list item and a temporary 404 must not clear the link.
    [create] = fake_cloud.sent("POST", PATH)
    fake_cloud.scenarios.append({**fake_cloud.body(create), "id": "cloud-1", "description": ""})
    with patch("homeassistant.config.load_yaml_config_file", return_value=config):
        response = await reload_yaml(hass)
    assert next(iter(response["results"].values()))["unchanged"] == ["morning"]
