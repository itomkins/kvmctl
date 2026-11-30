"""HTTPS to a KVM with a pinned self-signed certificate, and URL failover on connect.

TLS: the devices use self-signed certificates, so default CA verification cannot
work. Instead of turning checking off, every connection compares the SHA-256 of
the certificate the server presented with the configured pin, and refuses before
any request (and so before any credentials) is sent.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import http.client
import os
import socket
import ssl
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from .errors import KvmctlError

CONNECT_TIMEOUT_S = 4.0
REQUEST_TIMEOUT_S = 20.0

_WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455
_WS_MAX_HANDSHAKE = 16384

# Connection-level failures: the link is down, nothing was sent.
_UNREACHABLE_ERRNOS = frozenset({errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN, errno.ENETDOWN})


class _Unreachable(Exception):
    """The URL could not be connected to at all (refused, timed out, unreachable)."""


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    content_type: str | None  # None: the server sent no Content-Type
    body: bytes


@dataclass(frozen=True)
class Fingerprint:
    url: str
    sha256: str | None
    error: str | None


def _context() -> ssl.SSLContext:
    # CA verification is replaced by the fingerprint pin checked in _open().
    # Every caller that sends a request goes through that check.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _open(url: str) -> tuple[http.client.HTTPSConnection, str]:
    """Connect and complete the TLS handshake. Return the connection and the
    certificate's SHA-256 (lowercase hex). Raise _Unreachable on a
    connection-level failure, KvmctlError on anything else."""
    parts = urlsplit(url)
    assert parts.hostname is not None, url  # config validated it
    conn = http.client.HTTPSConnection(
        parts.hostname, parts.port or 443, timeout=CONNECT_TIMEOUT_S, context=_context()
    )
    try:
        conn.connect()
    except ssl.SSLError as e:  # before OSError: SSLError is a subclass
        raise KvmctlError(f"{url}: TLS handshake failed: {e}") from None
    except (ConnectionRefusedError, TimeoutError, socket.timeout) as e:
        raise _Unreachable(f"{url}: {e.strerror or 'timed out'}") from None
    except OSError as e:
        if e.errno in _UNREACHABLE_ERRNOS:
            raise _Unreachable(f"{url}: {e.strerror}") from None
        raise KvmctlError(f"{url}: cannot connect: {e}") from None
    der = conn.sock.getpeercert(binary_form=True)
    if der is None:
        conn.close()
        raise KvmctlError(f"{url}: server presented no TLS certificate")
    return conn, hashlib.sha256(der).hexdigest()


def fingerprints(urls: tuple[str, ...]) -> list[Fingerprint]:
    """The certificate fingerprint each URL presents now. Pin not consulted; no request sent."""
    out = []
    for url in urls:
        try:
            conn, sha = _open(url)
        except (_Unreachable, KvmctlError) as e:  # reported per URL: this command's job is to report
            out.append(Fingerprint(url, None, str(e)))
            continue
        conn.close()
        out.append(Fingerprint(url, sha, None))
    return out


class Transport:
    def __init__(self, name: str, urls: tuple[str, ...], pin: str | None, headers: dict[str, str]):
        assert urls, "config validation guarantees at least one URL"
        self._name = name
        self._urls = urls
        self._pin = pin
        self._headers = headers
        self._url: str | None = None  # the URL that answered first; used for the rest of the run

    @property
    def url(self) -> str:
        assert self._url is not None, "no request made yet"
        return self._url

    def _connect(self) -> http.client.HTTPSConnection:
        if self._pin is None:
            raise KvmctlError(
                f"kvm '{self._name}' has tls_sha256 = \"unpinned\"; run `kvmctl {self._name} fingerprint` "
                "and put the fingerprint in the config"
            )
        if self._url is not None:
            # Once a URL has answered, stay on it: an earlier request in this run may already have
            # delivered input, so a mid-run switch is a failure, not a failover.
            try:
                conn, sha = _open(self._url)
            except _Unreachable as e:
                raise KvmctlError(str(e)) from None
            self._check_pin(self._url, conn, sha)
            return conn
        # Deliberate exception to "no fallbacks": the device has two network links (wired, Wi-Fi),
        # so the configured URLs are tried in order. Move on only when the connection itself failed
        # (refused, timed out, unreachable), when nothing has been sent. A TLS error, a pin mismatch
        # or any HTTP response stops the run.
        skipped = []
        for url in self._urls:
            try:
                conn, sha = _open(url)
            except _Unreachable as e:
                skipped.append(str(e))
                continue
            self._check_pin(url, conn, sha)
            self._url = url
            note = f" (skipped {'; '.join(skipped)})" if skipped else ""
            print(f"kvmctl: {self._name}: {url} answered{note}", file=sys.stderr)
            return conn
        raise KvmctlError(f"kvm '{self._name}': no URL reachable: {'; '.join(skipped)}")

    def _check_pin(self, url: str, conn: http.client.HTTPSConnection, sha: str) -> None:
        if sha != self._pin:
            conn.close()
            raise KvmctlError(
                f"{url}: TLS certificate fingerprint {sha} does not match tls_sha256 for '{self._name}'; "
                f"refusing to send credentials (if the certificate legitimately changed, check "
                f"`kvmctl {self._name} fingerprint` and update the config)"
            )

    def request(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None = None,
        body: bytes = b"",
        content_type: str | None = None,
        timeout_s: float = REQUEST_TIMEOUT_S,  # longer for calls the device answers only when done
    ) -> Response:
        conn = self._connect()
        target = path + ("?" + urlencode(query) if query else "")
        headers = dict(self._headers)
        if content_type is not None:
            headers["Content-Type"] = content_type
        try:
            assert conn.sock is not None
            conn.sock.settimeout(timeout_s)
            conn.request(method, target, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except (OSError, http.client.HTTPException) as e:
            raise KvmctlError(f"{self.url}: {method} {path} failed: {e}") from None
        finally:
            conn.close()
        return Response(self.url, resp.status, resp.getheader("Content-Type"), data)

    @contextlib.contextmanager
    def websocket(self, path: str, query: dict[str, str]) -> Iterator[None]:
        """Hold a WebSocket open for the duration of the block, without reading its messages.

        For devices that only do work (e.g. run their video encoder) while a viewer is connected.
        Keep the block short: the server's heartbeat pings go unanswered.
        """
        conn = self._connect()
        sock = conn.sock
        assert sock is not None
        key = base64.b64encode(os.urandom(16))
        lines = [
            f"GET {path}?{urlencode(query)} HTTP/1.1",
            f"Host: {urlsplit(self.url).netloc}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key.decode()}",
            "Sec-WebSocket-Version: 13",
            *(f"{k}: {v}" for k, v in self._headers.items()),
        ]
        try:
            sock.settimeout(REQUEST_TIMEOUT_S)
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(4096)
                if not chunk or len(head) > _WS_MAX_HANDSHAKE:
                    raise KvmctlError(f"{self.url}: WebSocket {path}: no complete handshake response")
                head += chunk
        except OSError as e:
            conn.close()
            raise KvmctlError(f"{self.url}: WebSocket {path} failed: {e}") from None
        status_line, *header_lines = head.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
        headers = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in header_lines)}
        expected = base64.b64encode(hashlib.sha1(key + _WS_GUID).digest()).decode()
        if status_line.split(" ")[1:2] != ["101"] or headers.get("sec-websocket-accept") != expected:
            conn.close()
            raise KvmctlError(f"{self.url}: WebSocket {path} refused: {status_line}")
        try:
            yield
        finally:
            # Close frame (opcode 8, masked as clients must, empty payload), then drop the connection.
            with contextlib.suppress(OSError):  # the device may already have closed it; we are leaving either way
                sock.sendall(b"\x88\x80" + os.urandom(4))
            conn.close()
