"""Media URL signatures reach the transport without reaching HTTPX log output."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

from .test_stream import ChunkedResponse, wav_bytes

MARKER = "FAKE_OFFLINE_MARKER"
SIGNED_URL = f"https://media.invalid/demo?authSig={MARKER}"


@pytest.mark.parametrize("result", ["audio", "status_error", "decode_error"])
async def test_httpx_info_never_logs_signed_media_url(caplog, result):
    caplog.set_level(logging.INFO, logger="httpx")
    seen = []

    def handler(request):
        seen.append((request.url.raw_path, repr(request.url)))
        return httpx.Response(
            403 if result == "status_error" else 200,
            content=wav_bytes() if result == "audio" else b"not audio",
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        AudioStream(SIGNED_URL, http=client) as stream,
    ):
        if result == "audio":
            assert [packet async for packet in stream]
        else:
            with pytest.raises(AudioSourceError) as raised:
                await anext(stream)
            assert MARKER not in str(raised.value)
    assert seen[0][0] == f"/demo?authSig={MARKER}".encode()
    assert MARKER not in seen[0][1]
    records = [record for record in caplog.records if record.name == "httpx"]
    assert records and any("HTTP Request:" in record.getMessage() for record in records)
    assert MARKER not in caplog.text


@pytest.mark.parametrize(
    "location,expected",
    [
        ("?authSig=REDIRECT_MARKER", b"/private/demo?authSig=REDIRECT_MARKER"),
        ("/other?authSig=REDIRECT_MARKER", b"/other?authSig=REDIRECT_MARKER"),
        (
            "https://media.invalid/private/next?authSig=REDIRECT_MARKER",
            b"/private/next?authSig=REDIRECT_MARKER",
        ),
    ],
)
async def test_redirect_url_transformations_preserve_signed_wire_and_cookies(
    caplog, location, expected
):
    caplog.set_level(logging.INFO, logger="httpx")
    seen, responses, response_urls = [], [], []

    def handler(request):
        seen.append(request)
        response = (
            httpx.Response(
                302,
                headers={
                    "Location": location,
                    "Set-Cookie": "session=COOKIE_MARKER; Path=/private/",
                },
            )
            if len(seen) == 1
            else httpx.Response(200, content=wav_bytes())
        )
        responses.append(response)
        return response

    async def record_response(response):
        response_urls.append(response.url)

    async with httpx.AsyncClient(
        base_url="https://base.invalid/unused/",
        transport=httpx.MockTransport(handler),
        event_hooks={"response": [record_response]},
    ) as client:
        async with AudioStream(
            f"https://media.invalid/private/demo?authSig={MARKER}", http=client
        ) as stream:
            assert [packet async for packet in stream]
        assert client.base_url == httpx.URL("https://base.invalid/unused/")
        assert all(response.is_closed for response in responses)
    assert seen[0].url.raw_path == f"/private/demo?authSig={MARKER}".encode()
    assert seen[1].url.raw_path == expected
    assert responses[0].next_request.url.raw_path == expected
    assert "REDIRECT_MARKER" not in str(responses[0].next_request.url)
    assert ("session=COOKIE_MARKER" in seen[1].headers.get("cookie", "")) == expected.startswith(
        b"/private/"
    )
    assert all(
        MARKER not in str(url) + repr(url) and "REDIRECT_MARKER" not in str(url) + repr(url)
        for url in response_urls
    )
    assert MARKER not in caplog.text and "REDIRECT_MARKER" not in caplog.text


async def test_cross_origin_redirect_never_reapplies_client_auth(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    seen = []

    def handler(request):
        seen.append(request)
        return (
            httpx.Response(
                302, headers={"Location": "https://other.invalid/demo?authSig=REDIRECT_MARKER"}
            )
            if len(seen) == 1
            else httpx.Response(200, content=wav_bytes())
        )

    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(handler), auth=("account", "password")
        ) as client,
        AudioStream(SIGNED_URL, http=client) as stream,
    ):
        assert [packet async for packet in stream]
    assert seen[0].headers["authorization"].startswith("Basic ")
    assert "authorization" not in seen[1].headers
    assert MARKER not in caplog.text and "REDIRECT_MARKER" not in caplog.text


async def test_concurrent_unrelated_client_requests_keep_normal_logging(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    logger = logging.getLogger("httpx")
    original_filters, original_level = list(logger.filters), logger.level
    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        if request.url.host == "media.invalid":
            entered.set()
            await release.wait()
        return httpx.Response(200, content=wav_bytes())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        stream = AudioStream(SIGNED_URL, http=client)
        pending = asyncio.create_task(anext(stream))
        try:
            await entered.wait()
            await client.get("https://normal.invalid/demo?visible=ORDINARY_MARKER")
            release.set()
            assert len(await pending) == 160
        finally:
            await stream.async_aclose()
        assert not client.is_closed
    assert MARKER not in caplog.text and "ORDINARY_MARKER" in caplog.text
    assert logger.filters == original_filters and logger.level == original_level


async def test_redirect_limit_and_response_closure_are_preserved(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    bodies = []

    def handler(request):
        body = ChunkedResponse(b"redirect")
        bodies.append(body)
        return httpx.Response(302, headers={"Location": SIGNED_URL}, stream=body)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler), max_redirects=1) as client,
        AudioStream(SIGNED_URL, http=client) as stream,
    ):
        with pytest.raises(AudioSourceError):
            await anext(stream)
    assert len(bodies) == 2 and all(body.closed.is_set() for body in bodies)
    assert MARKER not in caplog.text


async def test_private_url_keeps_value_semantics_and_transformations(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(200, content=wav_bytes())

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        AudioStream(SIGNED_URL, http=client) as stream,
    ):
        assert [packet async for packet in stream]
    private = seen[0]
    original = httpx.URL(SIGNED_URL)
    assert private == original and original == private
    assert private != httpx.URL("https://media.invalid/demo?authSig=OTHER_SIGNATURE")
    assert {private: "same value"}[original] == "same value"
    assert private != object()
    rewritten = private.copy_with(path="/other")
    assert rewritten.raw_path == f"/other?authSig={MARKER}".encode()
    merged = private.copy_add_param("extra", "EXTRA_SECRET")
    assert merged.query == f"authSig={MARKER}&extra=EXTRA_SECRET".encode()
    joined = private.join("#FRAGMENT_SECRET")
    assert joined.raw_path == original.raw_path and joined.fragment == "FRAGMENT_SECRET"
    userinfo = private.copy_with(username="USERNAME_SECRET", password="PASSWORD_SECRET")
    assert userinfo.username == "USERNAME_SECRET" and userinfo.password == "PASSWORD_SECRET"
    for url in (private, rewritten, merged, joined, userinfo):
        logger = logging.getLogger("httpx")
        logger.info("URL display %s %r", url, url)
    for secret in (MARKER, "EXTRA_SECRET", "FRAGMENT_SECRET", "USERNAME_SECRET", "PASSWORD_SECRET"):
        assert secret not in caplog.text
