"""Audio panel commands through an authenticated Home Assistant WebSocket."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.sberhome.audio.manager import AudioError
from custom_components.sberhome.websocket_api import _common, async_setup_websocket_api

from .websocket_api.conftest import Panel

pytestmark = pytest.mark.usefixtures("sberhome_integration")


@dataclass
class AudioOwner:
    """Owner boundary: mutations change the snapshot returned to the frontend."""

    enabled: bool = False
    error: Exception | None = None
    effects: list[tuple[Any, ...]] = field(default_factory=list)

    def status(self, serial: str | None = None) -> dict[str, Any]:
        return {
            "devices": []
            if serial not in (None, "speaker-one")
            else [
                {
                    "serial": "speaker-one",
                    "enabled": self.enabled,
                    "available": self.enabled,
                    "state": "idle" if self.enabled else "disabled",
                    "error": None,
                    "error_message": None,
                    "entity_id": "media_player.speaker_audio",
                    "model_supported": True,
                    "auth_available": True,
                }
            ]
        }

    async def async_configure(self, serial: str, enabled: bool) -> None:
        self.effects.append(("configure", serial, enabled))
        if self.error:
            raise self.error
        self.enabled = enabled

    async def async_test(self, serial: str) -> None:
        self.effects.append(("test", serial))
        if self.error:
            raise self.error


@pytest.fixture
async def audio_panel(hass: HomeAssistant, hass_ws_client, monkeypatch: pytest.MonkeyPatch):
    owner = AudioOwner()
    coord = SimpleNamespace(audio=owner)
    monkeypatch.setattr(
        _common, "get_config_entry", lambda _hass: SimpleNamespace(runtime_data=coord)
    )
    async_setup_websocket_api(hass)
    return Panel(await hass_ws_client(hass)), owner, coord


async def test_status_is_a_filtered_snapshot_without_mutations(audio_panel) -> None:
    panel, owner, _ = audio_panel
    response = await panel("audio/status")
    assert response["success"], response
    assert response["result"] == {
        "devices": [
            {
                "serial": "speaker-one",
                "enabled": False,
                "available": False,
                "state": "disabled",
                "error": None,
                "error_message": None,
                "entity_id": "media_player.speaker_audio",
                "model_supported": True,
                "auth_available": True,
            }
        ]
    }
    filtered = await panel("audio/status", serial="another-speaker")
    assert filtered["result"] == {"devices": []}
    assert owner.effects == []


async def test_configure_returns_confirmed_state_and_test_is_explicit(audio_panel) -> None:
    panel, owner, _ = audio_panel
    response = await panel("audio/configure", serial="speaker-one", enabled=True)
    assert response["success"], response
    assert response["result"]["devices"][0]["enabled"] is True
    assert owner.effects == [("configure", "speaker-one", True)]
    response = await panel("audio/test", serial="speaker-one")
    assert response["success"], response
    assert response["result"] == {"success": True}
    assert owner.effects[-1] == ("test", "speaker-one")
    response = await panel("audio/configure", serial="speaker-one", enabled=False)
    assert response["result"]["devices"][0]["enabled"] is False
    assert response["result"]["devices"][0]["entity_id"] == "media_player.speaker_audio"


@pytest.mark.parametrize(
    "command,fields",
    [
        ("audio/status", {}),
        ("audio/configure", {"serial": "s", "enabled": True}),
        ("audio/test", {"serial": "s"}),
    ],
)
@pytest.mark.parametrize("missing", ("owner", "entry"))
async def test_commands_report_not_loaded(
    audio_panel, monkeypatch, command, fields, missing
) -> None:
    panel, _, coord = audio_panel
    if missing == "owner":
        coord.audio = None
    else:
        monkeypatch.setattr(_common, "get_config_entry", lambda _hass: None)
    response = await panel(command, **fields)
    assert response["success"] is False, response
    assert response["error"]["code"] == "not_loaded"


@pytest.mark.parametrize(
    "command,fields",
    [
        ("audio/configure", {"serial": "speaker-one", "enabled": True}),
        ("audio/test", {"serial": "speaker-one"}),
    ],
)
async def test_non_admin_cannot_mutate_audio(
    hass,
    audio_panel,
    hass_ws_client,
    hass_read_only_access_token,
    command,
    fields,
) -> None:
    _, owner, _ = audio_panel
    panel = Panel(await hass_ws_client(hass, access_token=hass_read_only_access_token))
    response = await panel(command, **fields)
    assert response["success"] is False, response
    assert response["error"]["code"] == "unauthorized"
    assert owner.enabled is False
    assert owner.effects == []


@pytest.mark.parametrize(
    "command,fields",
    [
        ("audio/configure", {"enabled": True}),
        ("audio/configure", {"serial": "speaker-one"}),
        ("audio/configure", {"serial": "speaker-one", "enabled": "true"}),
        ("audio/configure", {"serial": "", "enabled": True}),
        ("audio/test", {}),
        ("audio/test", {"serial": 12}),
        ("audio/test", {"serial": ""}),
        ("audio/status", {"serial": 12}),
        ("audio/test", {"serial": "speaker-one", "url": "https://example.test/secret"}),
    ],
)
async def test_invalid_requests_never_reach_the_owner(audio_panel, command, fields) -> None:
    panel, owner, _ = audio_panel
    response = await panel(command, **fields)
    assert response["success"] is False, response
    assert response["error"]["code"] == "invalid_format"
    assert owner.effects == []


@pytest.mark.parametrize(
    "command,fields",
    [
        ("audio/configure", {"serial": "speaker-one", "enabled": True}),
        ("audio/test", {"serial": "speaker-one"}),
    ],
)
@pytest.mark.parametrize(
    "error,code",
    [
        (AudioError("audio_auth_required"), "audio_auth_required"),
        (
            RuntimeError("remote response https://private.test/?token=private-value"),
            "audio_playback_failed",
        ),
    ],
)
async def test_errors_return_safe_localized_messages(
    hass: HomeAssistant,
    audio_panel,
    command,
    fields,
    error,
    code,
) -> None:
    hass.config.language = "ru"
    panel, owner, _ = audio_panel
    owner.error = error
    response = await panel(command, **fields)
    assert response["success"] is False, response
    assert response["error"]["code"] == code
    message = response["error"]["message"]
    assert any("а" <= char.lower() <= "я" for char in message), message
    assert "private" not in message
    assert "https://" not in message
    assert owner.enabled is False
