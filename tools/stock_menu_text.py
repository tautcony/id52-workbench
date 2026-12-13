#!/usr/bin/env python3
"""Stock ID-52 menu text placement, font pixels, and palette helpers.

The reference geometry and styles are matched against the 320x280 TIME SET
screen embedded in Icom's manual. It is a same-class menu reference for SET >
Display, not a runtime dump of that page's RAM state.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import id52_dat
import id52_zh_proto

PAGE_SIZE = (320, 280)
TITLE_FONT = 0
TITLE_ORIGIN = (5, 3)
ROW_FONT = 0
ROW_PARENT_ORIGIN = (1, 40)
ROW_PITCH = 40
NORMAL_RAMP = 0x0A
SELECTED_RAMP = 0x0C
TITLE_RAMP = 0x03
PAGE_COUNTER_FONT = 3
PAGE_COUNTER_ORIGIN = (289, 19)
PAGE_COUNTER_RAMP = 0x08
GRAY2_TRANSPARENT = 3


@dataclass(frozen=True)
class TextPixels:
    text: str
    font: int
    origin: tuple[int, int]
    advance: int
    ink_threshold: float
    # Each item is (screen_x, screen_y, source_level, RGB888 palette result).
    pixels: tuple[tuple[int, int, int, tuple[int, int, int]], ...]


def menu_row_origin(c1: bytes, row_index: int) -> tuple[int, int]:
    """Return the manual-matched row text origin using the shared rect helper."""
    parent_x = ROW_PARENT_ORIGIN[0]
    parent_y = ROW_PARENT_ORIGIN[1] + row_index * ROW_PITCH
    x, y, _, _ = id52_zh_proto.row_text_rect(c1, parent_x, parent_y)
    return x, y


def text_origin(c1: bytes, kind: str, row_index: int = 0) -> tuple[int, int]:
    if kind == "title":
        return TITLE_ORIGIN
    if kind == "row":
        return menu_row_origin(c1, row_index)
    if kind == "page_counter":
        return PAGE_COUNTER_ORIGIN
    raise ValueError(f"unknown stock text kind: {kind}")


def ramp_rgb(c1: bytes, ramp: int) -> list[tuple[int, int, int]]:
    """Expand the firmware's big-endian RGB565 palette to display RGB888."""
    colors = struct.unpack_from(">16H", c1, id52_zh_proto.PALETTE_BASE + ramp * 32)
    return [
        (((value >> 11) & 0x1F) * 255 // 31,
         ((value >> 5) & 0x3F) * 255 // 63,
         (value & 0x1F) * 255 // 31)
        for value in colors
    ]


def glyph_text_pixels(c1: bytes, c4: bytes, fonts: list[dict], text: str,
                      font_index: int, origin: tuple[int, int], ramp: int) -> TextPixels:
    """Return opaque glyph pixels after firmware 2bpp/4bpp ramp lookup.

    The gray2 path expands each two-bit source level to palette index 0, 5, 10,
    or 15. Level 3 is transparent, so pixels beneath it remain unchanged.
    The gray4 path uses the nibble directly and treats 15 as transparent.
    """
    if not 0 <= font_index < len(fonts):
        raise ValueError(f"font index out of range: {font_index}")
    font = fonts[font_index]
    palette = ramp_rgb(c1, ramp)
    bits = 2 if font["pixel_format"] == "gray2" else 4
    scale = 5 if bits == 2 else 1
    transparent = 3 if bits == 2 else 15
    ox, oy = origin
    cursor = 0
    points = []
    for char in text:
        code = ord(char) if ord(char) < 0x100 else id52_dat.encode_sjis(char)
        if code is None:
            raise ValueError(f"no stock encoding for {char!r}")
        glyph = id52_dat.glyph_of(font, c4, code)
        if glyph is None:
            raise ValueError(f"font {font_index} has no descriptor for {char!r} (0x{code:04x})")
        if not glyph.get("empty"):
            raster = id52_dat.glyph_raster(font, c4, code)
            for dy, row in enumerate(raster):
                for dx, level in enumerate(row):
                    if level == transparent:
                        continue
                    points.append((ox + cursor + dx, oy + glyph["top"] + dy,
                                   level, palette[level * scale]))
        cursor += glyph["advance"]
    ink_threshold = ((1 << bits) - 1) / 2
    return TextPixels(text, font_index, origin, cursor, ink_threshold, tuple(points))


def draw_text(canvas, text_pixels: TextPixels) -> None:
    """Paint a TextPixels result onto an id52_zh_proto.Canvas-like object."""
    for x, y, _, color in text_pixels.pixels:
        canvas.set_rgb(x, y, color)


def _read_rgb_png(path: Path):
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("reference image must be a PNG")
    pos, width, height, color_type = 8, 0, 0, 0
    compressed = bytearray()
    while pos < len(data):
        size = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        block = data[pos + 8:pos + 8 + size]
        pos += size + 12
        if kind == b"IHDR":
            width, height, depth, color_type, compression, filtering, interlace = \
                struct.unpack(">IIBBBBB", block)
            if (depth, color_type, compression, filtering, interlace) != (8, 2, 0, 0, 0):
                raise ValueError("expected non-interlaced 8-bit RGB PNG")
        elif kind == b"IDAT":
            compressed.extend(block)
    stride, bpp = width * 3, 3
    raw = zlib.decompress(compressed)
    rows, prev, offset = [], bytearray(stride), 0
    for _ in range(height):
        filt = raw[offset]
        offset += 1
        row = bytearray(raw[offset:offset + stride])
        offset += stride
        for i in range(stride):
            left = row[i - bpp] if i >= bpp else 0
            above = prev[i]
            upper_left = prev[i - bpp] if i >= bpp else 0
            if filt == 1:
                row[i] = (row[i] + left) & 255
            elif filt == 2:
                row[i] = (row[i] + above) & 255
            elif filt == 3:
                row[i] = (row[i] + (left + above) // 2) & 255
            elif filt == 4:
                estimate = left + above - upper_left
                pa, pb, pc = abs(estimate - left), abs(estimate - above), abs(estimate - upper_left)
                predictor = left if pa <= pb and pa <= pc else above if pb <= pc else upper_left
                row[i] = (row[i] + predictor) & 255
            elif filt != 0:
                raise ValueError(f"unsupported PNG filter {filt}")
        rows.append(row)
        prev = row
    return width, height, lambda x, y: tuple(rows[y][x * 3:x * 3 + 3])


def _mask(points, width, height, threshold):
    return {(x, y) for x, y, level, _ in points if level < threshold
            and 0 <= x < width and 0 <= y < height}


def _observed_mask(pixel, box, selected=False):
    x0, y0, x1, y1 = box
    result = set()
    for y in range(y0 + 2, y1 - 2):
        for x in range(x0 + 2, min(x1, 250)):
            r, g, b = pixel(x, y)
            hit = r > 220 and g > 220 and b > 220 if selected else max(r, g, b) < 100
            if hit:
                result.add((x - x0, y - y0))
    return result


def _iou(left, right):
    union = len(left | right)
    return len(left & right) / union if union else 1.0


def _color_fit(c1: bytes, fonts: list[dict], pixel, text_pixels: TextPixels, box):
    x0, y0, x1, y1 = box
    points = [p for p in text_pixels.pixels if x0 <= p[0] < x1 and y0 <= p[1] < y1]
    result = []
    for ramp in range(16):
        # Recover source levels at their coordinates using another palette ramp.
        # Palette index expansion depends only on pixel format, not on the ramp.
        colors = ramp_rgb(c1, ramp)
        scale = 5 if fonts[text_pixels.font]["pixel_format"] == "gray2" else 1
        error = 0
        within8 = 0
        for x, y, level, _ in points:
            actual = pixel(x, y)
            guess = colors[level * scale]
            delta = [abs(actual[i] - guess[i]) for i in range(3)]
            error += sum(delta) / 3
            within8 += max(delta) <= 8
        count = len(points) or 1
        result.append({"ramp": ramp, "mae_rgb": error / count,
                       "within_8": within8 / count, "pixels": len(points)})
    return sorted(result, key=lambda row: (row["mae_rgb"], row["ramp"]))


def inspect_manual(c1: bytes, c4: bytes, screenshot: Path) -> dict:
    """Return mask and palette fit metrics for the official TIME SET screenshot."""
    width, height, pixel = _read_rgb_png(screenshot)
    if (width, height) != PAGE_SIZE:
        raise ValueError(f"expected 320x280 reference, got {width}x{height}")
    fonts = id52_dat.read_fonts(c1, c4)
    cases = [
        ("title", "TIME SET", TITLE_FONT, TITLE_ORIGIN, TITLE_RAMP,
         (0, 0, 250, 40), False),
        ("normal_row", "Date/Time", ROW_FONT, menu_row_origin(c1, 0), NORMAL_RAMP,
         (0, 40, 250, 80), False),
        ("selected_row", "Auto Power OFF", ROW_FONT, menu_row_origin(c1, 3), SELECTED_RAMP,
         (0, 160, 250, 200), True),
    ]
    report = {"screenshot": str(screenshot), "size": [width, height], "items": []}
    for name, text, font_index, origin, ramp, box, selected in cases:
        pixels = glyph_text_pixels(c1, c4, fonts, text, font_index, origin, ramp)
        observed = _observed_mask(pixel, box, selected=selected)
        predicted = _mask(pixels.pixels, width, height, pixels.ink_threshold)
        # Compare masks in crop-relative coordinates.
        x0, y0, x1, y1 = box
        predicted_local = {(x - x0, y - y0) for x, y in predicted
                           if x0 <= x < x1 and y0 <= y < y1}
        report["items"].append({
            "name": name, "text": text, "font": font_index,
            "line_height": fonts[font_index]["line_height"],
            "origin": list(origin), "advance_px": pixels.advance,
            "mask_iou": _iou(predicted_local, observed),
            "palette_fits": _color_fit(c1, fonts, pixel, pixels, box)[:6],
        })

    # Page counter sits inside the 40px header and uses the compact firmware font.
    counter_box = (288, 20, 319, 36)
    counter = glyph_text_pixels(c1, c4, fonts, "1/1", PAGE_COUNTER_FONT,
                                PAGE_COUNTER_ORIGIN, PAGE_COUNTER_RAMP)
    observed = set()
    for y in range(counter_box[1], counter_box[3]):
        for x in range(counter_box[0], counter_box[2]):
            if max(pixel(x, y)) < 100:
                observed.add((x - counter_box[0], y - counter_box[1]))
    predicted = _mask(counter.pixels, width, height, counter.ink_threshold)
    x0, y0, x1, y1 = counter_box
    predicted_local = {(x - x0, y - y0) for x, y in predicted
                       if x0 <= x < x1 and y0 <= y < y1}
    report["page_counter"] = {
        "text": "1/1", "font": PAGE_COUNTER_FONT,
        "line_height": fonts[PAGE_COUNTER_FONT]["line_height"],
        "origin": list(PAGE_COUNTER_ORIGIN), "advance_px": counter.advance,
        "mask_iou_at_font3_origin": _iou(predicted_local, observed),
        "palette_fits": _color_fit(c1, fonts, pixel, counter, counter_box)[:6],
    }
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--component1", type=Path, default=ROOT / "build/127/component1.bin")
    parser.add_argument("--component4", type=Path, default=ROOT / "build/127/component4.bin")
    parser.add_argument("--screenshot", type=Path,
                        default=ROOT / "build/inventory/basic-ui-001.png")
    args = parser.parse_args()
    report = inspect_manual(args.component1.read_bytes(), args.component4.read_bytes(),
                           args.screenshot)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
