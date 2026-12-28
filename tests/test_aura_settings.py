"""Replay the control nodes of the Aura 1.107.10 settings screens."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
from homeassistant.core import HomeAssistant
from salute_client.home.api.settings import StarosSettingsAPI
from salute_client.home.dto.device import DeviceDto

from custom_components.sberhome import binary_sensor
from custom_components.sberhome.adapters.attr_labels import async_load_attr_labels
from custom_components.sberhome.adapters.entities import map_device_to_entities
from custom_components.sberhome.adapters.staros import map_settings_screen_to_entities
from custom_components.sberhome.number import SberStarosSettingNumber


async def test_aura_controls_and_diagnostics(hass: HomeAssistant):
    await async_load_attr_labels(hass)
    screens = json.loads((Path(__file__).parent / "fixtures/aura_v18.json").read_text())

    async def post(path, *, json):
        return httpx.Response(200, json=screens[json.get("screen", "root")])

    transport = AsyncMock()
    transport.post.side_effect = post
    screen = await StarosSettingsAPI(transport).get_settings_deep("aura", "demo")
    specs = map_settings_screen_to_entities(screen, "aura", "demo")
    by_id = {spec.node_id: spec for spec in specs}
    assert len(specs) == len(by_id) == 26
    assert "starcastVolume" not in by_id
    assert by_id["led_equalizer_settings"].state == "30"
    assert by_id["equalizer__preset"].state == "Ровный"
    assert by_id["equalizer__enabled"].state == "on"
    for i, hz in enumerate((200, 364, 1200, 4000, 7400)):
        band = by_id[f"equalizer__band_{i}"]
        assert str(hz) in band.name
        assert (band.min_value, band.max_value, band.step, band.state) == (-4, 4, 0.5, 0)

    dto = DeviceDto.from_dict(
        {
            "id": "speaker",
            "image_set_type": "sber_boom",
            "serial_number": "demo",
            "full_categories": [{"slug": "sber_speaker"}, {"slug": "hub"}],
            "reported_state": [
                {"key": "staros_assistant_sounds_enabled", "type": "BOOL", "bool_value": False},
                {"key": "sub_pairing", "type": "BOOL", "bool_value": False},
            ],
        }
    )
    coord = MagicMock(hass=hass, homes=[])
    coord.devices = coord.enabled_devices = {"speaker": dto}
    coord.entities = {"speaker": map_device_to_entities(dto)}
    coord.staros_settings_entities = {"demo": specs}
    brightness = SberStarosSettingNumber(coord, by_id["LedBrightness"])
    assert brightness.name == "LED brightness"
    assert brightness.unique_id == "staros_demo_LedBrightness"
    assert brightness.native_value == 50
    for settings in (specs, []):
        coord.staros_settings_entities = {"demo": settings}
        entities = []
        await binary_sensor.async_setup_entry(hass, MagicMock(runtime_data=coord), entities.extend)
        ids = [e.unique_id for e in entities]
        assert ids.count("speaker_sub_pairing") == 1
        sounds = next(
            e for e in entities if e.unique_id == "speaker_staros_assistant_sounds_enabled"
        )
        assert sounds.entity_registry_visible_default == (not settings)
