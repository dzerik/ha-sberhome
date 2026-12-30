"""Audio owner regressions exercise resources at its injected I/O boundaries."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from salute_client.cast import CastAuthError, CastCertificateError

from custom_components.sberhome.audio.manager import AudioError, SpeakerAudioManager

SECRET = "https://private.test/audio?token=do-not-expose-this-token"


class SelectedCoordinator:
    """The real coordinator exposes selection as a property, not a method."""

    def __init__(self, known):
        self.staros_devices = known
        self.selected = None

    @property
    def enabled_device_uids(self):
        return self.selected


@pytest.fixture
async def runtime_factory(hass):
    owners = []

    def make(*, options=None, devices=None, known=None, data=None):
        device = SimpleNamespace(
            serial="SN1", product="sberboom-r2", canonical_id="sberboom-r2_SN1"
        )
        entry = MockConfigEntry(domain="sberhome", data=data or {}, options=options or {})
        entry.add_to_hass(hass)
        coord = SelectedCoordinator(
            known
            if known is not None
            else [SimpleNamespace(serial_number="SN1", product="sberboom-r2", name="Living room")]
        )
        backend = SimpleNamespace(
            async_devices=AsyncMock(return_value=devices if devices is not None else [device]),
            invalidate=lambda: None,
        )
        env = SimpleNamespace(
            entry=entry,
            coord=coord,
            backend=backend,
            sessions=[],
            sources=[],
            frames=2,
            hold=False,
            source_error=None,
            close_error=None,
            probe_error=None,
            playback_error=None,
        )

        class Source:
            title = "Local track"
            duration = None

            def __init__(self, url):
                self.url = url
                self.closed = asyncio.Event()
                self.release = asyncio.Event()

            async def __aiter__(self):
                for _ in range(env.frames):
                    yield b"x" * 160
                if env.hold:
                    await self.release.wait()
                if env.source_error:
                    raise env.source_error

            async def async_aclose(self):
                self.closed.set()
                self.release.set()
                if env.close_error:
                    raise env.close_error

        class Session:
            def __init__(self, host, target, source_id):
                self.host = host
                self.device = target
                self.source_id = source_id
                self.closed = asyncio.Event()
                self.close_count = 0

            async def async_probe(self):
                if env.probe_error:
                    raise env.probe_error

            async def async_play(self, frames, *, on_progress=None):
                if env.playback_error:
                    raise env.playback_error
                count = 0
                async for packet in frames:
                    assert len(packet) == 160
                    count += 1
                    if on_progress:
                        on_progress(count)

            async def async_close(self):
                self.close_count += 1
                self.closed.set()
                if env.close_error:
                    raise env.close_error

        def session_factory(*args):
            session = Session(*args)
            env.sessions.append(session)
            return session

        def source_factory(url):
            source = Source(url)
            env.sources.append(source)
            return source

        env.source_factory = source_factory
        env.owner = SpeakerAudioManager(
            hass,
            entry,
            coord,
            backend=backend,
            resolver=AsyncMock(return_value="192.0.2.7"),
            session_factory=session_factory,
            codec_factory=source_factory,
            codec_probe=lambda: True,
        )
        owners.append(env.owner)
        return env

    yield make
    for owner in owners:
        await owner.async_close()


async def test_lease_taken_during_first_frame_aborts_before_opening_stream(
    runtime_factory, hass, monkeypatch
):
    from homeassistant.config_entries import ConfigEntryState

    env = runtime_factory(options={"audio_output": {"SN1": True}})
    ctrl = SimpleNamespace(staros_transport_busy=False, connected=False)
    entry = SimpleNamespace(
        data={"device_id": "SN1", "host": "192.0.2.7"},
        entry_id="test",
        state=ConfigEntryState.LOADED,
        runtime_data=ctrl,
    )
    entries = hass.config_entries.async_entries
    monkeypatch.setattr(
        hass.config_entries,
        "async_entries",
        lambda domain=None, *a, **kw: (
            [entry] if domain == "sboom_ha" else entries(domain, *a, **kw)
        ),
    )
    source = env.source_factory("https://example.test/stream")

    async def delayed_frame(self):
        ctrl.staros_transport_busy = True
        yield b"x" * 160

    monkeypatch.setattr(type(source), "__aiter__", delayed_frame)
    with pytest.raises(AudioError, match="voice_transport_busy"):
        await env.owner.async_play("SN1", "https://example.test/stream")
    assert len(env.sessions) == 1
    assert env.sources[-1].closed.is_set()


async def test_saved_enabled_restart_probes_silently_and_keeps_source_identity(runtime_factory):
    env = runtime_factory(
        options={"audio_output": {"SN1": True}}, data={"audio_source_id": "sberhome-audio_saved"}
    )
    await env.owner.async_initialize()
    state = env.owner.states["SN1"]
    assert state.enabled and state.available and state.state == "idle"
    assert not env.sources
    assert env.sessions[0].closed.is_set()
    assert env.sessions[0].source_id == "sberhome-audio_saved"
    await env.owner.async_close()
    await env.owner.async_close()
    assert env.sessions[0].close_count == 1


async def test_new_source_identity_is_persisted_before_first_enable(runtime_factory):
    env = runtime_factory()
    identity = env.owner.source_id
    assert identity.startswith("sberhome-audio_")
    await env.owner.async_configure("SN1", True)
    assert env.entry.data["audio_source_id"] == identity
    assert env.sessions[0].source_id == identity


@pytest.mark.parametrize(
    "product", ["sberboom", "sberboom-mini", "sberboom-micro", "future-speaker"]
)
@pytest.mark.parametrize("discovered_by", ["settings", "backend"])
async def test_any_speaker_model_can_enable_play_and_stop(runtime_factory, product, discovered_by):
    device = SimpleNamespace(serial="SN1", product=product, canonical_id=f"{product}_SN1")
    known = (
        [SimpleNamespace(serial_number="SN1", product=product, name="Speaker")]
        if discovered_by == "settings"
        else []
    )
    env = runtime_factory(known=known, devices=[device])
    await env.owner.async_refresh_devices()
    assert set(env.owner.states) == {"SN1"}
    assert not env.owner.states["SN1"].enabled
    await env.owner.async_configure("SN1", True)
    assert env.entry.options["audio_output"] == {"SN1": True}
    assert not env.sources  # Enabling still probes silently on untested models.
    env.hold = True
    await env.owner.async_play("SN1", "https://example.test/music.mp3")
    assert env.owner.states["SN1"].state == "playing"
    assert env.sessions[-1].device is device
    await env.owner.async_stop("SN1")
    assert env.owner.states["SN1"].state == "idle"
    assert env.owner.states["SN1"].error is None
    assert all(session.closed.is_set() for session in env.sessions)
    assert env.sources[0].closed.is_set()


@pytest.mark.parametrize(
    "options", [{"audio_output": "invalid"}, {"audio_output": {"SN1": "true", "SN2": 1}}]
)
async def test_malformed_options_do_not_enable_or_start_audio(runtime_factory, options):
    env = runtime_factory(options=options)
    await env.owner.async_initialize()
    assert not env.owner.states["SN1"].enabled
    with pytest.raises(AudioError, match="audio_disabled"):
        await env.owner.async_play("SN1", "https://example.test/track")
    assert not env.sources and not env.sessions


async def test_filter_property_excludes_unselected_and_incomplete_devices(runtime_factory):
    known = [
        SimpleNamespace(serial_number=serial, product=product, name=None)
        for serial, product in [
            ("SN1", "sberboom-r2"),
            ("SN2", "sberboom-r2"),
            ("TV1", "sberbox"),
            ("", "sberboom-r2"),
        ]
    ]
    env = runtime_factory(known=known)
    env.coord.selected = {"SN1"}
    # A fresh manager observes the current property on first discovery.
    env.owner = SpeakerAudioManager(env.owner.hass, env.entry, env.coord)
    assert set(env.owner.states) == {"SN1"}
    assert env.owner.status("SN2") == {"devices": []}
    with pytest.raises(AudioError, match="audio_unavailable"):
        await env.owner.async_stop("SN2")
    await env.owner.async_close()


@pytest.mark.parametrize("product", ["sberboom-r2", "future-speaker"])
@pytest.mark.parametrize(
    "stage,code",
    [
        ("codec", "audio_codec_unavailable"),
        ("missing", "audio_unavailable"),
        ("backend", "audio_unavailable"),
        ("resolver", "audio_unavailable"),
        ("certificate", "audio_certificate_mismatch"),
    ],
)
async def test_enable_failure_is_safe_and_does_not_persist_opt_in(
    runtime_factory, stage, code, caplog, product
):

    device = SimpleNamespace(serial="SN1", product=product, canonical_id=f"{product}_SN1")
    env = runtime_factory(
        known=[SimpleNamespace(serial_number="SN1", product=product, name="Speaker")],
        devices=[device],
    )
    if stage == "codec":
        env.owner = SpeakerAudioManager(
            env.owner.hass, env.entry, env.coord, backend=env.backend, codec_probe=lambda: False
        )
    elif stage == "missing":
        env.backend.async_devices.return_value = []
    elif stage == "backend":
        env.backend.async_devices.side_effect = RuntimeError(SECRET)
    elif stage == "resolver":
        env.owner.resolver = AsyncMock(side_effect=OSError(SECRET))
    elif stage == "certificate":
        env.probe_error = CastCertificateError(SECRET)
    with pytest.raises(AudioError) as raised:
        await env.owner.async_configure("SN1", True)
    assert raised.value.code == code
    assert SECRET not in str(raised.value) + repr(env.owner.status()) + caplog.text
    assert not env.entry.options.get("audio_output")
    assert env.owner.states["SN1"].error == code
    assert not env.owner.states["SN1"].enabled
    assert not env.sources
    assert all(session.closed.is_set() for session in env.sessions)
    await env.owner.async_close()


async def test_backend_refresh_failure_preserves_gateway_and_hides_secret(runtime_factory, caplog):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.backend.async_devices.side_effect = RuntimeError(SECRET)
    await env.owner.async_refresh_devices()
    status = env.owner.status("SN1")["devices"][0]
    assert status["error"] == "audio_unavailable"
    assert not status["available"]
    assert SECRET not in repr(status) + caplog.text


async def test_ready_codec_probe_still_allows_stop_before_prepare(runtime_factory, monkeypatch):
    """A completed executor future need not yield back to the event loop."""
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    hass = env.owner.hass
    original = hass.async_add_executor_job

    def immediate_probe(target, *args):
        if target is env.owner._codec_probe:
            done = asyncio.get_running_loop().create_future()
            done.set_result(target(*args))
            return done
        return original(target, *args)

    monkeypatch.setattr(hass, "async_add_executor_job", immediate_probe)
    changes = []
    unsubscribe = env.owner.async_add_listener(
        lambda: changes.append(env.owner.states["SN1"].state)
    )
    try:
        task = asyncio.create_task(env.owner.async_play("SN1", "https://example.test/track"))
        await asyncio.sleep(0)
        await env.owner.async_stop("SN1")
        with pytest.raises(AudioError, match="audio_playback_failed"):
            await asyncio.wait_for(task, 1)
        assert changes[0] == "buffering"
        assert not env.sources
        assert env.owner.states["SN1"].state == "idle"
    finally:
        unsubscribe()


async def test_eof_finishes_idle_and_closes_session_source(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.frames = 51
    changes = []
    unsubscribe = env.owner.async_add_listener(
        lambda: changes.append(env.owner.states["SN1"].state)
    )
    await env.owner.async_play("SN1", "https://example.test/track")
    await asyncio.wait_for(env.sources[0].closed.wait(), 1)
    state = env.owner.states["SN1"]
    assert state.state == "idle" and state.available and state.error is None
    assert state.title == "Local track" and state.duration is None
    assert state.position == pytest.approx(1.02)
    assert state.position_updated_at is not None
    assert "buffering" in changes and "playing" in changes and changes[-1] == "idle"
    assert all(session.closed.is_set() and session.close_count == 1 for session in env.sessions)
    unsubscribe()
    count = len(changes)
    await env.owner.async_stop("SN1")
    assert len(changes) == count


@pytest.mark.parametrize("failure", ["empty", "first_frame", "after_start", "cleanup"])
async def test_failed_or_empty_playback_cleans_every_resource(runtime_factory, failure, caplog):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    if failure == "empty":
        env.frames = 0
    elif failure == "first_frame":
        env.playback_error = RuntimeError(SECRET)
    elif failure == "after_start":
        env.source_error = RuntimeError(SECRET)
    else:
        # Fail cleanup only after preparation has completed.
        original_factory = env.owner._codec_factory

        def factory(url):
            env.close_error = RuntimeError(SECRET)
            return original_factory(url)

        env.owner._codec_factory = factory
    if failure in {"empty", "first_frame"}:
        with pytest.raises(AudioError, match="audio_playback_failed"):
            await env.owner.async_play("SN1", "https://example.test/track")
    else:
        await env.owner.async_play("SN1", "https://example.test/track")
    await asyncio.wait_for(env.sources[0].closed.wait(), 1)
    assert all(session.closed.is_set() for session in env.sessions)
    state = env.owner.states["SN1"]
    assert state.state == "idle"
    if failure != "cleanup":
        assert state.error == "audio_playback_failed" and state.available
    assert SECRET not in repr(env.owner.status()) + caplog.text


async def test_options_disable_stops_active_stream_without_deleting_identity(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.hold = True
    await env.owner.async_play("SN1", "https://example.test/track")
    state = env.owner.states["SN1"]
    env.owner.hass.config_entries.async_update_entry(
        env.entry, options={"audio_output": {"SN1": False}}
    )
    await env.owner.async_apply_options()
    assert env.sources[0].closed.is_set() and all(
        session.closed.is_set() for session in env.sessions
    )
    assert env.owner.states["SN1"] is state
    assert not state.enabled and not state.available and state.state == "idle"
    await env.owner.async_close()
    with pytest.raises(AudioError, match="audio_unavailable"):
        await env.owner.async_play("SN1", "https://example.test/track")


async def test_close_cancels_pending_discovery_without_late_start(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def blocked_devices():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    env.backend.async_devices.side_effect = blocked_devices
    env.owner.async_handle_coordinator_update()
    env.owner.async_handle_coordinator_update()
    await entered.wait()
    await asyncio.wait_for(env.owner.async_close(), 1)
    assert cancelled.is_set()
    assert env.backend.async_devices.await_count == 1
    assert not env.sources and not env.sessions


@pytest.mark.parametrize("when", ["before_prepare", "resolver", "probe"])
async def test_stop_during_startup_cannot_leave_late_start_or_hanging_caller(runtime_factory, when):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    entered = asyncio.Event()

    async def blocked(*args):
        entered.set()
        await asyncio.Event().wait()

    if when == "resolver":
        env.owner.resolver = blocked
    elif when == "probe":
        original_factory = env.owner._session_factory

        def session_factory(*args):
            session = original_factory(*args)
            session.async_probe = blocked
            return session

        env.owner._session_factory = session_factory
    task = asyncio.create_task(env.owner.async_play("SN1", "https://example.test/track"))
    if when == "before_prepare":
        await asyncio.sleep(0)
    else:
        await entered.wait()
    async with asyncio.timeout(1):
        await env.owner.async_stop("SN1")
    with pytest.raises(AudioError, match="audio_playback_failed"):
        await asyncio.wait_for(task, 0.25)
    assert not env.sources
    assert all(session.closed.is_set() for session in env.sessions)
    assert env.owner.states["SN1"].state == "idle"


@pytest.mark.parametrize(
    "info,code",
    [
        (None, "audio_unavailable"),
        ("identity", "audio_certificate_mismatch"),
        ("port", "audio_unavailable"),
        ("ipv6", "audio_unavailable"),
        ("valid", None),
    ],
)
async def test_discovery_requires_exact_identity_port_and_ipv4(hass, monkeypatch, info, code):
    from custom_components.sberhome.audio.manager import async_resolve_speaker

    device = SimpleNamespace(serial="SN1", product="sberboom-r2", canonical_id="sberboom-r2_SN1")
    record = (
        None
        if info is None
        else SimpleNamespace(
            properties={b"id": b"wrong" if info == "identity" else b"SN1", b"type": b"sberboom-r2"},
            port=1234 if info == "port" else 20000,
            parsed_scoped_addresses=lambda: (
                ["fe80::1%eth0"] if info == "ipv6" else ["fe80::1%eth0", "192.0.2.7"]
            ),
        )
    )
    zeroconf = SimpleNamespace(async_get_service_info=AsyncMock(return_value=record))
    monkeypatch.setattr(
        "homeassistant.components.zeroconf.async_get_async_instance",
        AsyncMock(return_value=zeroconf),
    )
    if code:
        with pytest.raises(AudioError, match=code):
            await async_resolve_speaker(hass, device)
    else:
        assert await async_resolve_speaker(hass, device) == "192.0.2.7"
    assert zeroconf.async_get_service_info.await_args.args[:2] == (
        "_staros._tcp.local.",
        "sberboom-r2_SN1._staros._tcp.local.",
    )


async def test_close_while_enabling_cannot_commit_late_opt_in(runtime_factory):
    env = runtime_factory()
    entered, release = asyncio.Event(), asyncio.Event()
    original_factory = env.owner._session_factory

    def session_factory(*args):
        session = original_factory(*args)

        async def probe():
            entered.set()
            await release.wait()

        session.async_probe = probe
        return session

    env.owner._session_factory = session_factory
    enabling = asyncio.create_task(env.owner.async_configure("SN1", True))
    await entered.wait()
    closing = asyncio.create_task(env.owner.async_close())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(closing, 1)
    with pytest.raises(AudioError, match="audio_unavailable"):
        await enabling
    assert not env.entry.options.get("audio_output")
    assert not env.owner.states["SN1"].enabled
    assert all(session.closed.is_set() for session in env.sessions)


async def test_play_waiting_for_config_lock_cannot_spawn_after_close(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    entered, release = asyncio.Event(), asyncio.Event()
    original_factory = env.owner._session_factory

    def session_factory(*args):
        session = original_factory(*args)

        async def probe():
            entered.set()
            await release.wait()

        session.async_probe = probe
        return session

    env.owner._session_factory = session_factory
    enabling = asyncio.create_task(env.owner.async_configure("SN1", True))
    await entered.wait()
    playing = asyncio.create_task(env.owner.async_play("SN1", "https://example.test/track"))
    await asyncio.sleep(0)
    closing = asyncio.create_task(env.owner.async_close())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(closing, 1)
    results = await asyncio.wait_for(asyncio.gather(enabling, playing, return_exceptions=True), 1)
    assert all(
        isinstance(result, AudioError) and result.code == "audio_unavailable" for result in results
    )
    assert not env.sources
    assert env.owner.states["SN1"].state == "idle"


@pytest.mark.parametrize(
    ("error_type", "code"),
    [
        (CastAuthError, "audio_auth_required"),
        (CastCertificateError, "audio_certificate_mismatch"),
    ],
)
async def test_speech_invalidates_failed_client_credentials(
    runtime_factory, caplog, error_type, code
):
    env = runtime_factory()
    env.backend.async_devices.side_effect = error_type(SECRET)
    env.backend.invalidate = Mock()

    with pytest.raises(AudioError) as raised:
        await env.owner.async_speak("SN1", "Hello")

    assert raised.value.code == code
    env.backend.invalidate.assert_called_once_with()
    assert not env.sessions
    assert SECRET not in str(raised.value) + repr(env.owner.status()) + caplog.text


async def test_invalid_speech_is_rejected_before_device_lookup(runtime_factory):
    env = runtime_factory()
    with pytest.raises(AudioError, match="speech_invalid_message"):
        await env.owner.async_speak("SN1", "")
    env.backend.async_devices.assert_not_awaited()


async def test_voice_validation_translates_client_auth_error(runtime_factory, caplog):
    env = runtime_factory()
    env.backend.async_devices.side_effect = CastAuthError(SECRET)
    with pytest.raises(AudioError, match="audio_auth_required") as raised:
        await env.owner.async_validate_voice_targets(["SN1"])
    assert not env.sessions
    assert SECRET not in str(raised.value) + caplog.text


async def test_backend_auth_failure_has_auth_required_code(runtime_factory, caplog):

    env = runtime_factory()
    env.backend.async_devices.side_effect = CastAuthError(SECRET)
    with pytest.raises(AudioError) as raised:
        await env.owner.async_configure("SN1", True)
    assert raised.value.code == "audio_auth_required"
    assert SECRET not in str(raised.value) + repr(env.owner.status()) + caplog.text


async def test_certificate_mismatch_refreshes_trusted_backend_on_next_attempt(runtime_factory):

    env = runtime_factory()
    generation = 0

    def invalidate():
        nonlocal generation
        generation += 1

    def trusted_devices():
        return [
            SimpleNamespace(
                serial="SN1",
                product="sberboom-r2",
                canonical_id="sberboom-r2_SN1",
                certificate=b"fresh-backend-cert" if generation else b"stale-backend-cert",
            )
        ]

    env.backend.invalidate = invalidate
    env.backend.async_devices.side_effect = trusted_devices
    original_factory = env.owner._session_factory

    def session_factory(*args):
        session = original_factory(*args)

        async def probe():
            if session.device.certificate != b"fresh-backend-cert":
                raise CastCertificateError(SECRET)

        session.async_probe = probe
        return session

    env.owner._session_factory = session_factory
    with pytest.raises(AudioError, match="audio_certificate_mismatch"):
        await env.owner.async_configure("SN1", True)
    await env.owner.async_configure("SN1", True)
    assert env.owner.states["SN1"].available
    assert env.sessions[-1].device.certificate == b"fresh-backend-cert"
    assert all(session.closed.is_set() for session in env.sessions)


async def test_saved_enabled_unavailable_peer_keeps_option_and_safe_error(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.owner.resolver = AsyncMock(side_effect=OSError(SECRET))
    await env.owner.async_initialize()
    state = env.owner.states["SN1"]
    assert state.enabled and not state.available and state.error == "audio_unavailable"
    assert env.entry.options["audio_output"]["SN1"] is True
    assert not env.sources


async def test_default_session_factory_probes_and_closes_without_starting_udp(
    runtime_factory, monkeypatch
):
    from salute_client.cast import SberCastSession

    env = runtime_factory()
    websocket = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(SberCastSession, "_connect", AsyncMock(return_value=websocket))
    env.owner._session_factory = None
    await env.owner.async_configure("SN1", True)
    await env.owner.async_configure("SN1", True)
    assert env.owner.states["SN1"].available and not env.sources
    assert websocket.close.await_count == 2
    await env.owner.async_close()
    await env.owner.async_close()


async def test_default_codec_and_probe_stream_mock_http_without_spooling(runtime_factory):
    import io
    import wave

    import httpx

    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\x00\x00" * 640)
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.owner._codec_factory = None
    env.owner._codec_probe = None
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=output.getvalue()))
    ) as client:
        env.owner.http = client
        await env.owner.async_play("SN1", "https://example.test/actual-wav")
        await env.owner.hass.async_block_till_done(wait_background_tasks=True)
        assert not client.is_closed
    state = env.owner.states["SN1"]
    # Non-seekable HTTP audio may legitimately lack duration metadata.
    assert state.duration is None or state.duration == pytest.approx(0.04)
    assert state.state == "idle" and state.available
    assert env.sessions[-1].closed.is_set()


async def test_builtin_test_uses_codec_tone_and_cleans_session(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    await env.owner.async_test("SN1")
    await env.owner.hass.async_block_till_done(wait_background_tasks=True)
    state = env.owner.states["SN1"]
    assert state.state == "idle" and state.duration == pytest.approx(0.3)
    assert not env.sources
    assert env.sessions[-1].closed.is_set()


async def test_startup_deadline_stops_pending_preparation(runtime_factory, monkeypatch):
    env = runtime_factory(options={"audio_output": {"SN1": True}})

    async def blocked_resolver(device):
        await asyncio.Event().wait()

    env.owner.resolver = blocked_resolver
    real_wait_for = asyncio.wait_for

    async def shorter_startup_deadline(awaitable, timeout):
        return await real_wait_for(awaitable, timeout=0.01 if timeout == 30 else timeout)

    monkeypatch.setattr(
        "custom_components.sberhome.audio.manager.asyncio.wait_for", shorter_startup_deadline
    )
    with pytest.raises(AudioError, match="audio_playback_failed"):
        await env.owner.async_play("SN1", "https://example.test/track")
    assert env.owner.states["SN1"].state == "idle" and not env.sources


async def test_malformed_url_does_not_replace_playing_source(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.hold = True
    await env.owner.async_play("SN1", "https://example.test/track")
    with pytest.raises(AudioError, match="audio_invalid_source"):
        await env.owner.async_play("SN1", "https://[broken-host")
    assert not env.sources[0].closed.is_set()


async def test_deselect_then_disable_options_still_stops_owned_transmission(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.hold = True
    await env.owner.async_play("SN1", "https://example.test/track")
    env.coord.selected = set()
    env.owner.hass.config_entries.async_update_entry(
        env.entry, options={"audio_output": {"SN1": False}}
    )
    await env.owner.async_apply_options()
    assert env.sources[0].closed.is_set()
    assert env.sessions[-1].closed.is_set()
    assert not env.owner.states["SN1"].available


async def test_cancelling_caller_during_prepare_cancels_owned_transmission(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def blocked_resolver(device):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    env.owner.resolver = blocked_resolver
    playing = asyncio.create_task(env.owner.async_play("SN1", "https://example.test/track"))
    await entered.wait()
    playing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await playing
    await asyncio.wait_for(cancelled.wait(), 0.1)
    assert env.owner.states["SN1"].state == "idle"
    assert not env.sources


async def test_stop_cancels_pending_source_resolution(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    resolving = asyncio.Event()
    cancelled = asyncio.Event()

    async def resolve():
        resolving.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    task = asyncio.create_task(
        env.owner.async_play("SN1", "media-source://tts/test", resolve=resolve)
    )
    await asyncio.wait_for(resolving.wait(), 1)
    await env.owner.async_stop("SN1")
    await asyncio.gather(task, return_exceptions=True)
    assert cancelled.is_set()
    assert not env.sessions and not env.sources
    assert "SN1" not in env.owner._tasks


async def test_discovery_cannot_reenable_disabled_player(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    entered, release = asyncio.Event(), asyncio.Event()

    async def resolve(_device):
        entered.set()
        await release.wait()
        return "192.0.2.7"

    env.owner.resolver = resolve
    checking = asyncio.create_task(env.owner.async_initialize())
    await entered.wait()
    await env.owner.async_configure("SN1", False)
    release.set()
    await checking
    assert not env.owner.states["SN1"].enabled
    assert not env.owner.states["SN1"].available


async def test_source_failure_allows_next_playback(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.source_error = RuntimeError("decode failed")
    await env.owner.async_play("SN1", "https://example.test/invalid")
    await env.owner.hass.async_block_till_done(wait_background_tasks=True)
    assert "SN1" not in env.owner._tasks
    assert env.owner.states["SN1"].available
    env.source_error = None
    await env.owner.async_play("SN1", "https://example.test/valid")
    await env.owner.hass.async_block_till_done(wait_background_tasks=True)
    assert env.owner.states["SN1"].error is None


async def test_transport_warning_exposes_only_safe_failure_metadata(runtime_factory, caplog):
    from salute_client.cast.session import CastTransportError

    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.playback_error = CastTransportError.from_error(ConnectionRefusedError(111, SECRET))
    with pytest.raises(AudioError, match="audio_playback_failed"):
        await env.owner.async_play("SN1", "https://example.test/track")
    assert "kind=ConnectionRefusedError" in caplog.text and "errno=111" in caplog.text
    assert SECRET not in caplog.text


async def test_failed_track_diagnostic_survives_silent_connectivity_check(runtime_factory, caplog):
    from salute_client.cast import CastProtocolError

    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.playback_error = CastProtocolError(SECRET)
    with pytest.raises(AudioError, match="audio_playback_failed"):
        await env.owner.async_play("SN1", "https://example.test/track")
    await env.owner.hass.async_block_till_done(wait_background_tasks=True)
    await env.owner.async_initialize()
    assert env.owner.states["SN1"].available
    assert env.owner.states["SN1"].error == "audio_playback_failed"
    assert "kind=protocol_error" in caplog.text and SECRET not in caplog.text
    env.playback_error = None
    await env.owner.async_play("SN1", "https://example.test/valid")
    assert env.owner.states["SN1"].error is None


async def test_clock_warning_keeps_relative_failure_evidence_without_message(
    runtime_factory, caplog
):
    from salute_client.cast.errors import CastClockError

    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.playback_error = CastClockError(
        SECRET,
        diagnostic_code="clock_stale",
        age_us=10_000_000,
        sample_count=3,
        intersection_width_us=-42,
        sequence=0,
    )
    with pytest.raises(AudioError, match="audio_playback_failed"):
        await env.owner.async_play("SN1", "https://example.test/track")
    assert "kind=clock_stale" in caplog.text and "clock_age_us=10000000" in caplog.text
    assert "clock_samples=3" in caplog.text and "clock_width_us=-42" in caplog.text
    assert "clock_seq=0" in caplog.text and SECRET not in caplog.text
