#!/usr/bin/env python3
"""Compare stock firmware glyph masks with text in an official manual screenshot."""

import argparse
import struct
import zlib
from pathlib import Path

import id52_dat


def read_rgb_png(path):
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("input is not a PNG")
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

    def pixel(x, y):
        return tuple(rows[y][x * 3:x * 3 + 3])

    return width, height, pixel


def observed_mask(pixel, box, ink):
    x0, y0, x1, y1 = box
    points = set()
    for y in range(y0 + 2, y1 - 2):
        for x in range(x0 + 2, min(x1, 250)):
            r, g, b = pixel(x, y)
            if (r > 220 and g > 220 and b > 220) if ink == "white" else (r < 100 and g < 100 and b < 100):
                points.add((x - x0, y - y0))
    return points


def candidates(text, font, c4):
    cursor, result = 0, []
    for char in text:
        glyph = id52_dat.glyph_of(font, c4, ord(char))
        if glyph is None:
            return None
        if not glyph.get("empty"):
            raster = id52_dat.glyph_raster(font, c4, ord(char))
            result.append((cursor, glyph, raster))
        cursor += glyph["advance"]
    return result, cursor


def best_match(text, observed, fonts, c4):
    matches = []
    for font in fonts:
        decoded = candidates(text, font, c4)
        if decoded is None:
            continue
        glyphs, advance = decoded
        max_level = (1 << (4 if font["pixel_format"] == "gray4" else 2)) - 1
        best = (0.0, None)
        for origin_x in range(0, 20):
            for origin_y in range(-2, 10):
                rendered = set()
                for cursor, glyph, raster in glyphs:
                    for dy, row in enumerate(raster):
                        for dx, level in enumerate(row):
                            if level < max_level / 2:
                                point = (origin_x + cursor + dx,
                                         origin_y + glyph["top"] + dy)
                                if 0 <= point[0] < 250 and 0 <= point[1] < 40:
                                    rendered.add(point)
                union = len(rendered | observed)
                score = len(rendered & observed) / union if union else 0
                if score > best[0]:
                    best = (score, (origin_x, origin_y))
        matches.append((best[0], font["index"], advance, best[1]))
    return sorted(matches, reverse=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", type=Path,
                        default=Path("build/inventory/basic-ui-001.png"))
    parser.add_argument("--component1", type=Path, default=Path("build/127/component1.bin"))
    parser.add_argument("--component4", type=Path, default=Path("build/127/component4.bin"))
    args = parser.parse_args()
    width, height, pixel = read_rgb_png(args.screenshot)
    if (width, height) != (320, 280):
        raise ValueError(f"expected 320x280 screenshot, got {width}x{height}")
    c1, c4 = args.component1.read_bytes(), args.component4.read_bytes()
    fonts = id52_dat.read_fonts(c1, c4)
    for text, box, ink in (
        ("TIME SET", (0, 0, 250, 40), "black"),
        ("Date/Time", (0, 40, 250, 80), "black"),
    ):
        observed = observed_mask(pixel, box, ink)
        matches = best_match(text, observed, fonts, c4)
        print(f"{text!r}: observed_pixels={len(observed)}")
        for score, font_index, advance, origin in matches[:3]:
            print(f"  font={font_index} advance={advance}px origin={origin} IoU={score:.6f}")


if __name__ == "__main__":
    main()
