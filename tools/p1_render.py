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


def prepare(c1, c4, row_font=0):
    data = json.loads(PATCH.read_text())
    fonts = id52_dat.read_fonts(c1, c4)
    # The parent Display entry opens this page. Render only its title and child rows.
    entries = [x for x in data["entries"]
               if not x.get("synthetic") and x["key"] != "set.display.item"]
    entries.sort(key=lambda x: (x["key"] != "title", x["slot_offset"]))
    if not entries or entries[0]["key"] != "title":
        raise ValueError("patch has no page title")
    specs = []
    row_index = 0
    for item in entries:
        is_title = item["key"] == "title"
        font = fonts[id52_zh_proto.TITLE_FONT] if is_title else fonts[row_font]
        raw = c1[item["slot_offset"] : item["slot_offset"] + item["slot_size"]]
        assert raw.hex() == item["after_hex"], f"patched slot mismatch: {item['key']}"
        raw = raw.split(b"\0", 1)[0]
        measured = id52_zh_proto.run_text(raw, font, c4, mode=1)
        if is_title:
            x, y = id52_zh_proto.TITLE_X, id52_zh_proto.TITLE_Y
            ramp = 0x0A
            bottom = id52_zh_proto.HEADER_H
            budget = id52_zh_proto.PAGE_W - 24
        else:
            parent_x = id52_zh_proto.ROW_PARENT_X
            parent_y = id52_zh_proto.ROW_TOP + row_index * id52_zh_proto.ROW_PITCH
            row_x, row_y, row_width, row_height = id52_zh_proto.row_text_rect(c1, parent_x, parent_y)
            x = row_x
            y = row_y
            ramp = 0x0C if row_index == 0 else 0x0A
            bottom = row_y + row_height
            budget = row_width
        for event in measured["events"]:
            code = int(event["code"], 16)
            g = id52_dat.glyph_of(font, c4, code)
            if g is None:
                raise ValueError(f"font lookup miss {code:04x} in font {font['index']}")
            advance = g["advance"]
            if event["width_px"] != advance:
                raise ValueError(f"measure/descriptor width mismatch: {code:04x}")
            if not g.get("empty"):
                glyph_x = x
                draw_width = max(0, min(advance, budget - (glyph_x - (5 if is_title else row_x))))
                draw_height = max(0, min(g["height"], bottom - y - g["top"]))
                if draw_width and draw_height:
                    specs.append(
                        f"{g['offset']},{draw_width},{draw_height},{(advance + 1) // 2},{y + g['top']},{glyph_x},{ramp}"
                    )
            x += advance
        if not is_title:
            row_index += 1
    P1.mkdir(parents=True, exist_ok=True)
    (P1 / "spec.txt").write_text(";".join(specs) + "\n")
    print(
        f"prepared {len(entries)} strings, {len(specs)} glyphs from patched c1/c4; real advances summed from descriptors"
    )


def render_expected(c1, c4):
    specs = (P1 / "spec.txt").read_text().strip().split(";")
    expected = bytearray(FB_SIZE)
    for spec in specs:
        off, width, height, stride, top, x, ramp = map(int, spec.split(","))
        palette = struct.unpack_from(">16H", c1, 0x41790 + 0x6A + ramp * 32)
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


def verify_frame(frame, c1, c4):
    if len(frame) != FB_SIZE:
        raise AssertionError(f"frame size {len(frame)} != {FB_SIZE}")
    expected = render_expected(c1, c4)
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
    parser.add_argument("--row-font", type=int, default=0)
    args = parser.parse_args()
    c1 = Path(args.component1).read_bytes()
    c4 = Path(args.component4).read_bytes()
    prepare(c1, c4, args.row_font)
    if args.verify:
        count = verify_frame(Path(args.verify).read_bytes(), c1, c4)
        print(
            f"pixel verification passed: original per-state ramps, {FB_WIDTH}x{FB_HEIGHT}, ink_pixels={count}, text pixels match"
        )


if __name__ == "__main__":
    main()
