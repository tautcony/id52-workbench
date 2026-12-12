#!/usr/bin/env python3
"""Prepare and pixel-check firmware P1 text rendering."""

import argparse
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import id52_dat
import id52_zh_proto

PATCH = ROOT / "build/zh/patch.json"
P1 = ROOT / "build/p1_render"
FB_WIDTH, FB_HEIGHT, FB_STRIDE = 320, 280, 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT


def prepare(c1, c4):
    data = json.loads(PATCH.read_text())
    fonts = id52_dat.read_fonts(c1, c4)
    # 7 actual slots = title plus six list entries; synthetic mixed row is omitted.
    entries = [x for x in data["entries"] if not x.get("synthetic")]
    specs = []
    for idx, item in enumerate(entries):
        font = fonts[4] if idx == 0 else fonts[3]
        raw = c1[item["slot_offset"] : item["slot_offset"] + item["slot_size"]]
        assert raw.hex() == item["after_hex"], f"patched slot mismatch: {item['key']}"
        raw = raw.split(b"\0", 1)[0]
        measured = id52_zh_proto.run_text(raw, font, c4, mode=1)
        x = 12 if idx == 0 else 52
        top = 8 if idx == 0 else 51 + (idx - 1) * 34
        for event in measured["events"]:
            code = int(event["code"], 16)
            g = id52_dat.glyph_of(font, c4, code)
            if g is None:
                raise ValueError(f"font lookup miss {code:04x} in font {font['index']}")
            advance = g["advance"]
            if event["width_px"] != advance:
                raise ValueError(f"measure/descriptor width mismatch: {code:04x}")
            if not g.get("empty"):
                specs.append(
                    f"{g['offset']},{advance},{g['height']},{(advance + 1) // 2},{top + g['top']},{x}"
                )
            x += advance
    if len(entries) != 7:
        raise ValueError(f"expected 7 patched real strings, got {len(entries)}")
    P1.mkdir(parents=True, exist_ok=True)
    (P1 / "spec.txt").write_text(";".join(specs) + "\n")
    print(
        f"prepared {len(entries)} strings, {len(specs)} glyphs from patched c1/c4; real advances summed from descriptors"
    )


def render_expected(c1, c4, ramp):
    specs = (P1 / "spec.txt").read_text().strip().split(";")
    palette_offset = 0x41790 + 0x6A + ramp * 32
    palette = struct.unpack_from(">16H", c1, palette_offset)
    expected = bytearray(FB_SIZE)
    for spec in specs:
        off, width, height, stride, top, x = map(int, spec.split(","))
        for row in range(height):
            source = off + row * stride
            y = top + row
            if y < 0 or y >= FB_HEIGHT:
                continue
            for col in range(width):
                packed = c4[source + col // 2]
                level = (packed >> (4 if col % 2 == 0 else 0)) & 0xF
                if level == 15:
                    continue
                pixel = palette[level]
                target = y * FB_STRIDE + (x + col) * 2
                expected[target : target + 2] = struct.pack("<H", pixel)
    return bytes(expected)


def verify_frame(frame, c1, c4, ramp):
    if len(frame) != FB_SIZE:
        raise AssertionError(f"frame size {len(frame)} != {FB_SIZE}")
    expected = render_expected(c1, c4, ramp)
    if frame != expected:
        mismatch = next(i for i, (a, b) in enumerate(zip(frame, expected)) if a != b)
        raise AssertionError(
            f"frame mismatch at byte 0x{mismatch:x}: got {frame[mismatch : mismatch + 2].hex()} expected {expected[mismatch : mismatch + 2].hex()}"
        )
    return sum(expected[i : i + 2] != b"\0\0" for i in range(0, FB_SIZE, 2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--component1", default="build/zh/component1.patched.bin")
    parser.add_argument("--component4", default="build/zh/component4.patched.bin")
    parser.add_argument("--verify", default="")
    parser.add_argument("--ramp", type=int, default=0, choices=range(4))
    args = parser.parse_args()
    c1 = Path(args.component1).read_bytes()
    c4 = Path(args.component4).read_bytes()
    prepare(c1, c4)
    if args.verify:
        count = verify_frame(Path(args.verify).read_bytes(), c1, c4, args.ramp)
        print(
            f"pixel verification passed: ramp={args.ramp}, {FB_WIDTH}x{FB_HEIGHT}, ink_pixels={count}, full-frame match"
        )


if __name__ == "__main__":
    main()
