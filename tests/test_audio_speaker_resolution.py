"""Regression cases for Aura discovery, changing addresses and physical speakers."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.config_entries import ConfigEntryState
from salute_client.cast import CastCertificateError
from salute_client.sboom import STAROS_SERVICE_TYPE, StarOSDevice
from websockets.exceptions import InvalidHandshake

from custom_components.sberhome.audio import discovery
from custom_components.sberhome.audio.manager import AudioError, SpeakerAudioManager

IP = "192.0.2.7"
NEW = "192.0.2.8"


def record(host=IP, serial=b"SN1"):
    return NS(
        properties={b"id": serial, b"type": b"aura"},
        port=20000,
        parsed_scoped_addresses=lambda: ["::1", "127.0.0.1", host],
    )


@pytest.fixture
def speaker(monkeypatch):
    opened = []

    @asynccontextmanager
    async def channel():
        opened.append("open")
        try:
            yield object()
        finally:
            opened.append("close")

    ctrl = NS(
        connected=True,
        client=NS(host=IP, port=20000, disconnected=asyncio.Event()),
        async_cast_channel=channel,
    )
    local = NS(
        entry_id="local",
        state=ConfigEntryState.LOADED,
        data={"device_id": "aura_SN1", "device_model": "aura", "host": IP},
        runtime_data=ctrl,
    )
    entries = [local]
    hass = NS(
        config_entries=NS(async_entries=Mock(return_value=entries), async_update_entry=Mock()),
        async_add_executor_job=AsyncMock(return_value=True),
    )
    shared = NS(zeroconf=object(), async_get_service_info=AsyncMock(return_value=record()))
    getter = AsyncMock(return_value=shared)
    monkeypatch.setattr(discovery.zeroconf, "async_get_async_instance", getter)
    session = NS(
        async_speak=AsyncMock(),
        async_send_voice=AsyncMock(return_value="done"),
        async_close=AsyncMock(),
        async_probe=AsyncMock(),
    )
    factory = Mock(return_value=session)
    device = NS(serial="SN1", product="aura", canonical_id="aura_SN1")
    backend = NS(async_devices=AsyncMock(return_value=[device]), invalidate=Mock())
    coordinator = NS(
        staros_devices=[NS(serial_number="SN1", product="aura", name="Aura")],
        enabled_device_uids=None,
    )
    manager = SpeakerAudioManager(
        hass,
        NS(data={}, options={}),
        coordinator,
        backend=backend,
        session_factory=factory,
        codec_probe=lambda: True,
    )
    return NS(
        owner=manager,
        entries=entries,
        local=local,
        ctrl=ctrl,
        opened=opened,
        getter=getter,
        shared=shared,
        factory=factory,
        session=session,
        backend=backend,
    )


@pytest.mark.parametrize("legacy", [False, True])
async def test_live_sboom_routes_speech_voice_and_audio_without_mdns(speaker, legacy):
    if not legacy:
        speaker.ctrl.active_staros_device = StarOSDevice(IP, 20000, "SN1", "aura", "Aura", None)
    speaker.local.data["host"] = NEW
    speaker.getter.side_effect = AssertionError("A live endpoint must not need mDNS")
    await speaker.owner.async_speak("SN1", "Hello")
    await speaker.owner.async_validate_voice_targets(["SN1"])
    assert await speaker.owner.async_send_voice("SN1", bytes(640)) == "done"
    await speaker.owner.async_configure("SN1", True)
    speaker.getter.assert_not_awaited()
    assert [c.args[0] for c in speaker.factory.call_args_list] == [IP, IP, IP]
    assert speaker.opened == ["open", "close"] * 2
    speaker.session.async_probe.assert_awaited_once()


async def test_offline_controller_uses_saved_address_only_after_probe(speaker):
    speaker.ctrl.client.disconnected.set()
    await speaker.owner.async_configure("SN1", True)
    speaker.session.async_probe.assert_awaited_once()
    await speaker.owner.async_speak("SN1", "Hello")
    assert speaker.session.async_probe.await_count == 2
    speaker.getter.assert_not_awaited()
    assert not speaker.opened
    speaker.session.async_speak.assert_awaited_once_with("Hello")


@pytest.mark.parametrize("identity", ["different_SN1", "aura_SN2", None])
async def test_unrelated_or_unidentified_controller_never_supplies_address(speaker, identity):
    speaker.local.data["device_id"] = identity
    speaker.shared.async_get_service_info.return_value = None
    with pytest.raises(AudioError, match="audio_unavailable"):
        await speaker.owner.async_speak("SN1", "Hello")
    assert not speaker.opened
    speaker.factory.assert_not_called()


async def test_same_ip_with_different_known_id_never_borrows_channel(speaker):
    speaker.local.data["device_id"] = "other_SN1"
    await speaker.owner.async_speak("SN1", "Hello")
    assert not speaker.opened
    speaker.getter.assert_awaited_once()


async def test_ambiguous_controller_does_not_send(speaker):
    speaker.entries.append(speaker.local)
    with pytest.raises(AudioError, match="voice_transport_busy"):
        await speaker.owner.async_speak("SN1", "Hello")
    speaker.getter.assert_not_awaited()
    speaker.factory.assert_not_called()


async def test_paused_controller_is_not_borrowed_or_bypassed(speaker):
    speaker.ctrl.active_staros_device = None
    with pytest.raises(AudioError, match="voice_transport_busy"):
        await speaker.owner.async_validate_voice_targets(["SN1"])
    assert not speaker.opened
    speaker.session.async_send_voice.assert_not_awaited()


@pytest.mark.parametrize("connected", [True, False])
async def test_lease_is_busy_even_with_closed_socket(speaker, connected):
    speaker.ctrl.connected = connected
    speaker.ctrl.staros_transport_busy = True
    speaker.ctrl.active_staros_device = None
    speaker.ctrl.client.disconnected.set()
    with pytest.raises(AudioError, match="voice_transport_busy"):
        await speaker.owner.async_validate_voice_targets(["SN1"])
    with pytest.raises(AudioError, match="voice_transport_busy"):
        await speaker.owner.async_speak("SN1", "Hello")
    speaker.factory.assert_not_called()
    speaker.getter.assert_not_awaited()


async def test_legacy_snapshot_without_busy_flag_respects_lease(speaker):
    speaker.ctrl.active_staros_device = None
    speaker.ctrl.client.disconnected.set()
    with pytest.raises(AudioError, match="voice_transport_busy"):
        await speaker.owner.async_speak("SN1", "Hello")
    speaker.factory.assert_not_called()


@pytest.mark.parametrize("saved", [True, False])
async def test_second_ipv4_is_checked_before_delivery(speaker, saved):
    speaker.ctrl.connected = False
    if not saved:
        speaker.entries.clear()
    info = record()
    info.parsed_scoped_addresses = lambda: ["::1", IP, IP, NEW]
    speaker.shared.async_get_service_info.return_value = info
    speaker.session.async_probe.side_effect = [CastCertificateError("reassigned"), None]
    await speaker.owner.async_speak("SN1", "Hello")
    assert [call.args[0] for call in speaker.factory.call_args_list] == [IP, NEW, NEW]
    speaker.session.async_speak.assert_awaited_once_with("Hello")


async def test_unloaded_controller_is_ignored_even_if_it_remembers_the_ip(speaker):
    speaker.local.state = ConfigEntryState.NOT_LOADED
    speaker.shared.async_get_service_info.return_value = record(NEW)
    await speaker.owner.async_speak("SN1", "Hello")
    assert speaker.factory.call_args.args[0] == NEW
    assert not speaker.opened
    speaker.session.async_probe.assert_not_awaited()


async def test_legacy_record_without_channel_verifies_ip_before_direct_tts(speaker):
    del speaker.ctrl.async_cast_channel
    await speaker.owner.async_speak("SN1", "Hello")
    speaker.session.async_probe.assert_awaited_once()
    speaker.getter.assert_not_awaited()
    assert not speaker.opened


async def test_voice_preflight_rejects_reassigned_ip_before_synthesis(speaker):
    speaker.ctrl.connected = False
    speaker.session.async_probe.side_effect = CastCertificateError("reassigned")
    with pytest.raises(AudioError, match="audio_certificate_mismatch"):
        await speaker.owner.async_validate_voice_targets(["SN1"])
    speaker.session.async_send_voice.assert_not_awaited()


@pytest.mark.parametrize(
    "error", [OSError(), InvalidHandshake("not a speaker"), CastCertificateError("reassigned")]
)
async def test_standalone_verified_cache_then_dhcp_change_before_delivery(speaker, error):
    speaker.entries.clear()
    speaker.shared.async_get_service_info.side_effect = [record(), record(NEW)]
    speaker.session.async_probe.side_effect = [None, error]
    for msg in ("one", "two", "three"):
        await speaker.owner.async_speak("SN1", msg)
    assert [call.args[0] for call in speaker.factory.call_args_list] == [IP, IP, IP, IP, NEW]
    assert [call.args[0] for call in speaker.session.async_speak.await_args_list] == [
        "one",
        "two",
        "three",
    ]
    assert speaker.getter.await_count == 2
    assert speaker.session.async_close.await_count == 5


@pytest.mark.parametrize("info", [None, record()])
async def test_rejected_certificate_never_reuses_the_same_address(speaker, info):
    speaker.ctrl.connected = False
    speaker.session.async_probe.side_effect = CastCertificateError("reassigned")
    speaker.shared.async_get_service_info.return_value = info
    with pytest.raises(AudioError, match="audio_certificate_mismatch"):
        await speaker.owner.async_speak("SN1", "Hello")
    speaker.backend.invalidate.assert_called_once()
    speaker.session.async_speak.assert_not_awaited()


async def test_delivery_failure_never_replays_via_discovery(speaker):
    speaker.session.async_speak.side_effect = OSError("uncertain delivery")
    with pytest.raises(AudioError, match="speech_unavailable"):
        await speaker.owner.async_speak("SN1", "Hello")
    speaker.session.async_speak.assert_awaited_once()
    speaker.getter.assert_not_awaited()
    assert speaker.opened == ["open", "close"]


@pytest.mark.parametrize("mode", ["success", "foreign", "missing", "cancel"])
async def test_slow_named_lookup_receives_ptr_records_and_releases_browser(
    speaker, monkeypatch, mode
):
    speaker.entries.clear()
    browsing = asyncio.Event()
    finished = asyncio.Event()
    closed = asyncio.Event()

    async def named(service, name, timeout):
        assert (service, name, timeout) == (
            STAROS_SERVICE_TYPE,
            "aura_SN1._staros._tcp.local.",
            4000,
        )
        try:
            await browsing.wait()
            if mode == "cancel":
                await asyncio.Event().wait()
            return record(serial={"foreign": b"SN2", "missing": b""}.get(mode, b"SN1"))
        finally:
            finished.set()

    @asynccontextmanager
    async def browse(core, service, *, handlers):
        assert core is speaker.shared.zeroconf and service == STAROS_SERVICE_TYPE
        handlers[0](zeroconf=core, service_type=service, name="other", state_change="Added")
        browsing.set()
        try:
            yield
        finally:
            closed.set()

    speaker.shared.async_get_service_info.side_effect = named
    monkeypatch.setattr(discovery, "_PTR_DELAY", 0)
    monkeypatch.setattr(discovery, "AsyncServiceBrowser", browse)
    task = asyncio.create_task(speaker.owner.async_speak("SN1", "Hello"))
    await asyncio.wait_for(browsing.wait(), timeout=1)
    if mode == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif mode == "success":
        await task
        speaker.session.async_speak.assert_awaited_once_with("Hello")
    else:
        with pytest.raises(AudioError, match="audio_certificate_mismatch"):
            await task
    assert finished.is_set() and closed.is_set()
    assert speaker.session.async_speak.await_count == int(mode == "success")


async def test_real_zeroconf_learns_aura_from_ptr_additional_records(speaker, monkeypatch):
    """Run the actual DNS parser, cache and query scheduler with all network I/O replaced."""
    from zeroconf import DNSIncoming, DNSOutgoing, ServiceInfo, Zeroconf
    from zeroconf.asyncio import AsyncZeroconf
    from zeroconf.const import _FLAGS_AA, _FLAGS_QR_RESPONSE, _TYPE_PTR

    from custom_components.sberhome.audio.manager import async_resolve_speaker

    info = ServiceInfo(
        STAROS_SERVICE_TYPE,
        f"aura_SN1.{STAROS_SERVICE_TYPE}",
        port=20000,
        properties={"id": "SN1", "type": "aura"},
        server="aura-speaker.local.",
        parsed_addresses=[IP],
        host_ttl=10,
        other_ttl=10,
    )
    response = DNSOutgoing(_FLAGS_QR_RESPONSE | _FLAGS_AA)
    response.add_answer_at_time(info.dns_pointer(), 0)
    for rr in (info.dns_service(), info.dns_text(), *info.dns_addresses()):
        response.add_additional_answer(rr)
    packet = response.packets()[0]
    questions = []

    def send(core, query, *_args, **_kwargs):
        for question in query.questions:
            questions.append((question.name, question.type))
            if (question.name, question.type) == (STAROS_SERVICE_TYPE, _TYPE_PTR):
                asyncio.get_running_loop().call_soon(
                    core.record_manager.async_updates_from_response, DNSIncoming(packet)
                )

    monkeypatch.setattr("zeroconf._core.create_sockets", lambda *args, **kw: (None, []))
    monkeypatch.setattr(Zeroconf, "async_send", send)
    speaker.entries.clear()
    shared = AsyncZeroconf()
    try:
        speaker.getter.return_value = shared
        device = speaker.backend.async_devices.return_value[0]
        assert await async_resolve_speaker(speaker.owner.hass, device) == IP
        assert (STAROS_SERVICE_TYPE, _TYPE_PTR) in questions
        questions.clear()
        assert await async_resolve_speaker(speaker.owner.hass, device) == IP
        assert not questions
        assert not shared.zeroconf.listeners
    finally:
        await shared.async_close()
