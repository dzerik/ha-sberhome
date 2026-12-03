"""Instance-owned multi-peer StarPTP socket, continuously sampled on UDP10001."""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import secrets
import struct
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Protocol, cast

from .errors import CastClockError, CastProtocolError

_HEADER = struct.Struct("<BH")
_STAMP = struct.Struct("<BHQ")


def validate_host(host: str) -> str:
    """Only a discovered individual LAN IPv4 is a valid audio peer."""
    address = ipaddress.IPv4Address(host)
    if (
        address.is_multicast
        or address.is_unspecified
        or address.is_reserved
        or address.is_loopback
        or address.is_link_local
    ):
        raise ValueError("An individual LAN IPv4 address is required")
    return str(address)


@dataclass(frozen=True)
class ClockEstimate:
    """Monotonic local-minus-remote time and one-way delay in microseconds."""

    offset_us: int
    delay_us: int
    samples: int


@dataclass(frozen=True)
class _Sample:
    started_us: int
    low: int
    high: int
    delay_us: int


@dataclass
class _Peer:
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    samples: deque[_Sample] = field(default_factory=lambda: deque(maxlen=3))
    references: int = 0
    sequence: int = field(default_factory=lambda: secrets.randbelow(65536))
    sent_us: int | None = None
    sync: tuple[int, int] | None = None
    next_reply_us: int = 0
    accepted: ClockEstimate | None = None
    accepted_us: int | None = None


class PtpEndpoint(Protocol):
    """The datagram transport boundary, independently injectable for offline tests."""

    def sendto(self, data: bytes, addr: tuple[str, int]) -> None: ...
    def close(self) -> None: ...


class ClockLease:
    """One active session's reference to a continuously refreshed peer clock."""

    def __init__(self, clock: StarPtpClock, host: str) -> None:
        self._clock = clock
        self._host = host
        self._closed = False

    @property
    def estimate(self) -> ClockEstimate:
        """Fail promptly when sync disappeared instead of using stale time forever."""
        if self._closed:
            raise CastClockError("Audio clock lease is closed", diagnostic_code="clock_closed")
        return self._clock.estimate(self._host)

    @property
    def running_estimate(self) -> ClockEstimate:
        """Allow bounded holdover after Start, without relaxing initial synchronization."""
        if self._closed:
            raise CastClockError("Audio clock lease is closed", diagnostic_code="clock_closed")
        return self._clock.running_estimate(self._host)

    async def async_close(self) -> None:
        """Release the peer once; the last lease closes the shared socket."""
        if not self._closed:
            self._closed = True
            await self._clock._release(self._host)


EndpointFactory = Callable[[asyncio.DatagramProtocol], Awaitable[PtpEndpoint]]


class _PtpEndpoint(asyncio.DatagramProtocol):
    """Keep old/intentional transport closure callbacks out of a reused owner."""

    def __init__(self, owner: asyncio.DatagramProtocol) -> None:
        self._owner = owner
        self.transport: asyncio.DatagramTransport | None = None
        self._closed = False

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self._closed:
            self._owner.datagram_received(data, addr)

    def error_received(self, exc: Exception) -> None:
        if not self._closed:
            self._owner.error_received(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if not self._closed:
            self._closed = True
            self._owner.connection_lost(exc)

    def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
        if self._closed:
            raise OSError(errno.EBADF, "PTP endpoint is closed")
        assert self.transport is not None
        self.transport.sendto(data, addr)

    def close(self) -> None:
        self._closed = True
        assert self.transport is not None
        self.transport.close()


async def _endpoint_factory(protocol: asyncio.DatagramProtocol) -> PtpEndpoint:
    endpoint = _PtpEndpoint(protocol)
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: endpoint, local_addr=("0.0.0.0", 10001)
    )
    endpoint.transport = cast(asyncio.DatagramTransport, transport)
    return endpoint


class StarPtpClock(asyncio.DatagramProtocol):
    """One receive loop dispatches by peer IP; never reuse-port competing sockets.

    Inject one instance into every session in a config entry. The socket is
    opened lazily and closed on last release or explicit shutdown. Unknown
    source addresses, duplicate, stale and high-RTT responses cannot seed a clock.
    """

    def __init__(
        self,
        *,
        endpoint_factory: EndpointFactory = _endpoint_factory,
        now_us: Callable[[], int] = lambda: time.monotonic_ns() // 1000,
        probe_interval: float = 0.25,
        timeout: float = 5.0,
    ) -> None:
        self._factory = endpoint_factory
        self._now = now_us
        self._interval = probe_interval
        self._timeout = timeout
        self._peers: dict[str, _Peer] = {}
        self._transport: PtpEndpoint | None = None
        self._runner: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._failure = False

    async def async_acquire(self, host: str) -> ClockLease:
        """Wait for three fresh consistent samples, retaining continuous refresh."""
        host = validate_host(host)
        async with self._lock:
            peer = self._peers.setdefault(host, _Peer())
            peer.references += 1
            try:
                if self._transport is None:
                    self._failure = False
                    self._transport = await self._factory(self)
                    self._runner = asyncio.create_task(self._run())
            except BaseException:
                peer.references -= 1
                if not peer.references:
                    self._peers.pop(host, None)
                raise
        try:
            async with asyncio.timeout(self._timeout):
                await peer.ready.wait()
            self.estimate(host)
            return ClockLease(self, host)
        except BaseException as error:
            await self._release(host)
            if isinstance(error, TimeoutError):
                raise self._clock_error(
                    host, "Audio clock synchronization timed out", "clock_timeout"
                ) from None
            raise

    def estimate(self, host: str) -> ClockEstimate:
        """Keep a validated estimate fresh by measurement time, not window age.

        Three consistent samples within one second establish synchronization.
        Thereafter older samples are supporting bounds, not evidence that the
        newest measurement is stale. A Wi-Fi RTT outlier must not invalidate a
        recent accepted estimate. Only a consistent bounded-RTT observation can
        advance its deadline; property reads never prolong its lifetime.
        """
        peer = self._peers.get(host)
        now = self._now()
        if self._failure:
            raise self._clock_error(host, "Audio clock transport failed", "clock_transport_error")
        if peer is None or len(peer.samples) < 3:
            raise self._clock_error(host, "Audio clock is not synchronized", "clock_not_ready")
        samples = peer.samples
        low, high = max(s.low for s in samples), min(s.high for s in samples)
        newest = samples[-1].started_us
        initial_window = all(0 <= now - s.started_us <= 1_000_000 for s in samples)
        rolling_window = (
            peer.accepted_us is not None and 0 <= newest - peer.accepted_us <= 1_000_000
        )
        if low <= high and 0 <= now - newest <= 1_000_000 and (initial_window or rolling_window):
            best = min(samples, key=lambda sample: sample.delay_us)
            peer.accepted = ClockEstimate(
                max(low, min(high, best.low + best.delay_us)), best.delay_us, 3
            )
            peer.accepted_us = newest
        if (
            peer.accepted is None
            or peer.accepted_us is None
            or not 0 <= now - peer.accepted_us <= 1_000_000
        ):
            raise self._clock_error(host, "Audio clock synchronization is stale", "clock_stale")
        return peer.accepted

    def _clock_error(self, host: str, message: str, code: str) -> CastClockError:
        peer = self._peers.get(host)
        samples = peer.samples if peer is not None else ()
        age = (
            self._now() - peer.accepted_us
            if peer is not None and peer.accepted_us is not None
            else None
        )
        width = (
            min(sample.high for sample in samples) - max(sample.low for sample in samples)
            if samples
            else None
        )
        return CastClockError(
            message,
            diagnostic_code=code,
            age_us=age,
            sample_count=len(samples),
            intersection_width_us=width,
            sequence=peer.sequence if peer is not None else None,
        )

    def running_estimate(self, host: str) -> ClockEstimate:
        """Hold an established clock for less than 10s since its last accepted sample.

        The native TV StarPTP configuration uses a 10s master timeout. This is
        a bounded running policy, not a claim about R2 firmware configuration:
        Start still requires three consistent samples in 1s. Our measured R2
        long-run drift was 1.91–5.85ppm, so short missing-probe bursts need not
        abort already scheduled audio. No read, bad RTT or inconsistent window
        can renew this deadline; only the normal validated estimator can.
        """
        try:
            return self.estimate(host)
        except CastClockError as error:
            if error.diagnostic_code != "clock_stale":
                raise
            peer = self._peers.get(host)
            if (
                peer is not None
                and peer.accepted is not None
                and peer.accepted_us is not None
                and 0 <= self._now() - peer.accepted_us < 10_000_000
            ):
                return peer.accepted
            raise

    async def _run(self) -> None:
        try:
            while True:
                for host, peer in tuple(self._peers.items()):
                    assert self._transport is not None
                    peer.sequence = (peer.sequence + 1) & 0xFFFF
                    now = self._now()
                    self._transport.sendto(_STAMP.pack(0x10, 0, now), (host, 10001))
                    peer.sent_us = self._now()
                    self._transport.sendto(_HEADER.pack(0x11, peer.sequence), (host, 10001))
                await asyncio.sleep(self._interval)
        except OSError:
            self._transport_failed()

    def _transport_failed(self) -> None:
        self._failure = True
        for peer in self._peers.values():
            peer.ready.set()

    def error_received(self, exc: Exception) -> None:
        # ICMP failures don't identify a peer on this shared socket. Only local
        # descriptor/shutdown failures unambiguously invalidate every clock.
        if (
            self._peers
            and isinstance(exc, OSError)
            and exc.errno in (errno.EBADF, errno.ENOTSOCK, errno.ESHUTDOWN)
        ):
            self._transport_failed()

    def connection_lost(self, exc: Exception | None) -> None:
        if self._peers:
            self._transport_failed()

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Respond to receiver requests and correlate probes only for leased peers."""
        peer = self._peers.get(addr[0])
        if peer is None or len(data) < _HEADER.size or self._transport is None:
            return
        now = self._now()
        kind, sequence = _HEADER.unpack_from(data)
        if kind == 0x11 and len(data) == _HEADER.size:
            if now >= peer.next_reply_us:
                self._transport.sendto(_STAMP.pack(0x12, sequence, now), addr)
                peer.next_reply_us = now + 20_000
            return
        if len(data) != _STAMP.size:
            return
        _, _, remote = _STAMP.unpack(data)
        if not remote:
            return
        if kind == 0x10:
            peer.sync = (now, now - remote)
            return
        if kind != 0x12 or sequence != peer.sequence or peer.sent_us is None:
            return
        sent, peer.sent_us = peer.sent_us, None
        sync, peer.sync = peer.sync, None
        rtt = now - sent
        if not 0 <= rtt <= 100_000:
            return
        low, high, delay = sent - remote, now - remote, rtt // 2
        if sync is not None and 0 <= now - sync[0] <= 1_000_000:
            sync_delay = (sync[1] - low) // 2
            if 0 <= sync_delay <= rtt:
                high, delay = min(high, sync[1]), sync_delay
        peer.samples.append(_Sample(sent, low, high, delay))
        try:
            self.estimate(addr[0])
        except CastProtocolError:
            return
        peer.ready.set()

    async def _release(self, host: str) -> None:
        async with self._lock:
            peer = self._peers.get(host)
            if peer is not None:
                peer.references -= 1
                if peer.references <= 0:
                    self._peers.pop(host)
            if not self._peers:
                await self._close_socket()

    async def _close_socket(self) -> None:
        runner, self._runner = self._runner, None
        if runner is not None:
            runner.cancel()
            with suppress(asyncio.CancelledError):
                await runner
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def async_close(self) -> None:
        """Stop all probing and close UDP10001 during owner shutdown."""
        async with self._lock:
            self._peers.clear()
            await self._close_socket()
