"""HA owns its mDNS engine across successful and cancelled SberCast lookups."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import zeroconf.asyncio
from homeassistant.components import zeroconf as ha_zeroconf

from custom_components.sberhome.audio.manager import async_resolve_speaker


@pytest.mark.parametrize("cancel", [False, True], ids=["success", "cancel"])
async def test_local_audio_borrows_ha_zeroconf_without_constructing_or_closing_it(
    hass, monkeypatch, cancel
):
    """Constructing a bare AsyncZeroconf can wrap HA's own intercepted singleton."""
    entered = asyncio.Event()
    device = SimpleNamespace(serial="SN1", product="sberboom-r2", canonical_id="sberboom-r2_SN1")
    info = SimpleNamespace(
        properties={b"id": b"SN1", b"type": b"sberboom-r2"},
        port=20000,
        parsed_scoped_addresses=lambda: ["192.0.2.7"],
        parsed_addresses=lambda: ["192.0.2.7"],
    )

    async def lookup():
        entered.set()
        if cancel:
            await asyncio.Event().wait()

    async def shared_lookup(*_args, **_kwargs):
        await lookup()
        return info

    async def private_lookup(*_args, **_kwargs):
        await lookup()
        return True

    core = SimpleNamespace(
        done=False,
        async_wait_for_start=AsyncMock(),
        async_unregister_all_services=AsyncMock(),
        _async_close=AsyncMock(),
    )
    shared = SimpleNamespace(
        zeroconf=core,
        async_get_service_info=AsyncMock(side_effect=shared_lookup),
        async_close=AsyncMock(),
    )
    getter = AsyncMock(return_value=shared)
    monkeypatch.setattr(ha_zeroconf, "async_get_async_instance", getter)

    # Model HA's duplicate-instance catcher at the constructor boundary only.
    # A mistaken private AsyncZeroconf remains the real library wrapper: its
    # close would withdraw registrations and close core without calling shared.async_close.
    duplicate_constructor = Mock(return_value=core)
    monkeypatch.setattr(zeroconf.asyncio, "Zeroconf", duplicate_constructor)
    info.async_request = private_lookup
    monkeypatch.setattr(zeroconf.asyncio, "AsyncServiceInfo", lambda *_args: info)

    resolving = asyncio.create_task(async_resolve_speaker(hass, device))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        if cancel:
            resolving.cancel()
            with pytest.raises(asyncio.CancelledError):
                await resolving
        else:
            assert await resolving == "192.0.2.7"
    finally:
        if not resolving.done():
            resolving.cancel()
        await asyncio.gather(resolving, return_exceptions=True)

    core.async_unregister_all_services.assert_not_awaited()
    core._async_close.assert_not_awaited()
    shared.async_close.assert_not_awaited()
    duplicate_constructor.assert_not_called()
    getter.assert_awaited_once_with(hass)
    shared.async_get_service_info.assert_awaited_once_with(
        "_staros._tcp.local.", "sberboom-r2_SN1._staros._tcp.local.", timeout=4000
    )
