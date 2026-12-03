"""Native speech sends text, never an audio stream or an unchecked token."""

import asyncio

import pytest

from custom_components.sberhome.aiosber.sbercast import wire
from custom_components.sberhome.aiosber.sbercast.errors import (
    CastCertificateError,
    CastProtocolError,
)

from .test_backend import certificate
from .test_session import Harness


async def test_speech_uses_native_field158_and_unicode_without_clock_or_udp():
    h = Harness()
    await h.session.async_speak("Привет, мир 🌍")
    assert len(h.ws.sent) == 1
    env = wire.fields(h.ws.sent[0])
    assert env[1] == 3 and env[6] == 0 and env[10] == 1
    command = wire.fields(wire.fields(env[8])[1])
    assert set(command) == {158}
    assert wire.fields(command[158]) == {1: b"", 2: "Привет, мир 🌍".encode()}
    assert not h.udp_opens and not h.clock.leases
    assert h.ws.closed


@pytest.mark.parametrize("message", ["", " \n", None, "x" * 1001])
async def test_invalid_speech_is_rejected_before_connection(message):
    h = Harness()
    with pytest.raises(CastProtocolError, match="message"):
        await h.session.async_speak(message)
    assert not h.opens and not h.ws.sent


async def test_speech_certificate_mismatch_sends_no_token():
    h = Harness()
    import ssl

    h.ws.peer_certificate = ssl.PEM_cert_to_DER_cert(certificate())
    with pytest.raises(CastCertificateError):
        await h.session.async_speak("hello")
    assert not h.ws.sent and h.ws.closed


async def test_speech_rejection_is_not_retried_and_closes_connection():
    h = Harness()
    h.ws.reject = True
    with pytest.raises(CastProtocolError) as raised:
        await h.session.async_speak("hello")
    assert raised.value.diagnostic_code == "ack_rejected"
    assert len(h.ws.sent) == 1 and h.ws.closed


async def test_speech_timeout_is_not_retried_and_closes_connection(monkeypatch):
    from custom_components.sberhome.aiosber.sbercast import session

    h = Harness()
    h.ws.no_ack = True
    monkeypatch.setattr(session, "COMMAND_TIMEOUT", 0.01)
    with pytest.raises(CastProtocolError) as raised:
        await h.session.async_speak("hello")
    assert raised.value.diagnostic_code == "ack_timeout"
    assert len(h.ws.sent) == 1 and h.ws.closed


async def test_close_cancels_waiting_speech_without_audio_stop_command():
    h = Harness()
    h.ws.no_ack = True
    task = asyncio.create_task(h.session.async_speak("hello"))
    while not h.ws.sent:
        await asyncio.sleep(0)
    await h.session.async_close()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.ws.closed and len(h.ws.sent) == 1
