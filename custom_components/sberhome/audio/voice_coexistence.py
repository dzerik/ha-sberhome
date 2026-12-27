"""Optional HA adapter for another local client of the same speaker socket."""

import asyncio
import ipaddress
import logging
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, cast

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from salute_client.cast.transport import CastWebSocket, WebSocketFactory

from .manager import AudioError

_LOGGER = logging.getLogger(__name__)


async def _addresses(host: str, *, resolve: bool) -> set[str]:
    try:
        return {str(ipaddress.ip_address(host))}
    except ValueError:
        if not resolve:
            return set()
        try:
            records = await asyncio.get_running_loop().getaddrinfo(
                host, 20000, type=socket.SOCK_STREAM
            )
        except OSError:
            raise AudioError("voice_transport_busy") from None
        return {str(record[4][0]) for record in records}


async def _controllers(
    hass: HomeAssistant, host: str, serial: str, *, require_transport: bool = True
) -> list[Any]:
    controllers = []
    states = {
        ConfigEntryState.LOADED,
        ConfigEntryState.SETUP_IN_PROGRESS,
        ConfigEntryState.UNLOAD_IN_PROGRESS,
    }
    for entry in sorted(hass.config_entries.async_entries("sboom_ha"), key=lambda e: e.entry_id):
        if entry.state not in states:
            continue
        coordinator = getattr(entry, "runtime_data", None)
        client = getattr(coordinator, "client", None)
        peer = getattr(client, "host", None) or entry.data.get("host")
        identity = entry.data.get("device_id")
        same_identity = isinstance(identity, str) and (
            identity == serial or identity.endswith("_" + serial)
        )
        known_identity = isinstance(identity, str) and bool(identity)
        same_host = (
            not same_identity
            and isinstance(peer, str)
            and host in await _addresses(peer, resolve=not known_identity)
        )
        if not (same_identity or same_host):
            continue
        if entry.state is not ConfigEntryState.LOADED:
            raise AudioError("voice_transport_busy")
        if require_transport and not (
            callable(getattr(coordinator, "async_cast_channel", None))
            or callable(getattr(coordinator, "async_transport_lease", None))
        ):
            raise AudioError("voice_update_required")
        controllers.append(coordinator)
    if len(controllers) > 1:
        raise AudioError("voice_transport_busy")
    return controllers


async def async_validate_voice_transport(hass: HomeAssistant, host: str, serial: str) -> None:
    """Reject incompatible local clients before synthesis or audio delivery."""
    await _controllers(hass, host, serial)


@asynccontextmanager
async def async_voice_transport_lease(
    hass: HomeAssistant, host: str, serial: str
) -> AsyncIterator[None]:
    """Yield the socket temporarily; the companion owns its own resumption."""
    controllers = await _controllers(hass, host, serial)
    async with AsyncExitStack() as stack:
        for coordinator in controllers:
            await stack.enter_async_context(coordinator.async_transport_lease())
        yield


@asynccontextmanager
async def async_speech_transport(
    hass: HomeAssistant, host: str, serial: str, *, borrow_transport: bool = False
) -> AsyncIterator[WebSocketFactory | None]:
    """Choose one transport before delivery; never replay via a second path."""
    controllers = await _controllers(hass, host, serial, require_transport=borrow_transport)
    shared = getattr(controllers[0], "async_cast_channel", None) if controllers else None
    if callable(shared):
        async with shared() as channel:
            used = False

            async def factory(_host: str, _context: ssl.SSLContext) -> CastWebSocket:
                nonlocal used
                if used:
                    raise RuntimeError("shared channel already consumed")
                used = True
                return cast(CastWebSocket, channel)

            _LOGGER.debug("Local speech transport: shared_sboom")
            yield factory
        return
    async with AsyncExitStack() as stack:
        if borrow_transport:
            for coordinator in controllers:
                await stack.enter_async_context(coordinator.async_transport_lease())
        _LOGGER.debug(
            "Local speech transport: %s",
            "legacy_lease" if borrow_transport and controllers else "direct",
        )
        yield None
