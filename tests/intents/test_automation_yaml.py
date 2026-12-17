"""Feed the wizard output into HA's automation engine. No real services are loaded."""

from __future__ import annotations

import pytest
import yaml
from homeassistant.setup import async_setup_component


@pytest.fixture
def generated_music():
    """Контракт YAML мастера SberStack UI для одной стереопары."""
    return yaml.safe_load(
        """
        alias: 'Утро · Пара'
        triggers:
          - trigger: event
            event_type: sberhome_intent
            event_data:
              source: sber_only
              scenario_id: "001"
              type: SUCCESS
              trigger_type: PHRASES
        actions:
          - action: sboom_ha.play_music
            data:
              device_id: ["ha-pair"]
              query: 'Рок: "утро"'
        mode: single
        """
    )


async def test_generated_automation_fires_once_only_for_successful_voice_base_event(
    hass, generated_music
):
    calls = []

    async def play(call):
        calls.append(dict(call.data))

    hass.services.async_register("sboom_ha", "play_music", play)
    assert await async_setup_component(hass, "automation", {"automation": [generated_music]})
    await hass.async_block_till_done()
    event = {
        "source": "sber_only",
        "scenario_id": "001",
        "type": "SUCCESS",
        "trigger_type": "PHRASES",
    }
    for change in (
        {"source": "listener", "slug": "voice"},
        {"scenario_id": "other"},
        {"type": "CANCELLED"},
        {"trigger_type": "TIME"},
        {"trigger_type": None},
        {},
    ):
        hass.bus.async_fire("sberhome_intent", {**event, **change})
        await hass.async_block_till_done()
    assert calls == [{"device_id": ["ha-pair"], "query": 'Рок: "утро"'}]
