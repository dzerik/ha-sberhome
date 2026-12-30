"""Use Home Assistant's shared DNS-SD cache and multicast socket for StarOS."""

import asyncio
from typing import Any

from homeassistant.components import zeroconf
from homeassistant.core import HomeAssistant
from salute_client.cast.clock import validate_host
from salute_client.sboom import (
    STAROS_SERVICE_TYPE,
    StarOSDevice,
    StarOSIdentityError,
    parse_discovery,
)
from zeroconf.asyncio import AsyncServiceBrowser

_PTR_DELAY = 0.25


async def async_discover_speaker(
    hass: HomeAssistant, canonical_id: str
) -> tuple[StarOSDevice, ...]:
    """Resolve one instance, also requesting a service listing for PTR-only speakers."""
    shared = await zeroconf.async_get_async_instance(hass)
    name = f"{canonical_id}.{STAROS_SERVICE_TYPE}"
    # The named request reads the cache first, then listens for SRV/TXT/A
    # records, including additional records in a response to a PTR query.
    lookup = asyncio.create_task(
        shared.async_get_service_info(STAROS_SERVICE_TYPE, name, timeout=4000)
    )
    try:
        done, _ = await asyncio.wait({lookup}, timeout=_PTR_DELAY)
        if done:
            info = lookup.result()
        else:
            # Only stimulate a PTR query. Never select a device by the first
            # browser event, and keep the original four-second deadline.
            async with AsyncServiceBrowser(
                shared.zeroconf, STAROS_SERVICE_TYPE, handlers=[_on_service]
            ):
                info = await lookup
    finally:
        if not lookup.done():
            lookup.cancel()
            await asyncio.gather(lookup, return_exceptions=True)
    if info is None or not info.port:
        return ()
    candidates = []
    for address in dict.fromkeys(info.parsed_scoped_addresses()):
        try:
            host = validate_host(address)
        except ValueError:
            continue
        device = parse_discovery(host, info.port, info.properties)
        if device is None:
            raise StarOSIdentityError("Missing StarOS device ID")
        candidates.append(device)
    return tuple(candidates)


def _on_service(**_event: Any) -> None:
    """The named lookup consumes the records directly from the shared cache."""
