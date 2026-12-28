"""Интеграция может разделять пул HA между клиентами разных аккаунтов."""

import asyncio

import httpx
import pytest
from salute_client.home import SberClient
from salute_client.home.transport import SslContextProvider


async def test_cancelled_context_leaves_borrowed_pool_usable():
    async with httpx.AsyncClient() as http:
        client = await SberClient.from_companion_token("example", http=http)
        with pytest.raises(asyncio.CancelledError):
            async with client:
                raise asyncio.CancelledError
        assert not http.is_closed
        with pytest.raises(RuntimeError, match="closed"):
            await client.devices.list()


async def test_reject_ambiguous_tls_configuration():
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="ssl_provider"):
            await SberClient.from_companion_token(
                "example", http=http, ssl_provider=SslContextProvider()
            )
        assert not http.is_closed


async def test_two_accounts_share_http_without_sharing_tokens():
    requests = []

    def tree(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.path, request.headers["X-AUTH-jwt"]))
        return httpx.Response(
            200, json={"result": {"devices": [{"id": "bedroom", "name": "Light"}]}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(tree)) as http:
        first = await SberClient.from_companion_token(
            "first", http=http, base_url="https://gateway.invalid"
        )
        async with first:
            assert [device.id for device in await first.devices.list()] == ["bedroom"]
        await first.aclose()
        assert not http.is_closed
        async with await SberClient.from_companion_token(
            "second", http=http, base_url="https://gateway.invalid"
        ) as second:
            await second.devices.list()
        assert not http.is_closed

    assert requests == [("/device_groups/tree", "first"), ("/device_groups/tree", "second")]
    assert http.is_closed
