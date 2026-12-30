"""Optional HA adapter for another local client of the same speaker socket."""

import asyncio
import ipaddress
import logging
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from typing import Any, cast

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from salute_client.cast.transport import CastWebSocket, WebSocketFactory
from salute_client.sboom import StarOSDevice
from salute_client.sboom.const import DEFAULT_PORT

from .manager import AudioError

_LOGGER = logging.getLogger(__name__)


async def _addresses(host: str) -> set[str]:
    try:
        return {str(ipaddress.ip_address(host))}
    except ValueError:
        try:
            records = await asyncio.get_running_loop().getaddrinfo(
                host, 20000, type=socket.SOCK_STREAM
            )
        except OSError:
            raise AudioError("voice_transport_busy") from None
        return {str(record[4][0]) for record in records}


def _configured_device(entry: Any) -> StarOSDevice | None:
    data = entry.data
    identity = data.get("device_id")
    if not isinstance(identity, str) or not identity:
        return None
    return StarOSDevice(
        host=data.get("host") or "",
        port=data.get("port", DEFAULT_PORT),
        device_id=identity,
        model=data.get("device_model"),
        name=data.get("device_name", ""),
        firmware=data.get("device_firmware"),
    )


def _disconnected(coordinator: Any) -> bool:
    event = getattr(getattr(coordinator, "client", None), "disconnected", None)
    return getattr(coordinator, "connected", None) is False or (
        isinstance(event, asyncio.Event) and event.is_set()
    )


def _check_transport_busy(coordinator: Any, *, identified: bool) -> None:
    """A closed socket can belong to a lease. Only a genuine outage permits fallback."""
    busy = getattr(coordinator, "staros_transport_busy", None)
    if busy is True:
        raise AudioError("voice_transport_busy")
    # Earlier coordinators exposing only the snapshot retained connected=True
    # during a lease. Manual entries lack identity and always have a null snapshot.
    if (
        busy is None
        and identified
        and getattr(coordinator, "connected", None) is True
        and getattr(coordinator, "active_staros_device", False) is None
    ):
        raise AudioError("voice_transport_busy")


def speaker_candidates(
    hass: HomeAssistant, serial: str, product: str
) -> tuple[StarOSDevice | None, StarOSDevice | None]:
    """Get one identified SBoom connection and its saved endpoint without doing I/O."""
    saved = active = None
    for entry in hass.config_entries.async_entries("sboom_ha"):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        candidate = _configured_device(entry)
        if candidate is None or not candidate.matches(serial, product):
            continue
        if saved is not None:
            raise AudioError("voice_transport_busy")
        saved = candidate
        coordinator = getattr(entry, "runtime_data", None)
        _check_transport_busy(coordinator, identified=True)
        if coordinator is None or not callable(getattr(coordinator, "async_cast_channel", None)):
            continue
        try:
            active = coordinator.active_staros_device
        except AttributeError:
            # Earlier releases already offer a shared channel without a snapshot.
            if getattr(coordinator, "connected", None) is True and not _disconnected(coordinator):
                client = coordinator.client
                active = replace(
                    candidate, host=client.host, port=getattr(client, "port", candidate.port)
                )
    return active, saved


async def _controllers(
    hass: HomeAssistant,
    host: str,
    serial: str,
    *,
    product: str | None = None,
    require_transport: bool = True,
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
        device = _configured_device(entry)
        if device is not None:
            matches = (
                device.matches(serial, product)
                if product is not None
                else device.device_id == serial
            )
            if not matches:
                continue
        elif not isinstance(peer, str) or host not in await _addresses(peer):
            continue
        if entry.state is not ConfigEntryState.LOADED:
            raise AudioError("voice_transport_busy")
        _check_transport_busy(coordinator, identified=device is not None)
        if _disconnected(coordinator):
            continue
        if device is not None and getattr(coordinator, "active_staros_device", device) is None:
            # The identified controller is stopping or has leased its transport.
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


async def async_check_probe_allowed(
    hass: HomeAssistant, host: str, serial: str, product: str
) -> None:
    """Check lease state again after discovery, including manually configured IPs."""
    await _controllers(hass, host, serial, product=product, require_transport=False)


async def async_validate_voice_transport(
    hass: HomeAssistant, host: str, serial: str, *, product: str | None = None
) -> None:
    """Reject incompatible local clients before synthesis or audio delivery."""
    await _controllers(hass, host, serial, product=product)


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
    hass: HomeAssistant,
    host: str,
    serial: str,
    *,
    product: str | None = None,
    borrow_transport: bool = False,
) -> AsyncIterator[WebSocketFactory | None]:
    """Choose one transport before delivery; never replay via a second path."""
    controllers = await _controllers(
        hass, host, serial, product=product, require_transport=borrow_transport
    )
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
