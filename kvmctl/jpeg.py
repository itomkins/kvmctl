"""Pixel size of a JPEG, read from its SOF header."""

from __future__ import annotations

import struct

from .errors import KvmctlError

# SOF0..SOF15 except DHT (C4), JPG (C8) and DAC (CC).
_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_STANDALONE = frozenset({0x01, *range(0xD0, 0xD8)})  # TEM, RST0..7: no length field


def size(data: bytes) -> tuple[int, int]:
    """(width, height). KvmctlError if data is not a JPEG with a frame header."""
    if data[:2] != b"\xff\xd8":
        raise KvmctlError("snapshot is not a JPEG (no SOI marker)")
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise KvmctlError(f"snapshot JPEG is malformed at byte {i}")
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker in _STANDALONE:
            i += 2
            continue
        (length,) = struct.unpack(">H", data[i + 2 : i + 4])
        if marker in _SOF_MARKERS:
            if i + 9 > len(data):
                break
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        if marker == 0xDA:  # start of scan before any frame header
            break
        i += 2 + length
    raise KvmctlError("snapshot JPEG has no frame header")
