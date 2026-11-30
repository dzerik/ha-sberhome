"""One instance socket dispatches independent clocks without cross-peer samples."""

import asyncio
import struct

import pytest

from custom_components.sberhome.aiosber.sbercast.clock import StarPtpClock
from custom_components.sberhome.aiosber.sbercast.errors import CastProtocolError


class ClockEndpoint:
    def __init__(self, clock, now):
        self.clock = clock
        self.now = now
        self.sent = []
        self.closed = False
        self.reply = True

    def sendto(self, packet, address):
        self.sent.append((packet, address))
        if packet[0] == 0x11 and self.reply:
            _, seq = struct.unpack("<BH", packet)
            offset = {"10.0.0.1": 100_000, "10.0.0.2": -200_000}[address[0]]
            remote = self.now[0] - offset
            self.clock.datagram_received(struct.pack("<BHQ", 0x10, 0, remote), address)
            self.clock.datagram_received(struct.pack("<BHQ", 0x12, seq, remote), address)

    def close(self):
        self.closed = True


async def test_two_peer_dispatch_refresh_and_refcounted_cleanup():
    now = [1_000_000]
    endpoints = []

    async def endpoint_factory(protocol):
        endpoint = ClockEndpoint(protocol, now)
        endpoints.append(endpoint)
        return endpoint

    clock = StarPtpClock(
        endpoint_factory=endpoint_factory, now_us=lambda: now[0], probe_interval=0.001
    )
    one, two = await asyncio.gather(
        clock.async_acquire("10.0.0.1"), clock.async_acquire("10.0.0.2")
    )
    assert len(endpoints) == 1
    assert one.estimate.offset_us == 100_000
    assert two.estimate.offset_us == -200_000
    assert one.estimate.samples == 3
    endpoint = endpoints[0]
    before = len(endpoint.sent)
    clock.datagram_received(struct.pack("<BH", 0x11, 42), ("10.0.0.1", 10001))
    assert endpoint.sent[before:] == [(struct.pack("<BHQ", 0x12, 42, now[0]), ("10.0.0.1", 10001))]
    clock.datagram_received(struct.pack("<BH", 0x11, 42), ("10.0.0.99", 10001))
    assert len(endpoint.sent) == before + 1
    await one.async_close()
    assert not endpoint.closed
    assert two.estimate.offset_us == -200_000
    now[0] += 2_000_000
    with pytest.raises(CastProtocolError, match="clock"):
        _ = two.estimate
    await asyncio.sleep(0.01)
    assert two.estimate.offset_us == -200_000
    await two.async_close()
    assert endpoint.closed
    await clock.async_close()


async def test_timeout_removes_peer_and_closes_socket():
    endpoints = []

    async def factory(protocol):
        endpoint = ClockEndpoint(protocol, [1_000_000])
        endpoint.reply = False
        endpoints.append(endpoint)
        return endpoint

    clock = StarPtpClock(endpoint_factory=factory, timeout=0.01, probe_interval=0.001)
    with pytest.raises(CastProtocolError):
        await clock.async_acquire("10.0.0.1")
    assert endpoints[0].closed
    await clock.async_close()


async def test_cancelled_acquire_does_not_leave_background_probe():
    endpoints = []

    async def factory(protocol):
        endpoint = ClockEndpoint(protocol, [1_000_000])
        endpoint.reply = False
        endpoints.append(endpoint)
        return endpoint

    clock = StarPtpClock(endpoint_factory=factory, probe_interval=0.001)
    task = asyncio.create_task(clock.async_acquire("10.0.0.1"))
    await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert endpoints[0].closed


@pytest.mark.parametrize(
    "host", ["hostname", "0.0.0.0", "224.0.0.1", "127.0.0.1", "255.255.255.255"]
)
async def test_ptp_requires_individual_lan_ipv4(host):
    with pytest.raises(ValueError):
        await StarPtpClock().async_acquire(host)


async def test_probe_transport_failure_wakes_acquire_and_closes_socket():
    endpoints = []

    async def factory(protocol):
        endpoint = ClockEndpoint(protocol, [1_000_000])

        def fail(packet, address):
            raise OSError("offline")

        endpoint.sendto = fail
        endpoints.append(endpoint)
        return endpoint

    clock = StarPtpClock(endpoint_factory=factory, timeout=0.01)
    with pytest.raises(CastProtocolError):
        await clock.async_acquire("10.0.0.1")
    assert endpoints[0].closed


async def test_default_endpoint_binds_one_well_known_udp_port(monkeypatch):
    from types import SimpleNamespace

    from custom_components.sberhome.aiosber.sbercast import clock as module

    bindings = []
    endpoint = object()
    protocol = StarPtpClock()

    async def create(factory, **kwargs):
        bindings.append((factory(), kwargs))
        return endpoint, protocol

    monkeypatch.setattr(
        module.asyncio, "get_running_loop", lambda: SimpleNamespace(create_datagram_endpoint=create)
    )
    assert await module._endpoint_factory(protocol) is endpoint
    assert bindings == [(protocol, {"local_addr": ("0.0.0.0", 10001)})]


async def test_failed_endpoint_creation_leaves_no_peer_reference():
    hits = []

    async def factory(protocol):
        hits.append(protocol)
        raise OSError("already bound")

    clock = StarPtpClock(endpoint_factory=factory)
    for _ in range(2):
        with pytest.raises(OSError):
            await clock.async_acquire("10.0.0.1")
    assert len(hits) == 2
    await clock.async_close()


async def test_malformed_wrong_sequence_high_rtt_and_closed_lease():
    now = [1_000_000]
    endpoints = []

    async def factory(protocol):
        endpoint = ClockEndpoint(protocol, now)
        endpoints.append(endpoint)
        return endpoint

    clock = StarPtpClock(endpoint_factory=factory, now_us=lambda: now[0], probe_interval=0.001)
    lease = await clock.async_acquire("10.0.0.1")
    endpoint = endpoints[0]
    endpoint.reply = False
    await asyncio.sleep(0.005)
    sequence = struct.unpack("<BH", endpoint.sent[-1][0])[1]
    now[0] += 100_001
    bad = [
        b"",
        b"\x12\x00\x00bad",
        struct.pack("<BHQ", 0x12, sequence, 0),
        struct.pack("<BHQ", 0x12, sequence + 1, 900_000),
        struct.pack("<BHQ", 0x12, sequence, 900_000),
    ]
    before = lease.estimate
    for packet in bad:
        clock.datagram_received(packet, ("10.0.0.1", 10001))
    assert lease.estimate == before
    await lease.async_close()
    await lease.async_close()
    with pytest.raises(CastProtocolError):
        _ = lease.estimate


async def test_live_clock_uses_newest_measurement_age_after_wifi_rtt_outlier():
    """A 213ms Wi-Fi spike must not age a 503ms-old accepted estimate to 1005ms."""
    now = [29_427_700]
    endpoints = []

    class WifiEndpoint(ClockEndpoint):
        def sendto(self, packet, address):
            if packet[0] == 0x10 and self.reply:
                now[0] += 250_000
            super().sendto(packet, address)

    async def factory(protocol):
        endpoint = WifiEndpoint(protocol, now)
        endpoints.append(endpoint)
        return endpoint

    clock = StarPtpClock(endpoint_factory=factory, now_us=lambda: now[0], probe_interval=0.001)
    lease = await clock.async_acquire("10.0.0.1")
    accepted = lease.estimate
    endpoint = endpoints[0]
    endpoint.reply = False
    last_measurement = now[0]

    # Hardware trace: the oldest of three is 1,004,639us old, but the newest
    # usable observation is only 503,138us old and all offset bounds agree.
    now[0] = last_measurement + 503_138
    assert lease.estimate == accepted

    # Merely reading the estimate cannot extend its 1s measurement deadline.
    now[0] = last_measurement + 1_000_001
    with pytest.raises(CastProtocolError, match="stale"):
        _ = lease.estimate
    await lease.async_close()


async def test_three_initial_samples_must_still_fit_one_second():
    now = [1_000_000]

    class SparseEndpoint(ClockEndpoint):
        def sendto(self, packet, address):
            if packet[0] == 0x10:
                now[0] += 600_000
            super().sendto(packet, address)

    async def factory(protocol):
        return SparseEndpoint(protocol, now)

    clock = StarPtpClock(
        endpoint_factory=factory, now_us=lambda: now[0], probe_interval=0.001, timeout=0.01
    )
    with pytest.raises(CastProtocolError):
        await clock.async_acquire("10.0.0.1")


async def test_captured_wifi_rtt_spike_does_not_discard_recent_agreed_clock():
    """Replay the three measured RTT bounds preceding the hardware failure."""
    now = [29_927_684]
    endpoints = []
    samples = iter(
        [
            (29_927_684, -134_673_818_253, -134_673_803_414),
            (30_178_675, -134_673_874_908, -134_673_803_356),
            (30_429_185, -134_673_807_139, -134_673_802_988),
        ]
    )

    class CaptureEndpoint(ClockEndpoint):
        def __init__(self, protocol):
            super().__init__(protocol, now)
            self.current = None

        def sendto(self, packet, address):
            self.sent.append((packet, address))
            if packet[0] == 0x10 and self.reply:
                self.current = next(samples)
                now[0] = self.current[0]
            elif packet[0] == 0x11 and self.reply:
                sent, low, high = self.current
                now[0] = sent + high - low
                sequence = struct.unpack("<BH", packet)[1]
                self.clock.datagram_received(
                    struct.pack("<BHQ", 0x12, sequence, sent - low), address
                )
                if sent == 30_429_185:
                    self.reply = False

    async def factory(protocol):
        endpoint = CaptureEndpoint(protocol)
        endpoints.append(endpoint)
        return endpoint

    clock = StarPtpClock(endpoint_factory=factory, now_us=lambda: now[0], probe_interval=0.001)
    lease = await clock.async_acquire("10.0.0.1")
    accepted = lease.estimate
    assert -134_673_807_139 <= accepted.offset_us <= -134_673_803_414
    endpoint = endpoints[0]
    now[0] = 30_680_260
    await asyncio.sleep(0.002)
    sequence = struct.unpack("<BH", endpoint.sent[-1][0])[1]
    now[0] += 212_873
    clock.datagram_received(
        struct.pack("<BHQ", 0x12, sequence, 30_680_260 + 134_673_805_000), ("10.0.0.1", 10001)
    )
    assert lease.estimate == accepted
    now[0] = 30_932_323
    assert lease.estimate == accepted
    now[0] = 31_429_186
    with pytest.raises(CastProtocolError, match="stale"):
        _ = lease.estimate
    await lease.async_close()
