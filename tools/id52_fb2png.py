#!/usr/bin/env python3
"""把固件帧缓冲 dump（RGB565，320x280，stride 640B）转成 PNG。"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

W, H = 320, 280


def rgb565(v: int) -> tuple[int, int, int]:
    r = (v >> 11) & 0x1F
    g = (v >> 5) & 0x3F
    b = v & 0x1F
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def to_png(raw: bytes, out: Path) -> None:
    rows = []
    for y in range(H):
        row = bytearray(b"\x00")
        for x in range(W):
            v = struct.unpack_from("<H", raw, (y * W + x) * 2)[0]
            row.extend(rgb565(v))
        rows.append(bytes(row))
    data = zlib.compress(b"".join(rows), 9)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
    out.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                    + chunk(b"IDAT", data) + chunk(b"IEND", b""))


def main() -> int:
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    raw = src.read_bytes()
    if len(raw) < W * H * 2:
        print(f"帧缓冲过短: {len(raw)} < {W * H * 2}")
        return 1
    to_png(raw, dst)
    print(f"写出 {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
