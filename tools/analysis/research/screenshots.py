#!/usr/bin/env python3
"""Compare the stock menu renderer with an extracted official manual screen."""

from __future__ import annotations

import argparse
import json
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

from tools.analysis.paths import PREVIEW
from tools._id52 import dat as core
from tools._id52 import preview as proto
from tools._id52.display import stock_scroll

BASE = core.COMPONENT1_BASE
SCREENSHOT = ROOT / "build/inventory/basic-ui-001.png"
REFERENCE = ROOT / "wordlists/time_set_reference.json"
COMPONENTS = PREVIEW / "components"
PATCHED_C4 = PREVIEW / "component4.patched.bin"
DISPLAY_SPEC = ROOT / "wordlists/zh_cn_display.json"
DISPLAY_MAPPING = PREVIEW / "glyphs.json"
MULTIPAGE_SCREENSHOT = ROOT / "build/inventory/ui-002.png"


def read_rgb_png(path: Path) -> tuple[int, int, list[bytes]]:
    return read_rgb_png_bytes(path.read_bytes(), source=str(path))


def read_rgb_png_bytes(data: bytes, *, source: str = "rendered image") -> tuple[int, int, list[bytes]]:
    """Decode non-interlaced 8-bit RGB PNG for both screenshot and render inputs."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"not a PNG: {source}")
    pos = 8
    width = height = color_type = bit_depth = None
    compressed = bytearray()
    while pos < len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        block = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type, compression, filtering, interlace = \
                struct.unpack(">IIBBBBB", block)
            if (bit_depth, color_type, compression, filtering, interlace) != (8, 2, 0, 0, 0):
                raise ValueError("expected non-interlaced 8-bit RGB PNG")
        elif kind == b"IDAT":
            compressed.extend(block)
        elif kind == b"IEND":
            break
    if width is None or height is None:
        raise ValueError("PNG has no IHDR")
    stride, bpp = width * 3, 3
    raw = zlib.decompress(compressed)
    rows, previous, offset = [], bytearray(stride), 0
    for _ in range(height):
        filter_type = raw[offset]
        offset += 1
        row = bytearray(raw[offset:offset + stride])
        offset += stride
        for i in range(stride):
            left = row[i - bpp] if i >= bpp else 0
            above = previous[i]
            upper_left = previous[i - bpp] if i >= bpp else 0
            if filter_type == 1:
                row[i] = (row[i] + left) & 0xFF
            elif filter_type == 2:
                row[i] = (row[i] + above) & 0xFF
            elif filter_type == 3:
                row[i] = (row[i] + (left + above) // 2) & 0xFF
            elif filter_type == 4:
                estimate = left + above - upper_left
                distances = (abs(estimate - left), abs(estimate - above), abs(estimate - upper_left))
                predictor = left if distances[0] <= distances[1] and distances[0] <= distances[2] \
                    else above if distances[1] <= distances[2] else upper_left
                row[i] = (row[i] + predictor) & 0xFF
            elif filter_type != 0:
                raise ValueError(f"unsupported PNG filter {filter_type}")
        rows.append(bytes(row))
        previous = row
    return width, height, rows


def pixel(rows: list[bytes], width: int, x: int, y: int) -> tuple[int, int, int]:
    start = x * 3
    row = rows[y]
    return (row[start], row[start + 1], row[start + 2])


def _rect(box: list[int] | tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Convert the reference's inclusive (x0,y0,x1,y1) box to half-open edges."""
    x0, y0, x1, y1 = box
    return x0, y0, x1 + 1, y1 + 1


def region_metrics(reference: list[bytes], rendered: list[bytes], width: int,
                   rect: tuple[int, int, int, int]) -> dict:
    x0, y0, x1, y1 = rect
    total = mismatch = near_mismatch = abs_delta = 0
    max_delta = max_channel_sum = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            a = pixel(reference, width, x, y)
            b = pixel(rendered, width, x, y)
            deltas = [abs(u - v) for u, v in zip(a, b)]
            max_channel_sum += sum(deltas)
            max_delta = max(max_delta, *deltas)
            total += 1
            if a != b:
                mismatch += 1
                abs_delta += sum(deltas)
                max_delta = max(max_delta, *deltas)
            if max(deltas, default=0) > 1:
                near_mismatch += 1
    report = {
        "rect_xyxy_inclusive": [x0, y0, x1 - 1, y1 - 1],
        "pixels": total,
        "different_pixels": mismatch,
        "exact_coverage": (total - mismatch) / total if total else 1.0,
        "coverage_within_1_rgb": (total - near_mismatch) / total if total else 1.0,
        "mean_abs_channel_delta": max_channel_sum / (total * 3) if total else 0.0,
        "mean_abs_channel_delta_on_differences": abs_delta / (mismatch * 3) if mismatch else 0.0,
        "max_channel_delta": max_delta,
    }
    return report


def pdf_rgb565_export(pixel_rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    """Model PDF-image RGB565 export: clear channel low bits except exact black/white."""
    if pixel_rgb in ((0, 0, 0), (255, 255, 255)):
        return pixel_rgb
    return pixel_rgb[0] & 0xF8, pixel_rgb[1] & 0xFC, pixel_rgb[2] & 0xF8


def pdf_export_rows(rows: list[bytes]) -> list[bytes]:
    return [bytes(channel for x in range(0, len(row), 3)
                  for channel in pdf_rgb565_export((row[x], row[x + 1], row[x + 2])))
            for row in rows]


def _color_coverage(rows: list[bytes], width: int, rect: tuple[int, int, int, int], kind: str) -> float:
    x0, y0, x1, y1 = rect
    total = max(0, x1 - x0) * max(0, y1 - y0)
    count = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            r, g, b = pixel(rows, width, x, y)
            if kind == "blue" and b > r * 1.15 and b > g * 1.05 and b > 70:
                count += 1
            elif kind == "ink" and max(r, g, b) < 100:
                count += 1
            elif kind == "arrow" and 90 < max(r, g, b) < 190:
                count += 1
    return count / total if total else 0.0


def code_values(raw: bytes) -> list[int]:
    codes, index = [], 0
    while index < len(raw):
        value, used = proto.decode_next(raw, index)
        if value is None or used <= 0:
            raise ValueError(f"invalid firmware text at byte {index}: {raw.hex()}")
        codes.append(value)
        index += used
    return codes


def _cstr(data: bytes, offset: int) -> bytes:
    end = data.find(b"\0", offset)
    if end < 0:
        raise ValueError(f"unterminated firmware string at 0x{offset:x}")
    return data[offset:end]


def verify_time_set_source(c1: bytes, reference: dict) -> dict:
    """Ensure screenshot labels and pointer words are real C1 strings."""
    fw = reference["firmware"]
    entries = [("title", fw["title"]), *[(item["key"], item) for item in reference["items"]]]
    checked = []
    for key, item in entries:
        en_offset = int(item["en_file_offset"], 0)
        en = _cstr(c1, en_offset)
        if en.decode("ascii") != item["en"]:
            raise AssertionError(f"{key}: English string differs at 0x{en_offset:x}")
        en_ptr_word = int(item["en_pointer_word"], 0)
        en_target = struct.unpack_from(">I", c1, en_ptr_word)[0] - BASE
        if en_target != en_offset:
            raise AssertionError(f"{key}: English pointer targets 0x{en_target:x}, expected 0x{en_offset:x}")
        jp_offset = int(item["jp_file_offset"], 0)
        jp = _cstr(c1, jp_offset)
        if jp.decode("cp932") != item["jp"]:
            raise AssertionError(f"{key}: Japanese string differs at 0x{jp_offset:x}")
        jp_ptr_word = int(item["jp_pointer_word"], 0)
        jp_target = struct.unpack_from(">I", c1, jp_ptr_word)[0] - BASE
        if jp_target != jp_offset:
            raise AssertionError(f"{key}: Japanese pointer targets 0x{jp_target:x}, expected 0x{jp_offset:x}")
        checked.append({"key": key, "en_offset": f"0x{en_offset:x}",
                        "jp_offset": f"0x{jp_offset:x}",
                        "en_pointer_word": f"0x{en_ptr_word:x}",
                        "jp_pointer_word": f"0x{jp_ptr_word:x}"})
    return {"verified": checked, "zh_is_factory_text": False}


def _renderer():
    try:
        from tools._id52.display.stock_menu import render_stock_menu
    except ImportError as exc:
        raise RuntimeError("内置菜单渲染模块 with render_stock_menu is required") from exc
    return render_stock_menu


def resolve_stock_image(c1: bytes, c4: bytes, role: int) -> dict:
    image_id = struct.unpack_from(">I", c1, proto.UI_ROLE_TABLE + role * 4)[0]
    table_base = proto.IMG_TABLE_LOW if image_id <= 0x25 else proto.IMG_TABLE_HIGH
    table_offset = table_base + image_id * 8
    width, height, pointer = struct.unpack_from(">HHI", c4, table_offset)
    return {"role": f"0x{role:x}", "image_id": image_id,
            "table_offset": table_offset, "bitmap_offset": pointer - proto.RESOURCE_BASE,
            "width": width, "height": height}


def verify_stock_resource_references(c1: bytes, c4: bytes, render_report: dict) -> dict:
    """Resolve every renderer image/palette reference back to stock C1/C4 bytes."""
    stock = render_report.get("stock_resources")
    if not isinstance(stock, dict) or not isinstance(stock.get("layers"), list):
        raise AssertionError("renderer report must include stock_resources.layers")
    roles = set()
    verified_layers = []
    for layer in stock["layers"]:
        role = int(layer["role"], 0) if isinstance(layer["role"], str) else int(layer["role"])
        raw_ref = resolve_stock_image(c1, c4, role)
        image_id = raw_ref["image_id"]
        reported_image_id = layer["image_id"]
        if isinstance(reported_image_id, str):
            reported_image_id = int(reported_image_id, 0)
        if image_id != reported_image_id:
            raise AssertionError(f"role 0x{role:x} image id mismatch: {layer['image_id']} != {image_id}")
        table_offset = raw_ref["table_offset"]
        width, height = raw_ref["width"], raw_ref["height"]
        bitmap_offset = raw_ref["bitmap_offset"]
        reported_table_offset = layer.get("component4_table_offset", layer.get("table_offset"))
        if isinstance(reported_table_offset, str):
            reported_table_offset = int(reported_table_offset, 0)
        if table_offset != reported_table_offset:
            raise AssertionError(f"image {image_id:#x} table offset mismatch")
        reported_bitmap_offset = layer["bitmap_offset"]
        if isinstance(reported_bitmap_offset, str):
            reported_bitmap_offset = int(reported_bitmap_offset, 0)
        if bitmap_offset != reported_bitmap_offset:
            raise AssertionError(f"image {image_id:#x} bitmap pointer mismatch")
        if (width, height) != (layer["width"], layer["height"]):
            raise AssertionError(f"image {image_id:#x} dimensions mismatch")
        roles.add(role)
        verified_layers.append({"role": f"0x{role:x}", "image_id": image_id,
                               "table_offset": f"0x{table_offset:x}",
                               "bitmap_offset": f"0x{bitmap_offset:x}",
                               "size_px": [width, height]})
    required_roles = {0x0B, 0x0C, 0x10, 0x12}
    if not required_roles.issubset(roles):
        raise AssertionError(f"stock UI layer roles missing: {sorted(required_roles - roles)}")
    background = stock.get("background", {})
    if not str(background.get("source", "")).startswith("C1"):
        raise AssertionError("background must come from a stock C1 color table")
    word_index = background.get("word_index")
    word_index = int(word_index, 0) if isinstance(word_index, str) else int(word_index)
    palette_group = background.get("palette_group", stock.get("palette_group", 0))
    palette_group = int(palette_group, 0) if isinstance(palette_group, str) else int(palette_group)
    offset = 0x41790 + palette_group * 0x0BBC + word_index * 2
    reported_offset = background.get("offset")
    if isinstance(reported_offset, str):
        reported_offset = int(reported_offset, 0)
    if offset != reported_offset:
        raise AssertionError("background palette offset does not resolve to C1")
    rgb565 = struct.unpack_from(">H", c1, offset)[0]
    r5, g6, b5 = (rgb565 >> 11) & 0x1F, (rgb565 >> 5) & 0x3F, rgb565 & 0x1F
    rgb = [(r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)]
    if list(background.get("rgb", [])) != rgb:
        raise AssertionError(f"renderer background RGB {background.get('rgb')} != C1 color {rgb}")
    palette_group = background.get("palette_group", stock.get("palette_group", 0))
    palette_group = int(palette_group, 0) if isinstance(palette_group, str) else int(palette_group)

    frame = render_report.get("stock_frame", {})
    frame_rect_checks = []
    frame_rect_values = {}
    for report_key, offset_key in (("outer_rect", "outer_rect_offset"),
                                   ("header_rule_rect", "header_rule_rect_offset")):
        offset = frame.get(offset_key)
        actual = list(struct.unpack_from(">4h", c1, int(offset)))
        if actual != frame.get(report_key):
            raise AssertionError(f"stock frame {report_key} differs from C1 rectangle table")
        frame_rect_checks.append({"name": report_key, "offset": f"0x{int(offset):x}",
                                  "rect": actual})
        frame_rect_values[report_key] = actual
    frame_palette_offset = 0x41790 + palette_group * 0x0BBC + 0x11 * 2
    reported_frame_palette_offset = frame.get("palette_offset")
    if isinstance(reported_frame_palette_offset, str):
        reported_frame_palette_offset = int(reported_frame_palette_offset, 0)
    if reported_frame_palette_offset != frame_palette_offset:
        raise AssertionError("stock frame palette word does not resolve to C1")
    frame_value = struct.unpack_from(">H", c1, frame_palette_offset)[0]
    fr, fg, fb = (frame_value >> 11) & 0x1F, (frame_value >> 5) & 0x3F, frame_value & 0x1F
    frame_rgb = [(fr << 3) | (fr >> 2), (fg << 2) | (fg >> 4), (fb << 3) | (fb >> 2)]
    if frame_rgb != list(frame.get("rgb", [])):
        raise AssertionError(f"stock frame color {frame.get('rgb')} != C1 color {frame_rgb}")
    texture = render_report.get("header_texture_rect", {})
    texture_offset = int(texture.get("offset", -1))
    texture_rect = list(struct.unpack_from(">4h", c1, texture_offset))
    if texture_rect != texture.get("rect"):
        raise AssertionError("header texture bounds do not resolve to the C1 rectangle")

    rect_fills = stock.get("rect_fills", [])
    separators = render_report.get("separators", {})
    separator_offset = separators.get("table_offset")
    if isinstance(separator_offset, str):
        separator_offset = int(separator_offset, 0)
    if separator_offset not in (0x184F8, 0x18520):
        raise AssertionError(f"unknown C1 separator table 0x{separator_offset:x}")
    separator_rects = [list(struct.unpack_from(">4h", c1, separator_offset + i * 8))
                       for i in range(len(separators.get("rects", [])))]
    if separator_rects != separators.get("rects"):
        raise AssertionError("separator rectangle list differs from C1 source bytes")
    verified_fills = []
    separator_index = 0
    for fill in rect_fills:
        name = fill["name"]
        if not str(fill.get("source", "")).startswith("C1"):
            raise AssertionError(f"{name} is not backed by a stock C1 reference")
        word = fill.get("word_index")
        if word is None:
            continue
        word_index = int(word, 0) if isinstance(word, str) else int(word)
        expected_offset = 0x41790 + palette_group * 0x0BBC + word_index * 2
        reported_offset = fill.get("offset")
        if isinstance(reported_offset, str):
            reported_offset = int(reported_offset, 0)
        if expected_offset != reported_offset:
            raise AssertionError(f"{name} palette offset does not resolve to C1")
        if name in ("screen_clear", "outer_frame"):
            if fill["rect"] != frame_rect_values["outer_rect"]:
                raise AssertionError(f"{name} does not use the C1 screen rectangle")
        elif name == "header_rule":
            if fill["rect"] != frame_rect_values["header_rule_rect"]:
                raise AssertionError("header rule does not use the C1 rectangle")
        elif name == "row_fill":
            role = int(fill["role"], 0) if isinstance(fill["role"], str) else int(fill["role"])
            actual_rect = list(struct.unpack_from(">4h", c1, proto.UI_RECT_TABLE + role * 8))
            if actual_rect != fill["rect"]:
                raise AssertionError(f"row fill role 0x{role:x} differs from C1 rectangle table")
        elif name == "separator":
            if fill["rect"] != separator_rects[separator_index]:
                raise AssertionError("separator fill differs from C1 separator rectangle")
            separator_index += 1
        verified_fills.append({"name": name, "word_index": f"0x{word_index:x}",
                               "offset": f"0x{expected_offset:x}", "rect": fill["rect"]})
    if separator_index != len(separator_rects):
        raise AssertionError("not all stock separator fills were reported")
    return {"verified_layers": verified_layers,
            "verified_frame_rectangles": frame_rect_checks,
            "verified_rect_fills": verified_fills,
            "verified_header_texture_rect": {"offset": f"0x{texture_offset:x}",
                                             "rect": texture_rect},
            "c1_color": {"word_index": word_index, "palette_group": palette_group,
                         "value_rgb565": f"0x{rgb565:04x}", "rgb": rgb,
                         "offset": f"0x{offset:x}", "source": background["source"]}}


def _render_time_set(c1: bytes, c4: bytes, fonts: list[dict], reference: dict):
    render_stock_menu = _renderer()
    fw = reference["firmware"]
    title_bytes = _cstr(c1, int(fw["title"]["en_file_offset"], 0))
    rows = []
    for item in reference["items"]:
        label = _cstr(c1, int(item["en_file_offset"], 0)).decode("ascii")
        raw = _cstr(c1, int(item["en_file_offset"], 0))
        rows.append((label, code_values(raw)))
    counter = code_values(reference["screen"]["page_counter"]["text"].encode("ascii"))
    return render_stock_menu(
        c1, c4, fonts, code_values(title_bytes), rows,
        title_font=proto.TITLE_FONT, row_font=proto.ROW_FONT,
        selected=reference["screen"]["selected_row_index_1_based"] - 1,
        page_counter_codes=counter, scroll_state=None,
        reference_name="TIME SET official manual screenshot",
    )


def _render_display_languages(c1: bytes, c4: bytes, fonts: list[dict], spec: dict,
                              mapping: dict[str, int]):
    render_stock_menu = _renderer()
    page = proto.resolve_spec(proto.load_spec(DISPLAY_SPEC), c1)
    output = {}
    for language in ("en", "jp", "zh"):
        def encode_entry(entry, lang=language):
            if lang == "en":
                raw = entry["en_text"].encode("ascii")
                return code_values(raw)
            if lang == "jp":
                raw = entry["jp_bytes"]
                if entry.get("icon_prefix"):
                    raw = raw[entry["icon_prefix"]:]
                return code_values(raw)
            raw, missing = proto.encode_zh(entry["zh"], mapping)
            if missing:
                raise AssertionError(f"unmapped Display text in zh language: {''.join(missing)}")
            return code_values(raw)

        title_codes = encode_entry(page["title"])
        row_codes = [encode_entry(entry) for entry in page["rows"]]
        rows = [(entry[f"{language}_text"] if language != "zh" else entry["zh"], codes)
                for entry, codes in zip(page["rows"], row_codes)]
        counter = code_values(b"1/4")
        png, report = render_stock_menu(
            c1, c4, fonts, title_codes, rows,
            title_font=proto.TITLE_FONT, row_font=proto.ROW_FONT,
            selected=0, page_counter_codes=counter, scroll_state=(1, 4),
            reference_name=f"SET Display actual {language.upper()} strings",
        )
        output[language] = (png, report, {"title": title_codes, "rows": row_codes,
                                          "multi": True})
    return output


def _nontext_diff_counts(images: dict[str, tuple[int, int, list[bytes]]],
                         sequences: dict[str, dict], c1: bytes, c4: bytes,
                         fonts: list[dict]) -> dict:
    names = sorted(images)
    width, height, base = images[names[0]]
    text_pixels = bytearray(width * height)

    def mark_text(codes, font_index: int, origin_x: int, origin_y: int,
                  clip: tuple[int, int, int, int]):
        clip_x0, clip_y0, clip_x1, clip_y1 = clip
        cursor = origin_x
        font = fonts[font_index]
        transparent = (1 << (2 if font["pixel_format"] == "gray2" else 4)) - 1
        for code in codes:
            glyph = core.glyph_of(font, c4, code)
            if glyph is None:
                continue
            if not glyph.get("empty"):
                raster = core.glyph_raster(font, c4, code)
                if raster is None:
                    continue
                for dy, values in enumerate(raster):
                    py = origin_y + glyph["top"] + dy
                    if py < clip_y0 or py >= clip_y1 or py < 0 or py >= height:
                        continue
                    for dx, level in enumerate(values):
                        px = cursor + dx
                        if level < transparent and clip_x0 <= px < clip_x1 and 0 <= px < width:
                            text_pixels[py * width + px] = 1
            cursor += glyph["advance"]

    # Mask opaque glyph pixels so the comparison still includes the selection fill.
    for language in names:
        seq = sequences[language]
        mark_text(seq["title"], proto.TITLE_FONT, proto.TITLE_X, proto.TITLE_Y,
                  (proto.TITLE_X, 0, proto.TITLE_X + proto.PAGE_W - 24, proto.HEADER_H))
        for index, codes in enumerate(seq["rows"]):
            parent_y = proto.ROW_TOP + index * proto.ROW_PITCH
            role = 0x57B if seq.get("multi") else proto.ROW_TEXT_ROLE
            x, y, box_width, box_height = proto.row_text_rect(
                c1, proto.ROW_PARENT_X, parent_y, role)
            mark_text(codes, proto.ROW_FONT, x, y,
                      (x, y, x + box_width, y + box_height))
    comparisons = {}
    for name in names[1:]:
        other = images[name][2]
        mismatch = total = 0
        for y in range(height):
            for x in range(width):
                flat = y * width + x
                if text_pixels[flat]:
                    continue
                total += 1
                if base[y][x * 3:x * 3 + 3] != other[y][x * 3:x * 3 + 3]:
                    mismatch += 1
        comparisons[f"{names[0]}_vs_{name}"] = {
            "nontext_pixels": total,
            "different_pixels": mismatch,
            "exact_coverage": (total - mismatch) / total if total else 1.0,
        }
    return comparisons


def check_menu_screen(screenshot: Path = SCREENSHOT, reference_path: Path = REFERENCE,
                      components: Path = COMPONENTS, *, patched: Path = PATCHED_C4,
                      mapping_path: Path = DISPLAY_MAPPING, multipage: Path = MULTIPAGE_SCREENSHOT) -> dict:
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    source = reference["source"]
    expected_size = tuple(source["image_size_px"])
    ref_w, ref_h, ref_rows = read_rgb_png(screenshot)
    if (ref_w, ref_h) != expected_size:
        raise AssertionError(f"official image is {(ref_w, ref_h)}, expected {expected_size}")
    c1, stock_c4 = core.load_components(components)
    source_report = verify_time_set_source(c1, reference)
    stock_fonts = core.read_fonts(c1, stock_c4)
    time_png, time_layout = _render_time_set(c1, stock_c4, stock_fonts, reference)
    render_w, render_h, render_rows = read_rgb_png_bytes(time_png)
    if (render_w, render_h) != (ref_w, ref_h):
        raise AssertionError(f"renderer returned {render_w}x{render_h}, expected {ref_w}x{ref_h}")

    screen = reference["screen"]
    boxes = {
        "full_screen": (0, 0, ref_w, ref_h),
        "header": _rect(screen["header_rect"]),
        "page_counter": _rect(screen["page_counter"]["rect_approx"]),
        "selection": _rect(screen["selection_rect"]),
        "bottom_background": _rect(screen["bottom_blank_rect"]),
    }
    for index, rect in enumerate(screen["row_rects"], start=1):
        boxes[f"row_{index}"] = _rect(rect)
    arrow_boxes = [_rect(box) for box in screen["right_chevron_rects_approx"]]
    typed_boxes: dict[str, tuple[int, int, int, int] | None] = {**boxes, "arrows_combined": None}
    metrics = {name: region_metrics(ref_rows, render_rows, ref_w, box)
               for name, box in typed_boxes.items() if box is not None}
    arrows = [region_metrics(ref_rows, render_rows, ref_w, box) for box in arrow_boxes]
    metrics["arrows"] = {
        "regions": arrows,
        "pixels": sum(item["pixels"] for item in arrows),
        "different_pixels": sum(item["different_pixels"] for item in arrows),
        "exact_coverage": (sum(item["pixels"] - item["different_pixels"] for item in arrows)
                           / sum(item["pixels"] for item in arrows)),
        "mean_abs_channel_delta": (sum(item["pixels"] * item["mean_abs_channel_delta"]
                                        for item in arrows) / sum(item["pixels"] for item in arrows)),
        "max_channel_delta": max(item["max_channel_delta"] for item in arrows),
        "coverage_within_1_rgb": (sum(item["pixels"] * item["coverage_within_1_rgb"]
                                       for item in arrows) / sum(item["pixels"] for item in arrows)),
        "reference_ink_coverage": [_color_coverage(ref_rows, ref_w, box, "arrow") for box in arrow_boxes],
        "rendered_ink_coverage": [_color_coverage(render_rows, ref_w, box, "arrow") for box in arrow_boxes],
    }
    sel_box = boxes["selection"]
    metrics["selection"]["reference_blue_coverage"] = _color_coverage(ref_rows, ref_w, sel_box, "blue")
    metrics["selection"]["rendered_blue_coverage"] = _color_coverage(render_rows, ref_w, sel_box, "blue")
    counter_box = boxes["page_counter"]
    metrics["page_counter"]["reference_ink_coverage"] = _color_coverage(ref_rows, ref_w, counter_box, "ink")
    metrics["page_counter"]["rendered_ink_coverage"] = _color_coverage(render_rows, ref_w, counter_box, "ink")
    pdf_export_metrics = {
        name: region_metrics(ref_rows, pdf_export_rows(render_rows), ref_w, box)
        for name, box in boxes.items() if box is not None
    }
    pdf_export_metrics["arrows"] = region_metrics(
        ref_rows, pdf_export_rows(render_rows), ref_w,
        (min(box[0] for box in arrow_boxes), min(box[1] for box in arrow_boxes),
         max(box[2] for box in arrow_boxes), max(box[3] for box in arrow_boxes)))

    mapping_doc = json.loads(mapping_path.read_text(encoding="utf-8"))
    patched_c4 = patched.read_bytes()
    patched_fonts = core.read_fonts(c1, patched_c4)
    display_variants = _render_display_languages(
        c1, patched_c4, patched_fonts, json.loads(DISPLAY_SPEC.read_text(encoding="utf-8")),
        {char: int(code, 0) for char, code in mapping_doc["mapping"].items()})
    display_resource_checks = {
        language: verify_stock_resource_references(c1, patched_c4, value[1])
        for language, value in display_variants.items()
    }
    variant_images = {name: read_rgb_png_bytes(value[0])
                      for name, value in display_variants.items()}
    variant_sequences = {name: value[2] for name, value in display_variants.items()}
    cross_language = _nontext_diff_counts(variant_images, variant_sequences, c1,
                                          patched_c4, patched_fonts)
    resource_check = verify_stock_resource_references(c1, stock_c4, time_layout)
    report = {
        "source": {
            "official_manual": source["manual"], "pdf_page": source["pdf_page"],
            "printed_page": source["printed_page"], "screenshot": str(screenshot),
            "size_px": [ref_w, ref_h], "firmware_text_sources": source_report,
        },
        "time_set_full_screen": {
            "different_pixels": metrics["full_screen"]["different_pixels"],
            "exact_coverage": metrics["full_screen"]["exact_coverage"],
            "regions": metrics,
            "pdf_rgb565_export_model": {
                "transformation": "RGB channels low-bit clear (r&248,g&252,b&248), preserving exact black and white",
                "regions": pdf_export_metrics,
                "full_screen_exact_match": pdf_export_metrics["full_screen"]["different_pixels"] == 0,
            },
            "render_layout": time_layout,
            "stock_resource_references": resource_check,
        },
        "display_nontext_cross_language": {
            "languages": sorted(display_variants),
            "comparisons": cross_language,
            "verified_stock_resources": display_resource_checks,
            "same_stock_resource_references": all(
                value[1].get("stock_resources", {}) ==
                display_variants["en"][1].get("stock_resources", {})
                for value in display_variants.values())
                and all(check == display_resource_checks["en"]
                        for check in display_resource_checks.values()),
        },
        "multipage_scrollbar": check_scrollbar_screen(multipage, components),
        "multipage_shared_chrome": check_multipage_shared_chrome(multipage, components),
    }
    errors = validate_report(report)
    report["validation"] = {"status": "fail" if errors else "pass", "errors": errors}
    return report


def check_scrollbar_screen(screenshot: Path = MULTIPAGE_SCREENSHOT,
                           components: Path = COMPONENTS) -> dict:
    """Compare only the verified stock scroll rail against official SET (2/3)."""
    ref_w, ref_h, reference = read_rgb_png(screenshot)
    if (ref_w, ref_h) != (320, 280):
        raise AssertionError(f"SET (2/3) image is {(ref_w, ref_h)}, expected (320, 280)")
    c1, c4 = core.load_components(components)
    canvas = proto.Canvas(ref_w, ref_h, "#ffffff")
    layout = stock_scroll.draw_scrollbar(canvas, c1, c4, (2, 3),
                                         rect_role=stock_scroll.SCROLL_RECT_ROLES["full"])
    rendered_w, rendered_h, rendered = read_rgb_png_bytes(canvas.png())
    if (rendered_w, rendered_h) != (ref_w, ref_h):
        raise AssertionError("scrollbar renderer returned an unexpected canvas size")
    rail = _rect(layout["bounds_inclusive"])
    regions = {
        "rail": region_metrics(reference, rendered, ref_w, rail),
        "outer_border": region_metrics(reference, rendered, ref_w, (319, 40, 320, 280)),
    }
    cap_resources = []
    for layer in layout["layers"]:
        if "rect" in layer:
            regions[layer["name"]] = region_metrics(reference, rendered, ref_w,
                                                      _rect(layer["rect"]))
        elif "xy" in layer:
            x, y = layer["xy"]
            role = int(layer["role"], 0)
            ref = resolve_stock_image(c1, c4, role)
            cap_resources.append(ref)
            image = proto.stock_image(c1, c4, role)
            regions[layer["name"]] = region_metrics(
                reference, rendered, ref_w,
                (x, y, x + image[0], y + image[1]))
    return {
        "source_image": str(screenshot),
        "scroll_state": [2, 3],
        "layout": layout,
        "stock_cap_references": cap_resources,
        "regions": regions,
        "different_pixels": regions["rail"]["different_pixels"],
        "exact_coverage": regions["rail"]["exact_coverage"],
    }


def check_multipage_shared_chrome(screenshot: Path = MULTIPAGE_SCREENSHOT,
                                  components: Path = COMPONENTS) -> dict:
    """Compare shared UI texture/selection/arrows to SET (2/3), excluding text and icons."""
    width, height, reference = read_rgb_png(screenshot)
    c1, c4 = core.load_components(components)
    fonts = core.read_fonts(c1, c4)
    render_stock_menu = _renderer()
    rows = [("", []) for _ in range(6)]
    png, report = render_stock_menu(
        c1, c4, fonts, [], rows, selected=0,
        page_counter_codes=code_values(b"2/3"), scroll_state=(2, 3),
        reference_name="SET (2/3) shared chrome probe; text/icon areas excluded",
    )
    out_w, out_h, rendered = read_rgb_png_bytes(png)
    if (width, height) != (320, 280) or (out_w, out_h) != (width, height):
        raise AssertionError("SET (2/3) shared chrome expects a 320x280 screen")
    regions = {
        # Exclude title and page-counter glyphs, which are different text masks.
        "header_texture": region_metrics(reference, rendered, width, (71, 1, 284, 39)),
        # Exclude row icon, label and arrow so this measures selection texture only.
        "selected_fill": region_metrics(reference, rendered, width, (190, 161, 289, 198)),
    }
    arrows = []
    for index, row in enumerate(report["rows"]):
        x, y = row["arrow"]["xy"]
        role = row["arrow"]["role"]
        image = proto.stock_image(c1, c4, role)
        rect = (x, y, x + image[0], y + image[1])
        result = region_metrics(reference, rendered, width, rect)
        result.update({"row_index": index, "role": f"0x{role:02x}",
                       "renderer_rect_xyxy_inclusive": [rect[0], rect[1], rect[2] - 1, rect[3] - 1]})
        arrows.append(result)
    return {"source_image": str(screenshot), "selected_row_index_0_based": 0,
            "page_counter": "2/3", "regions": regions, "arrows": arrows,
            "layout": report["coordinates"],
            "stock_resource_references": verify_stock_resource_references(c1, c4, report)}


def validate_report(report: dict) -> list[str]:
    """Apply pixel thresholds to the independent baselines and invariants."""
    errors = []
    regions = report["time_set_full_screen"]["regions"]
    pdf_regions = report["time_set_full_screen"]["pdf_rgb565_export_model"]["regions"]
    for name in ("full_screen", "header", "page_counter", "selection",
                 "bottom_background", "arrows", "row_1", "row_2", "row_3", "row_4"):
        if pdf_regions[name]["different_pixels"]:
            errors.append(f"TIME SET {name}: {pdf_regions[name]['different_pixels']} pixels differ after evidenced PDF RGB565 export model")
    if abs(regions["selection"]["reference_blue_coverage"] -
           regions["selection"]["rendered_blue_coverage"]) > 0.02:
        errors.append("TIME SET selected-row blue coverage differs by more than 0.02")
    for index, (reference, rendered) in enumerate(zip(
            regions["arrows"]["reference_ink_coverage"],
            regions["arrows"]["rendered_ink_coverage"]), start=1):
        if abs(reference - rendered) > 0.02:
            errors.append(f"TIME SET arrow {index} ink coverage differs by more than 0.02")
    cross = report["display_nontext_cross_language"]
    if not cross["same_stock_resource_references"]:
        errors.append("Display EN/JP/ZH stock resource references differ")
    for pair, metrics in cross["comparisons"].items():
        if metrics["different_pixels"]:
            errors.append(f"Display non-text {pair} differs at {metrics['different_pixels']} pixels")
    scroll = report["multipage_scrollbar"]
    for name in ("rail", "outer_border", "top_cap", "track", "thumb", "bottom_cap"):
        if scroll["regions"][name]["coverage_within_1_rgb"] < 0.99:
            errors.append(f"SET 2/3 scrollbar {name} differs by more than one RGB value")
    multipage = report["multipage_shared_chrome"]
    for name, region in multipage["regions"].items():
        if region["different_pixels"]:
            errors.append(f"SET 2/3 shared chrome {name} differs at {region['different_pixels']} pixels")
    for arrow in multipage["arrows"]:
        if arrow["different_pixels"]:
            errors.append(f"SET 2/3 arrow row {arrow['row_index'] + 1} differs at {arrow['different_pixels']} pixels")
    return errors


def write_time_set_comparison(screenshot: Path, reference_path: Path,
                              components: Path, output: Path) -> None:
    """Write official screenshot (left) beside the independently rendered screen."""
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    c1, c4 = core.load_components(components)
    fonts = core.read_fonts(c1, c4)
    rendered_png, _ = _render_time_set(c1, c4, fonts, reference)
    width, height, source_rows = read_rgb_png(screenshot)
    rw, rh, rendered_rows = read_rgb_png_bytes(rendered_png)
    if (width, height) != (rw, rh):
        raise ValueError("reference and rendered screen dimensions differ")
    canvas = proto.Canvas(width * 2, height, "#ffffff")
    for y in range(height):
        for x in range(width):
            canvas.set_rgb(x, y, pixel(source_rows, width, x, y))
            canvas.set_rgb(width + x, y, pixel(rendered_rows, width, x, y))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(canvas.png())


def check_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 screenshot check", description=__doc__)
    parser.add_argument("--screenshot", type=Path, default=SCREENSHOT)
    parser.add_argument("--reference", type=Path, default=REFERENCE)
    parser.add_argument("--work-dir", type=Path, default=PREVIEW)
    parser.add_argument("--components", type=Path)
    parser.add_argument("--report", type=Path, help="optional JSON output path")
    parser.add_argument("--comparison-image", type=Path,
                        help="optional PNG with official screenshot left and renderer right")
    args = parser.parse_args(argv)
    args.components = args.components or args.work_dir / "components"
    report = check_menu_screen(args.screenshot, args.reference, args.components,
                               patched=args.work_dir / "component4.patched.bin",
                               mapping_path=args.work_dir / "glyphs.json")
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    print(rendered, end="")
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered, encoding="utf-8")
    if args.comparison_image:
        write_time_set_comparison(args.screenshot, args.reference, args.components,
                                  args.comparison_image)
    return 1 if report["validation"]["status"] != "pass" else 0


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
        glyph = core.glyph_of(font, c4, ord(char))
        if glyph is None:
            return None
        if not glyph.get("empty"):
            raster = core.glyph_raster(font, c4, ord(char))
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


def match_font_main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(prog="id52 screenshot match-font")
    parser.add_argument("--screenshot", type=Path,
                        default=SCREENSHOT)
    parser.add_argument("--component1", type=Path, default=COMPONENTS / "component1.bin")
    parser.add_argument("--component4", type=Path, default=COMPONENTS / "component4.bin")
    args = parser.parse_args(argv)
    width, height, rows = read_rgb_png(args.screenshot)
    if (width, height) != (320, 280):
        raise ValueError(f"expected 320x280 screenshot, got {width}x{height}")
    c1, c4 = args.component1.read_bytes(), args.component4.read_bytes()
    fonts = core.read_fonts(c1, c4)
    for text, box, ink in (
        ("TIME SET", (0, 0, 250, 40), "black"),
        ("Date/Time", (0, 40, 250, 80), "black"),
    ):
        observed = observed_mask(lambda x, y: pixel(rows, width, x, y), box, ink)
        matches = best_match(text, observed, fonts, c4)
        print(f"{text!r}: observed_pixels={len(observed)}")
        for score, font_index, advance, origin in matches[:3]:
            print(f"  font={font_index} advance={advance}px origin={origin} IoU={score:.6f}")
