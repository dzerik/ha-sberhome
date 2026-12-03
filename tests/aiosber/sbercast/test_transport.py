"""Exercise native adapter boundaries without any LAN sockets or TLS servers."""

import errno
from types import SimpleNamespace

import pytest

from custom_components.sberhome.aiosber.sbercast import transport

from .test_backend import certificate


class Connection:
    def __init__(self):
        self.out = []
        self.closed = False
        self.transport = SimpleNamespace(
            get_extra_info=lambda key: SimpleNamespace(getpeercert=lambda **kwargs: b"cert")
        )

    async def send(self, data):
        self.out.append(data)

    async def recv(self):
        return b"reply"

    async def close(self):
        self.closed = True


@pytest.mark.parametrize("modern", [False, True])
async def test_default_websocket_limits_proxy_and_peer_certificate(monkeypatch, modern):
    import websockets

    received = []
    connection = Connection()

    async def legacy(url, **kwargs):
        received.append((url, kwargs))
        return connection

    async def current(url, *, proxy=True, **kwargs):
        received.append((url, {"proxy": proxy, **kwargs}))
        return connection

    monkeypatch.setattr(websockets, "connect", current if modern else legacy)
    context = transport.pinned_context(certificate())
    ws = await transport.default_websocket("10.0.0.1", context)
    url, options = received[0]
    assert url == "wss://10.0.0.1:20000"
    assert options["ssl"] is context
    assert options["max_size"] == 65536
    assert options["compression"] is None
    if modern:
        assert options["proxy"] is None
    else:
        assert "proxy" not in options
    assert ws.peer_certificate == b"cert"
    await ws.send(b"request")
    assert connection.out == [b"request"]
    assert await ws.recv() == b"reply"
    connection.transport = SimpleNamespace(get_extra_info=lambda key: None)
    assert ws.peer_certificate == b""
    await ws.close()
    assert connection.closed


class Socket:
    def __init__(self, *, busy=0, fatal=False):
        self.busy = busy
        self.fatal = fatal
        self.binds = []
        self.connects = []
        self.closed = False
        self.blocking = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def connect(self, address):
        self.connects.append(address)

    def getsockname(self):
        return ("10.0.0.2", 10001)

    def bind(self, address):
        self.binds.append(address)
        if self.fatal:
            raise OSError(errno.EACCES, "denied")
        if self.busy:
            self.busy -= 1
            raise OSError(errno.EADDRINUSE, "busy")

    def setblocking(self, flag):
        self.blocking = flag

    def close(self):
        self.closed = True


async def test_udp_selects_next_even_port_and_closes(monkeypatch):
    route, audio = Socket(), Socket(busy=1)
    sockets = iter([route, audio])
    monkeypatch.setattr(transport.socket, "socket", lambda *args: next(sockets))
    monkeypatch.setattr(transport.secrets, "randbelow", lambda count: 0)
    udp = await transport.default_datagram("10.0.0.1")
    assert route.closed
    assert audio.binds == [("10.0.0.2", 10000), ("10.0.0.2", 10002)]
    assert audio.connects == [("10.0.0.1", 10002)]
    assert not audio.blocking
    assert udp.local_ip == "10.0.0.2" and udp.port == 10002
    sent = []

    async def sendall(sock, data):
        sent.append((sock, data))

    monkeypatch.setattr(
        transport.asyncio, "get_running_loop", lambda: SimpleNamespace(sock_sendall=sendall)
    )
    await udp.async_send(b"packet")
    assert sent == [(audio, b"packet")]
    udp.close()
    assert audio.closed


@pytest.mark.parametrize("fatal", [True, False])
async def test_udp_bind_failure_closes_socket(monkeypatch, fatal):
    route, audio = Socket(), Socket(busy=50000, fatal=fatal)
    sockets = iter([route, audio])
    monkeypatch.setattr(transport.socket, "socket", lambda *args: next(sockets))
    monkeypatch.setattr(transport.secrets, "randbelow", lambda count: 0)
    with pytest.raises(OSError):
        await transport.default_datagram("10.0.0.1")
    assert route.closed and audio.closed


async def test_control_frame_debug_logging_is_isolated(monkeypatch, caplog):
    import logging

    import websockets

    secret = b"BACKEND_JWT_PRIVATE_OFFLINE_MARKER"
    caplog.set_level(logging.DEBUG, logger="websockets.client")
    observed = {}

    async def connect(uri, **options):
        observed.update(options)
        connection = Connection()

        async def send(data):
            options.get("logger", logging.getLogger("websockets.client")).debug("BINARY %r", data)

        connection.send = send
        return connection

    monkeypatch.setattr(websockets, "connect", connect)
    ws = await transport.default_websocket("10.0.0.1", object())
    await ws.send(secret)
    assert secret.decode() not in caplog.text
    assert observed["logger"].getEffectiveLevel() >= logging.WARNING
    await ws.close()
