"""Local clients yield their socket without losing config entries or entities."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState

from custom_components.sberhome.audio import AudioError


def home(*controllers):
    entries = [
        SimpleNamespace(
            entry_id=str(index),
            state=ConfigEntryState.LOADED,
            runtime_data=controller,
            data={"device_id": "serial"},
        )
        for index, controller in enumerate(controllers)
    ]
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = entries
    return hass


async def test_no_local_integration_needs_no_transport_changes():
    from custom_components.sberhome.voice_coexistence import async_voice_transport_lease

    async with async_voice_transport_lease(home(), "192.168.1.61", "serial"):
        pass


async def test_older_matching_controller_is_rejected_before_borrowing():
    from custom_components.sberhome.voice_coexistence import async_validate_voice_transport

    controller = SimpleNamespace(client=SimpleNamespace(host="192.168.1.61"))
    with pytest.raises(AudioError, match="voice_update_required"):
        await async_validate_voice_transport(home(controller), "192.168.1.61", "serial")
    # Another speaker is unrelated, even if it runs an old integration.
    hass = home(controller)
    hass.config_entries.async_entries.return_value[0].data = {}
    await async_validate_voice_transport(hass, "192.168.1.62", "other-serial")


async def test_lease_is_joined_and_restored_when_voice_is_cancelled():
    from custom_components.sberhome.voice_coexistence import async_voice_transport_lease

    events = []
    entered = asyncio.Event()

    @asynccontextmanager
    async def borrow():
        events.append("pause")
        try:
            yield
        finally:
            await asyncio.sleep(0)
            events.append("resume")

    controller = SimpleNamespace(
        client=SimpleNamespace(host="192.168.1.61"),
        async_transport_lease=borrow,
    )

    async def sending():
        async with async_voice_transport_lease(home(controller), "192.168.1.61", "serial"):
            events.append("voice")
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(sending())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["pause", "voice", "resume"]


async def test_hostname_controller_resolves_to_the_same_speaker():
    from unittest.mock import AsyncMock, patch

    from custom_components.sberhome.voice_coexistence import async_validate_voice_transport

    controller = SimpleNamespace(client=SimpleNamespace(host="speaker.local"))
    hass = home(controller)
    hass.config_entries.async_entries.return_value[0].data = {"host": "speaker.local"}
    resolved = [(2, 1, 6, "", ("192.168.1.61", 20000))]
    with (
        patch.object(asyncio.get_running_loop(), "getaddrinfo", AsyncMock(return_value=resolved)),
        pytest.raises(AudioError, match="voice_update_required"),
    ):
        await async_validate_voice_transport(hass, "192.168.1.61", "serial")


@pytest.mark.parametrize(
    "state", [ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.UNLOAD_IN_PROGRESS]
)
async def test_matching_transitional_entry_is_busy_before_runtime_assignment(state):
    from custom_components.sberhome.voice_coexistence import async_validate_voice_transport

    hass = home(SimpleNamespace())
    entry = hass.config_entries.async_entries.return_value[0]
    entry.state = state
    entry.runtime_data = None
    entry.data = {"host": "192.168.1.61"}
    with pytest.raises(AudioError, match="voice_transport_busy"):
        await async_validate_voice_transport(hass, "192.168.1.61", "serial")


async def test_unrelated_known_identity_does_not_need_hostname_resolution():
    from unittest.mock import AsyncMock, patch

    from custom_components.sberhome.voice_coexistence import async_validate_voice_transport

    controller = SimpleNamespace(client=SimpleNamespace(host="unavailable.local"))
    hass = home(controller)
    hass.config_entries.async_entries.return_value[0].data = {"device_id": "other-serial"}
    resolver = AsyncMock(side_effect=OSError("private dns details"))
    with patch.object(asyncio.get_running_loop(), "getaddrinfo", resolver):
        await async_validate_voice_transport(hass, "192.168.1.61", "serial")
    resolver.assert_not_awaited()


async def test_unknown_identity_with_failed_dns_is_safely_busy():
    from unittest.mock import AsyncMock, patch

    from custom_components.sberhome.voice_coexistence import async_validate_voice_transport

    controller = SimpleNamespace(client=SimpleNamespace(host="unavailable.local"))
    hass = home(controller)
    hass.config_entries.async_entries.return_value[0].data = {}
    with (
        patch.object(
            asyncio.get_running_loop(), "getaddrinfo", AsyncMock(side_effect=OSError("private"))
        ),
        pytest.raises(AudioError, match="voice_transport_busy"),
    ):
        await async_validate_voice_transport(hass, "192.168.1.61", "serial")


async def test_inactive_entry_does_not_borrow_its_socket():
    from custom_components.sberhome.voice_coexistence import async_voice_transport_lease

    hass = home(SimpleNamespace(client=SimpleNamespace(host="192.168.1.61")))
    hass.config_entries.async_entries.return_value[0].state = ConfigEntryState.NOT_LOADED
    async with async_voice_transport_lease(hass, "192.168.1.61", "serial"):
        pass
