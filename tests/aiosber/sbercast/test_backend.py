"""Backend bearer ownership, identity validation and instance JWT cache."""

import asyncio
import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from custom_components.sberhome.aiosber.sbercast import CastDevice, SberCastBackend
from custom_components.sberhome.aiosber.sbercast.errors import CastAuthError
from custom_components.sberhome.aiosber.transport import HttpTransport

SOURCE = "sberhome-audio_12345678-1234-1234-1234-123456789012"


def certificate():
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test speaker")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def token(exp=2000):
    claims = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=")
    return "e30." + claims.decode() + ".test"


def payload(cert, exp=2000):
    return {
        "deviceList": [
            {
                "deviceId": "serial",
                "product": "sberboom-r2",
                "certificate": cert,
                "sberCastInfo": {"token": token(exp)},
            }
        ]
    }


class Bearer:
    async def access_token(self):
        return "own-sberid"

    async def force_refresh(self):
        return "own-sberid"


async def test_backend_identity_bearer_cache_expiry_and_invalidation():
    cert = certificate()
    hits = []
    now = [1000]

    def reply(request):
        hits.append(request)
        assert request.headers["Authorization"] == "Bearer own-sberid"
        assert "X-AUTH-jwt" not in request.headers
        assert request.url.path == "/device_list"
        assert request.url.params["device_id"] == SOURCE
        return httpx.Response(200, json=payload(cert, now[0] + 30))

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        transport = HttpTransport(
            http,
            Bearer(),
            base_url="https://backend.test",
            auth_header_name="Authorization",
            auth_header_prefix="Bearer ",
        )
        backend = SberCastBackend(transport, SOURCE, time=lambda: now[0])
        first = await backend.async_devices()
        assert first[0].serial == "serial"
        assert first[0].canonical_id == "sberboom-r2_serial"
        assert first[0].product == "sberboom-r2"
        assert len(first[0].fingerprint) == 64
        assert first[0].token not in repr(first[0])
        assert cert not in repr(first[0])
        first.clear()
        assert len(await backend.async_devices()) == 1
        assert len(hits) == 1
        now[0] += 30
        await backend.async_devices()
        assert len(hits) == 2
        backend.invalidate()
        await backend.async_devices()
        assert len(hits) == 3


async def test_refresh_is_singleflight_and_cancelled_waiter_does_not_cancel_owner():
    entered, finish = asyncio.Event(), asyncio.Event()
    hits = []
    cert = certificate()

    async def reply(request):
        hits.append(request)
        entered.set()
        await finish.wait()
        return httpx.Response(200, json=payload(cert))

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE, time=lambda: 1000)
        first = asyncio.create_task(backend.async_devices())
        await entered.wait()
        second = asyncio.create_task(backend.async_devices())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        finish.set()
        assert len(await second) == 1
        assert len(hits) == 1


@pytest.mark.parametrize(
    "bad", [None, "broken", "e30.e30.sig", token(True), token(1000), token(float("nan"))]
)
async def test_invalid_or_expired_token_is_rejected_without_leaking_it(bad):
    cert = certificate()
    data = payload(cert)
    data["deviceList"][0]["sberCastInfo"]["token"] = bad
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req, data=data: httpx.Response(200, json=data))
    ) as http:
        backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE, time=lambda: 1000)
        with pytest.raises(CastAuthError) as error:
            await backend.async_devices()
        assert str(bad) not in str(error.value)


@pytest.mark.parametrize(
    "data",
    [
        None,
        {},
        {"deviceList": "bad"},
        {"deviceList": [None]},
        {"deviceList": [{"deviceId": "serial"}]},
    ],
)
async def test_malformed_backend_is_safe(data):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req, data=data: httpx.Response(200, json=data))
    ) as http:
        backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE, time=lambda: 1000)
        with pytest.raises(CastAuthError):
            await backend.async_devices()


def test_invalid_certificate_and_source_identity():
    with pytest.raises(CastAuthError):
        _ = CastDevice("serial", "sberboom-r2", "sberboom-r2_serial", token(), "bad").fingerprint
    with pytest.raises(ValueError):
        SberCastBackend(None, "sberboom-r2_spoof")


async def test_empty_list_and_prefixed_canonical_serial_are_normalized():
    cert = certificate()
    for data, expected in (
        ({"deviceList": []}, []),
        (
            {
                "deviceList": [
                    {"deviceId": "", "product": "sberboom-r2"},
                    {"deviceId": "sberboom-r2_", "product": "sberboom-r2"},
                    {**payload(cert)["deviceList"][0], "deviceId": "sberboom-r2_serial"},
                ]
            },
            ["serial"],
        ),
    ):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req, data=data: httpx.Response(200, json=data))
        ) as http:
            backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE, time=lambda: 1000)
            assert [device.serial for device in await backend.async_devices()] == expected


async def test_backend_deadline_covers_stalled_authority_before_any_http():
    from custom_components.sberhome.aiosber.exceptions import NetworkError

    cancelled = asyncio.Event()
    hits = []

    class StalledBearer(Bearer):
        async def access_token(self):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: hits.append(req))
    ) as http:
        backend = SberCastBackend(HttpTransport(http, StalledBearer()), SOURCE, timeout=0.01)
        with pytest.raises(NetworkError, match="timed out"):
            await backend.async_devices()
        assert cancelled.is_set()
        assert hits == []
        await backend.async_close()


async def test_backend_deadline_bounds_http_and_is_retryable():
    from custom_components.sberhome.aiosber.exceptions import NetworkError

    hits = []
    finished = []

    async def reply(request):
        hits.append(request)
        if len(hits) == 1:
            try:
                await asyncio.Event().wait()
            finally:
                finished.append(True)
        return httpx.Response(200, json={"deviceList": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE, timeout=0.01)
        with pytest.raises(NetworkError, match="timed out"):
            await backend.async_devices()
        assert finished == [True]
        assert await backend.async_devices() == []
        assert hits[0].extensions["timeout"] == {
            "connect": 0.01,
            "read": 0.01,
            "write": 0.01,
            "pool": 0.01,
        }
        await backend.async_close()


async def test_close_cancels_and_joins_current_and_superseded_fetch():
    entered = [asyncio.Event(), asyncio.Event()]
    exited = []
    hits = []

    async def reply(request):
        index = len(hits)
        hits.append(request)
        entered[index].set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            exited.append(index)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE)
        first = asyncio.create_task(backend.async_devices())
        await entered[0].wait()
        backend.invalidate()
        second = asyncio.create_task(backend.async_devices())
        await entered[1].wait()
        await asyncio.gather(backend.async_close(), backend.async_close())
        assert sorted(exited) == [0, 1]
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert all(isinstance(result, asyncio.CancelledError) for result in results)
        with pytest.raises(RuntimeError, match="closed"):
            await backend.async_devices()
        assert len(hits) == 2


async def test_cancelled_close_waiter_does_not_cancel_resource_shutdown():
    entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    exited = []

    async def reply(request):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release.wait()
            exited.append(True)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE)
        fetch = asyncio.create_task(backend.async_devices())
        await entered.wait()
        closing = asyncio.create_task(backend.async_close())
        await cleaning.wait()
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        release.set()
        await backend.async_close()
        assert exited == [True]
        with pytest.raises(asyncio.CancelledError):
            await fetch


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
def test_backend_requires_finite_positive_deadline(timeout):
    with pytest.raises(ValueError):
        SberCastBackend(None, SOURCE, timeout=timeout)


async def test_backend_deadline_covers_stalled_authority_refresh_after_401():
    from custom_components.sberhome.aiosber.exceptions import NetworkError

    cancelled = asyncio.Event()
    hits = []

    class StalledRefresh(Bearer):
        async def force_refresh(self, *args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    def reply(request):
        hits.append(request)
        return httpx.Response(401, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        backend = SberCastBackend(HttpTransport(http, StalledRefresh()), SOURCE, timeout=0.01)
        with pytest.raises(NetworkError, match="timed out"):
            await backend.async_devices()
        assert cancelled.is_set()
        assert len(hits) == 1
        await backend.async_close()


async def test_superseded_completion_cannot_replace_newer_cached_credentials():
    first_entered, release_first = asyncio.Event(), asyncio.Event()
    cert = certificate()
    hits = []

    async def reply(request):
        index = len(hits)
        hits.append(request)
        if index == 0:
            first_entered.set()
            await release_first.wait()
        data = payload(cert)
        data["deviceList"][0]["deviceId"] = "older" if index == 0 else "newer"
        return httpx.Response(200, json=data)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        backend = SberCastBackend(HttpTransport(http, Bearer()), SOURCE, time=lambda: 1000)
        first = asyncio.create_task(backend.async_devices())
        await first_entered.wait()
        backend.invalidate()
        assert (await backend.async_devices())[0].serial == "newer"
        release_first.set()
        assert (await first)[0].serial == "older"
        assert (await backend.async_devices())[0].serial == "newer"
        await backend.async_close()
