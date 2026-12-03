"""Pinned WSS and bounded UDP adapters, with no HA or credential storage."""

from __future__ import annotations

import asyncio
import errno
import inspect
import logging
import secrets
import socket
import ssl
from collections.abc import Awaitable, Callable
from typing import Any, Protocol


class CastWebSocket(Protocol):
    """The peer's DER certificate is checked before any JWT is sent."""

    @property
    def peer_certificate(self) -> bytes: ...
    async def send(self, data: bytes) -> None: ...
    async def recv(self) -> bytes | str: ...
    async def close(self) -> None: ...


class AudioDatagram(Protocol):
    """One dynamically selected even port, advertised to the receiver in Start."""

    @property
    def local_ip(self) -> str: ...
    @property
    def port(self) -> int: ...
    async def async_send(self, data: bytes) -> None: ...
    def close(self) -> None: ...


WebSocketFactory = Callable[[str, ssl.SSLContext], Awaitable[CastWebSocket]]
DatagramFactory = Callable[[str], Awaitable[AudioDatagram]]


def pinned_context(certificate: str) -> ssl.SSLContext:
    """Trust only the supplied leaf and check X509 validity during TLS handshake."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False  # Discovery supplies an IP, identity is the backend certificate.
    context.verify_mode = ssl.CERT_REQUIRED
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cadata=certificate)
    return context


class _WebSocket:
    def __init__(self, connection: Any) -> None:
        self._connection = connection

    @property
    def peer_certificate(self) -> bytes:
        ssl_object = self._connection.transport.get_extra_info("ssl_object")
        return ssl_object.getpeercert(binary_form=True) if ssl_object is not None else b""

    async def send(self, data: bytes) -> None:
        await self._connection.send(data)

    async def recv(self) -> bytes | str:
        data: bytes | str = await self._connection.recv()
        return data

    async def close(self) -> None:
        await self._connection.close()


async def default_websocket(host: str, context: ssl.SSLContext) -> CastWebSocket:
    """No token in URL or headers; no automatic reconnect or proxy on the LAN."""
    import websockets

    # Never let framework DEBUG frame dumps expose backend authentication.
    logger = logging.Logger(__name__, level=logging.WARNING)
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    options: dict[str, Any] = {
        "logger": logger,
        "ssl": context,
        "compression": None,
        "open_timeout": 5,
        "close_timeout": 1,
        "max_size": 65536,
        "max_queue": 8,
    }
    # websockets12–14 have no proxy option; 15+ enables environment proxies by default.
    if "proxy" in inspect.signature(websockets.connect).parameters:
        options["proxy"] = None
    return _WebSocket(await websockets.connect(f"wss://{host}:20000", **options))


class _Datagram:
    def __init__(self, sock: socket.socket, local_ip: str, port: int) -> None:
        self._socket = sock
        self.local_ip = local_ip
        self.port = port

    async def async_send(self, data: bytes) -> None:
        async with asyncio.timeout(1):
            await asyncio.get_running_loop().sock_sendall(self._socket, data)

    def close(self) -> None:
        self._socket.close()


async def default_datagram(host: str) -> AudioDatagram:
    """Find the route without transmitting, then choose an unused even audio port."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect((host, 10001))
        local_ip = route.getsockname()[0]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        ports = range(10000, 35621, 2)
        first = secrets.randbelow(len(ports))
        for index in range(len(ports)):
            port = ports[(first + index) % len(ports)]
            try:
                sock.bind((local_ip, port))
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
            else:
                break
        else:
            raise OSError("No free even audio port")
        sock.connect((host, port))
        sock.setblocking(False)
        return _Datagram(sock, local_ip, port)
    except BaseException:
        sock.close()
        raise
