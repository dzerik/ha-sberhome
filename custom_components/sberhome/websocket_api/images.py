"""Изображения устройства для HA только из списка, полученного от Сбера."""

from __future__ import annotations

import base64
from typing import Any

import voluptuous as vol
from aiohttp import ClientError, ClientTimeout
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from yarl import URL

from ..runtime.api import async_init_ssl
from ._common import get_coordinator

_CDN = URL("https://img.iot.sberdevices.ru")
"""Публичный сервер изображений Сбера."""

_MAX_BYTES = 2 * 1024 * 1024
"""Предел одного изображения до кодирования в Base64."""

_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/avif"}
"""Разрешены только растровые изображения."""


def _image_url(value: Any) -> URL | None:
    """Разрешить относительный путь или полный адрес на том же сервере."""
    if not isinstance(value, str) or not value:
        return None
    try:
        url = _CDN.join(URL(value))
        if url.scheme != "https" or url.raw_authority != _CDN.raw_authority:
            return None
    except ValueError:
        return None
    return url


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/device_image",
        vol.Required("device_id"): str,
        vol.Required("field"): str,
    }
)
@websocket_api.async_response
async def ws_device_image(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Вернуть изображение известного устройства без передачи адреса из браузера."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Интеграция SberHome не загружена")
        return
    raw = coord.state_cache.get_raw_payload(msg["device_id"]) or {}
    images = raw.get("images") or {}
    url = _image_url(images.get(msg["field"])) if isinstance(images, dict) else None
    if url is None:
        connection.send_error(msg["id"], "not_found", "Изображение недоступно")
        return
    # Общий клиент HA не содержит токенов API Сбера. Серверу не позволяем
    # менять адрес через перенаправление. Длину проверяем и без Content-Length.
    session = async_get_clientsession(hass)
    try:
        async with session.get(
            url,
            ssl=await async_init_ssl(hass),
            allow_redirects=False,
            timeout=ClientTimeout(total=8),
            auto_decompress=False,
        ) as response:
            if response.status != 200 or response.content_type not in _TYPES:
                raise ValueError
            content = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                if len(content) + len(chunk) > _MAX_BYTES:
                    raise ValueError
                content.extend(chunk)
            data = base64.b64encode(content).decode("ascii")
            connection.send_result(msg["id"], {"type": response.content_type, "data": data})
    except (ClientError, TimeoutError, ValueError):
        connection.send_error(msg["id"], "image_unavailable", "Не удалось загрузить изображение")
