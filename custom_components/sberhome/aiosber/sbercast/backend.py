"""Device identities and scoped SberCast JWTs from an injected SberID transport."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import ssl
import time as time_module
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..exceptions import NetworkError
from .errors import CastAuthError

if TYPE_CHECKING:
    from ..transport import HttpTransport


def validate_source_id(source_id: str) -> None:
    """Keep the receiver the clock master in native lexicographic election."""
    if not source_id.startswith("sberhome-audio_") or not source_id.removeprefix("sberhome-audio_"):
        raise ValueError("An independent sberhome-audio source identity is required")


def token_expiry(token: str) -> float:
    """Read expiry only; the trusted HTTPS backend authenticates this opaque JWT."""
    try:
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise ValueError
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        expiry = claims["exp"]
        if isinstance(expiry, bool) or not isinstance(expiry, (int, float)):
            raise ValueError
        if not math.isfinite(expiry):
            raise ValueError
        return float(expiry)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise CastAuthError("Invalid SberCast authorization") from None


@dataclass(frozen=True)
class CastDevice:
    """Backend identity; the public certificate and JWT are omitted from repr."""

    serial: str
    product: str
    canonical_id: str
    token: str = field(repr=False)
    certificate: str = field(repr=False)

    @property
    def fingerprint(self) -> str:
        """SHA256 of the certificate DER, never a TLS trust-on-first-use pin."""
        try:
            der = ssl.PEM_cert_to_DER_cert(self.certificate)
            # PEM decoding alone also accepts arbitrary base64, not just X509.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cadata=self.certificate)
            return hashlib.sha256(der).hexdigest()
        except (ValueError, TypeError, ssl.SSLError):
            raise CastAuthError("Invalid SberCast peer certificate") from None


class SberCastBackend:
    """Cache scoped credentials without owning or refreshing the SberID token.

    The transport must use the backend base URL and the existing SberID bearer
    authority. Concurrent callers share one refresh; cancelling a waiter does
    not cancel the HTTP request needed by other callers.
    """

    def __init__(
        self,
        transport: HttpTransport,
        source_id: str,
        *,
        time: Callable[[], float] = time_module.time,
        timeout: float = 15.0,
    ) -> None:
        validate_source_id(source_id)
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("A finite positive SberCast backend timeout is required")
        self._transport = transport
        self._source_id = source_id
        self._time = time
        self._timeout = timeout
        self._devices: tuple[CastDevice, ...] | None = None
        self._expires = 0.0
        self._generation = 0
        self._refresh: asyncio.Task[list[CastDevice]] | None = None
        self._inflight: set[asyncio.Task[list[CastDevice]]] = set()
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None

    def invalidate(self) -> None:
        """Drop trust and credentials before querying the authenticated backend again."""
        self._devices = None
        self._expires = 0.0
        self._generation += 1
        self._refresh = None

    async def async_devices(self) -> list[CastDevice]:
        """Return a defensive list; refresh only after expiry or invalidation."""
        if self._closed:
            raise RuntimeError("SberCast backend is closed")
        if self._devices is not None and self._time() < self._expires:
            return list(self._devices)
        if self._refresh is None or self._refresh.done():
            self._refresh = asyncio.create_task(self._bounded_fetch(self._generation))
            self._inflight.add(self._refresh)
            self._refresh.add_done_callback(self._fetch_finished)
        return list(await asyncio.shield(self._refresh))

    def _fetch_finished(self, task: asyncio.Task[list[CastDevice]]) -> None:
        self._inflight.discard(task)
        # Retrieve failures even if every waiting caller was cancelled.
        if not task.cancelled():
            task.exception()

    async def _bounded_fetch(self, generation: int) -> list[CastDevice]:
        try:
            # The HTTP transport deadline alone does not bound bearer acquisition
            # or a 401-triggered authority refresh, so bound the entire operation.
            async with asyncio.timeout(self._timeout):
                return await self._fetch(generation)
        except TimeoutError:
            raise NetworkError("SberCast backend request timed out") from None

    async def async_close(self) -> None:
        """Cancel and join every owned fetch, including invalidated generations.

        Shared HTTP and SberID authority remain caller-owned. Concurrent close
        calls share shutdown; cancellation of a close waiter cannot interrupt it.
        """
        if self._close_task is None:
            self._closed = True
            self.invalidate()
            self._close_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._close_task)

    async def _shutdown(self) -> None:
        tasks = tuple(self._inflight)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()

    async def _fetch(self, generation: int) -> list[CastDevice]:
        response = await self._transport.get(
            "/device_list", params={"device_id": self._source_id}, timeout=self._timeout
        )
        try:
            payload = response.json()
            raw = payload["deviceList"]
            if not isinstance(raw, list):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise CastAuthError("Invalid SberCast device list") from None
        devices = []
        expires = []
        for item in raw:
            try:
                product, serial = item["product"], item["deviceId"]
                if not all(isinstance(value, str) and value for value in (product, serial)):
                    raise ValueError
                if serial.startswith(product + "_"):
                    serial = serial.removeprefix(product + "_")
                if not serial:
                    raise ValueError
                token = item["sberCastInfo"]["token"]
                expiry = token_expiry(token)
                if expiry <= self._time():
                    raise ValueError
                device = CastDevice(
                    serial, product, product + "_" + serial, token, item["certificate"]
                )
                _ = device.fingerprint
            except (ValueError, TypeError, KeyError, CastAuthError):
                continue
            devices.append(device)
            expires.append(expiry)
        if raw and not devices:
            raise CastAuthError("No valid SberCast authorization in device list")
        if generation == self._generation:
            self._devices = tuple(devices)
            self._expires = min(expires) if expires else self._time() + 30
        return devices
