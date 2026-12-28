"""HA-side WebSocket adapter — aiohttp реализация `WebSocketProtocol` из salute_client.home.

Зачем отдельный adapter:
- `salute_client.home.transport.ws` определяет `WebSocketProtocol` (`recv` / `send` / `close`).
- `salute_client.home.transport.ws.default_websockets_factory` использует библиотеку `websockets`.
- HA core всё равно тянет `aiohttp` → переиспользуем его (одна меньше зависимость).
- `salute-client/` НЕ может импортировать `aiohttp` (CLAUDE.md: zero HA imports).
  Поэтому adapter живёт в HA-side в `runtime/ws_adapter.py`.

Использование:

    session = async_get_clientsession(hass)
    factory = make_aiohttp_factory(session)
    ws = WebSocketClient(auth=auth, callback=router, factory=factory)
"""

from __future__ import annotations

import ssl
from collections.abc import Callable
from typing import Any

import aiohttp


class AiohttpWsAdapter:
    """Wrapper над `aiohttp.ClientWebSocketResponse` под `WebSocketProtocol`.

    `recv()` блокирует пока не пришло сообщение. На close/error поднимает
    `ConnectionResetError` — `WebSocketClient` обработает его как сетевую ошибку
    и попытается reconnect.
    """

    __slots__ = ("_ws",)

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws

    async def recv(self) -> str | bytes:
        msg = await self._ws.receive()
        if msg.type == aiohttp.WSMsgType.TEXT:
            return msg.data
        if msg.type == aiohttp.WSMsgType.BINARY:
            return msg.data
        # CLOSE / CLOSING / CLOSED / ERROR
        raise ConnectionResetError(f"WS closed with type={msg.type.name}")

    async def send(self, data: str | bytes) -> None:
        if isinstance(data, bytes):
            await self._ws.send_bytes(data)
        else:
            await self._ws.send_str(data)

    async def close(self) -> None:
        if not self._ws.closed:
            await self._ws.close()


def make_aiohttp_factory(
    session: aiohttp.ClientSession,
    heartbeat: float | None = 30.0,
    ssl_context: ssl.SSLContext | None = None,
) -> Callable[..., Any]:
    """Создать `WebSocketFactory`-совместимую функцию на основе aiohttp session.

    Args:
        session: shared `aiohttp.ClientSession` (получи через
            `homeassistant.helpers.aiohttp_client.async_get_clientsession`).
        heartbeat: интервал ping/pong в секундах (issue #35). Без heartbeat
            half-open TCP (NAT/роутер молча дропает idle-мэппинг) не
            детектируется: `recv()` блокируется навсегда, `ws_connected`
            остаётся True, reconnect не происходит и все push'и молча
            пропадают. aiohttp сам шлёт ping и закрывает соединение при
            отсутствии pong — recv получает ошибку, reconnect-loop оживает.
            None = отключить (поведение до v5.12.2).

    Returns:
        Async factory `(url, headers) -> AiohttpWsAdapter`. Передавай в
        `WebSocketClient(factory=...)`.
    """

    async def factory(url: str, headers: dict[str, str]) -> AiohttpWsAdapter:
        ws = await session.ws_connect(
            url,
            headers=headers,
            heartbeat=heartbeat,
            ssl=ssl_context if ssl_context is not None else True,
        )
        return AiohttpWsAdapter(ws)

    return factory
