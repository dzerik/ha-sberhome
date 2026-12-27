"""Границы доступа к изображениям из описаний устройств SberHome."""

from __future__ import annotations

import ssl
from unittest.mock import MagicMock, patch

import pytest

from custom_components.sberhome.runtime.api import async_init_ssl

from ..fake_cloud import device


@pytest.mark.parametrize(
    ("path", "status", "media", "size", "error"),
    [
        ("/images/1.png", 200, "image/png", 3, None),
        ("https://img.iot.sberdevices.ru/2", 200, "image/webp", 3, None),
        ("//other.invalid/img", 200, "image/png", 3, "not_found"),
        ("https://img.iot.sberdevices.ru@other.invalid", 200, "image/png", 3, "not_found"),
        ("http://img.iot.sberdevices.ru/img", 200, "image/png", 3, "not_found"),
        ("http://[", 200, "image/png", 3, "not_found"),
        ("", 200, "image/png", 3, "not_found"),
        ("/img", 302, "image/png", 3, "image_unavailable"),
        ("/img", 200, "text/html", 3, "image_unavailable"),
        ("/img", 200, "image/png", 2097153, "image_unavailable"),
    ],
)
async def test_device_image(
    hass, panel, setup_sberhome, fake_cloud, path, status, media, size, error
):
    fake_cloud.devices = [device("lamp", images={"photo": path})]
    await setup_sberhome(options={"enabled_device_ids": []})

    async def stream(chunk_size):
        for offset in range(0, size, chunk_size):
            yield b"x" * min(chunk_size, size - offset)

    session = MagicMock()
    session.get.return_value.__aenter__.return_value = MagicMock(
        status=status, content_type=media, content=MagicMock(iter_chunked=stream)
    )
    with patch(
        "custom_components.sberhome.websocket_api.images.async_get_clientsession",
        return_value=session,
    ):
        result = await panel("device_image", device_id="lamp", field="photo")

    if error is None:
        assert result["result"] == {"type": media, "data": "eHh4"}
    else:
        assert result["error"]["code"] == error
    if error == "not_found":
        session.get.assert_not_called()
    else:
        assert str(session.get.call_args.args[0]).startswith("https://img.iot.sberdevices.ru/")
        assert session.get.call_args.kwargs["allow_redirects"] is False
        # The image CDN uses the same CA chain as the Sber cloud API.
        context = session.get.call_args.kwargs["ssl"]
        assert context is await async_init_ssl(hass)
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
