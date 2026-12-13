"""Feed the wizard output into HA's automation engine. No real services are loaded."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from homeassistant.setup import async_setup_component

WWW = Path(__file__).resolve().parents[2] / "custom_components" / "sberhome" / "www"


@pytest.fixture
def generated_music(tmp_path):
    """Import the production generator with just its DOM dependencies stubbed."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for wizard tests")
    (tmp_path / "components").mkdir()
    (tmp_path / "i18n").mkdir()
    (tmp_path / "lit-base.js").write_text("export const LitElement=class {}, html='', css='';")
    (tmp_path / "panel-ui.js").write_text("export const panelBase='';")
    (tmp_path / "i18n/index.js").write_text("export const Localized = cls => cls;")
    (tmp_path / "package.json").write_text('{"type":"module"}')
    (tmp_path / "components/sberhome-json-block.js").write_text("export {};")
    shutil.copyfile(
        WWW / "components/sberhome-intent-automation.js",
        tmp_path / "components/sberhome-intent-automation.js",
    )
    script = """
        globalThis.customElements = {define() {}};
        const {automationYaml} = await import('./components/sberhome-intent-automation.js');
        console.log(automationYaml({id:'001', name:'Утро: "кофе"'}, 'music',
          {id:'media_player.pair', name:'Пара', device:'ha-pair'}, true, 'Рок: "утро"'));
    """
    raw = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return yaml.safe_load(raw.stdout)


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
