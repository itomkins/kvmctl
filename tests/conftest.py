"""A real local HTTPS server standing in for the KVM, and helpers to run the CLI against it.

tests/data/stub-cert.pem and stub-key.pem are a throwaway self-signed pair for 127.0.0.1,
made for these tests only.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import ssl
import struct
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlsplit

import pytest

from kvmctl.cli import main

DATA = Path(__file__).parent / "data"
CERT = DATA / "stub-cert.pem"
KEY = DATA / "stub-key.pem"
CERT_SHA256 = hashlib.sha256(ssl.PEM_cert_to_DER_cert(CERT.read_text())).hexdigest()
PASSWORD = "stub-password-not-real"


def make_jpeg(width: int, height: int) -> bytes:
    """Smallest byte string jpeg.size() accepts: SOI, APP0, SOF0, EOI."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def ok(result: object = None) -> tuple[int, str, bytes]:
    return 200, "application/json; charset=utf-8", json.dumps({"ok": True, "result": result or {}}).encode()


def streamer(online: bool = True, signal: bool = True, width: int = 1920, height: int = 1080) -> tuple[int, str, bytes]:
    return ok({"streamer": {
        "hdmi": {"out_signal": False, "signal": signal},
        "source": {"online": online, "resolution": {"width": width, "height": height}},
    }})


def hid(keyboard: bool = True, mouse: bool = True, absolute: bool = True) -> tuple[int, str, bytes]:
    return ok({"keyboard": {"online": keyboard}, "mouse": {"online": mouse, "absolute": absolute}})


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes
    viewers: int  # WebSocket viewers open when the request arrived


Reply = tuple[int, str, bytes]


@dataclass
class Stub:
    url: str
    # A route is a fixed reply or a function of the stub (to depend on whether a viewer is open).
    routes: dict[tuple[str, str], Reply | Callable[[Stub], Reply]] = field(default_factory=dict)
    requests: list[Request] = field(default_factory=list)
    viewers: int = 0
    viewer_sessions: int = 0

    def posts(self) -> list[Request]:
        return [r for r in self.requests if r.method == "POST"]


def idle_streamer(stub: Stub) -> Reply:
    """kvmd with no viewer: the streamer is stopped and reported as null."""
    return streamer() if stub.viewers else ok({"streamer": None})


def healthy_routes() -> dict[tuple[str, str], Reply | Callable[[Stub], Reply]]:
    return {
        ("GET", "/api/info"): ok({"system": {"kvmd": {"version": "4.82"}}}),
        ("GET", "/api/streamer"): streamer(),
        ("GET", "/api/hid"): hid(),
        ("GET", "/api/hid/keymaps"): ok({"keymaps": {"available": ["en-gb", "en-us"], "default": "en-us"}}),
        ("GET", "/api/streamer/snapshot"): (200, "image/jpeg", make_jpeg(1920, 1080)),
        ("POST", "/api/hid/print"): ok(),
        ("POST", "/api/hid/events/send_shortcut"): ok(),
        ("POST", "/api/hid/events/send_mouse_move"): ok(),
        ("POST", "/api/hid/events/send_mouse_button"): ok(),
        ("POST", "/api/hid/events/send_mouse_wheel"): ok(),
    }


@dataclass
class SwitchSim:
    """The four-port switch as GL.iNet's kvmd reports it. After set_active, the new port becomes
    active (and video returns) `delay` seconds later; with `never`, it never does."""
    active: int = 0
    links: list[bool] = field(default_factory=lambda: [True, True, False, True])
    delay: float = 0.3
    never: bool = False
    target: int | None = None
    set_at: float = 0.0

    def settle(self) -> bool:
        """Apply a pending switch if its time has come; True while one is still pending."""
        if self.target is None:
            return False
        if not self.never and time.monotonic() >= self.set_at + self.delay:
            self.active, self.target = self.target, None
            return False
        return True

    def state(self, stub: Stub) -> Reply:
        pending = self.settle()
        return ok({
            "model": {"ports": [{"id": f"1.{i + 1}", "channel": i, "name": "", "unit": 0} for i in range(4)]},
            "video": {"links": self.links},
            "summary": {"active_id": f"1.{self.active + 1}", "active_port": self.active, "synced": not pending},
        })

    def set_active(self, stub: Stub) -> Reply:
        self.target = int(stub.requests[-1].query["port"])
        self.set_at = time.monotonic()
        return ok()

    def streamer(self, stub: Stub) -> Reply:
        return streamer(signal=not self.settle())


def quad_routes(sim: SwitchSim) -> dict[tuple[str, str], Reply | Callable[[Stub], Reply]]:
    routes = healthy_routes()
    routes[("GET", "/api/switch")] = sim.state
    routes[("POST", "/api/switch/set_active")] = sim.set_active
    routes[("GET", "/api/streamer")] = sim.streamer
    return routes


QUAD_PORTS = [
    {"name": "desk", "keymap": "en-gb", "boot_menu_key": None},
    {"name": "server", "keymap": "en-us", "boot_menu_key": "F7"},
    {"name": "nas", "keymap": "en-gb", "boot_menu_key": "F12"},
    {"name": "lab", "keymap": "en-gb", "boot_menu_key": "F7"},
]


def _serve(stub_holder: list[Stub], tls: bool) -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            stub = stub_holder[0]
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            stub.requests.append(Request(
                self.command, parts.path, dict(parse_qsl(parts.query)), dict(self.headers), body, stub.viewers))
            if parts.path == "/api/ws" and self.headers.get("Upgrade") == "websocket":
                self._websocket(stub)
                return
            route = stub.routes.get((self.command, parts.path), (404, "text/plain", b"404: Not Found"))
            status, ctype, payload = route(stub) if callable(route) else route
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _websocket(self, stub: Stub) -> None:
            accept = base64.b64encode(hashlib.sha1(
                self.headers["Sec-WebSocket-Key"].encode() + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                             b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            self.wfile.flush()
            stub.viewers += 1
            stub.viewer_sessions += 1
            try:
                while self.rfile.read(1):  # until the client closes
                    pass
            finally:
                stub.viewers -= 1
            self.close_connection = True

        do_GET = _handle
        do_POST = _handle

        def log_message(self, *args: object) -> None:
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request: object, client_address: object) -> None:
            pass  # clients that drop the connection on purpose (pin mismatch) are expected here

    server = Server(("127.0.0.1", 0), Handler)
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(CERT, KEY)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server, server.server_address[1]


@pytest.fixture
def stub():
    holder: list[Stub] = []
    server, port = _serve(holder, tls=True)
    holder.append(Stub(url=f"https://127.0.0.1:{port}", routes=healthy_routes()))
    yield holder[0]
    server.shutdown()
    server.server_close()


@pytest.fixture
def plain_http_port():
    """A server that speaks HTTP without TLS: a TLS handshake against it fails."""
    holder = [Stub(url="")]
    server, port = _serve(holder, tls=False)
    yield port
    server.shutdown()
    server.server_close()


@pytest.fixture
def refused_port() -> int:
    """A port with nothing listening: connecting is refused."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def write_config(tmp_path):
    pw = tmp_path / "kvm.env"
    pw.write_text(f"# comment\nOTHER=x\nKVM_PASSWORD={PASSWORD}\n")

    def write(urls: list[str], pin: str = CERT_SHA256, keymap: str = "en-gb", name: str = "office",
              boot_menu_key: str | None = "F11") -> Path:
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"kvm": {name: {
            "type": "glkvm-rm1", "urls": urls, "user": "admin", "password_file": str(pw),
            "password_key": "KVM_PASSWORD", "tls_sha256": pin, "keymap": keymap, "boot_menu_key": boot_menu_key,
        }}}))
        return path

    return write


@pytest.fixture
def write_quad_config(tmp_path):
    pw = tmp_path / "kvm.env"
    pw.write_text(f"KVM2_PASSWORD={PASSWORD}\n")

    def write(urls: list[str], ports: list[dict[str, str | None]] = QUAD_PORTS) -> Path:
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"kvm": {"quad": {
            "type": "glkvm-rm4pe", "urls": urls, "user": "admin", "password_file": str(pw),
            "password_key": "KVM2_PASSWORD", "tls_sha256": CERT_SHA256, "ports": ports,
        }}}))
        return path

    return write


@pytest.fixture
def run(capsys):
    """Run the CLI; return (exit code, stdout, stderr)."""

    def go(config: Path, *args: str) -> tuple[int, str, str]:
        code = main(["--config", str(config), *args])
        out, err = capsys.readouterr()
        return code, out, err

    return go
