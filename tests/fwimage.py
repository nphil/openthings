"""A synthetic WSM02 firmware container with correct framing and CRCs, for tests."""

from __future__ import annotations

import zlib


def make_container(version: int = 104, size: int = 0x2000) -> bytes:
    """A container of `size` bytes whose header, section records and CRCs all verify."""
    data = bytearray(size)

    def put(offset: int, value: int) -> None:
        data[offset : offset + 4] = value.to_bytes(4, "little")

    section = (size - 4 - 0x84) // 4
    starts = [0x84 + i * section for i in range(4)]
    for i, start in enumerate(starts):
        end = starts[i + 1] if i < 3 else size - 4
        data[start:end] = bytes([i + 1]) * (end - start)
    put(0, size)
    put(4, 1)
    put(8, version)
    put(0x2C, 0x500001)
    for i, start in enumerate(starts):
        end = starts[i + 1] if i < 3 else size - 4
        for j, value in enumerate((0x100001 + i, start, end - start, zlib.crc32(bytes(data[start:end])), version)):
            put(0x30 + 20 * i + 4 * j, value)
    put(0x28, zlib.crc32(bytes(data[0:0x28])))
    put(0x80, zlib.crc32(bytes(data[0x2C:0x80])))
    put(size - 4, zlib.crc32(bytes(data[0 : size - 4])))
    return bytes(data)
