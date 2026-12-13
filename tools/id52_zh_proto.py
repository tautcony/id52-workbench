#!/usr/bin/env python3
"""ID-52 简体中文菜单离线原型：SET > Display 单页链路验证。

链路：菜单项 -> 语言分支 -> 字符编码 -> 字形索引/字库 -> 绘制与裁切

本脚本只做离线验证，不刷机、不修改原厂 52E127.dat；verify-only 的 .dat 仅用于容器回读校验。
解包/装包仍由 tools/id52_unpack.py 与 tools/id52_pack.py 负责。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import id52_dat as core  # noqa: E402  同目录的容器/字库基础实现

# ------------------------------------------------------------------ 常量
BASE = 0xFFE00000                     # component1 映射基址
RESOURCE_BASE = 0x05000000            # component4 指针基址
FONT_DIRECTORY = core.FONT_DIRECTORY  # 0x4D010
GLYPH_RECORD = core.GLYPH_RECORD      # >BBBBI
GLYPH_PIXELS = (0x33F8F8, 0xCCD294)   # 原厂字模像素区（已排满，无空洞）
GLYPH_ALLOC = 0xD3808C                # IMAGE_TABLE.stop，紧跟图片表后的 0xFF 空洞
USER_AREA = 0xE040                    # JIS 外字区起点，也是字体记录里的第三段区间

# 固件 UI 列表的宽度预算（docs/reverse-engineering/ui04-localization.md）
PAGE_W, PAGE_H = 320, 280
ICON_GUTTER = 36
CHEVRON_W = 12
MARGIN = 16
TEXT_X = MARGIN + ICON_GUTTER          # 52：左 16 px 边距 + 36 px 图标位
TEXT_BUDGET = PAGE_W - TEXT_X - CHEVRON_W - MARGIN   # 240 px（与 ui04 文档的记录值一致）
ROW_TOP, ROW_PITCH, ROW_H = 48, 34, 30
HEADER_H = 40

PALETTE_BASE = 0x41790 + 0x6A        # component1 调色板表（每条 ramp 16 个 RGB565）
UI_ROLE_TABLE = 0x41790 + 0x4CC      # component1 UI 图像角色 -> 图像 ID 表
UI_RECT_TABLE = 0x159A8              # component1 UI 布局坐标表（0xFFE159A8）
IMG_TABLE_LOW = 0x3BA8               # component4 图像表 0（id <= 0x25）
IMG_TABLE_HIGH = 0xD3676C - 0x130    # component4 图像表 1（0x26 <= id <= 0x349）

# Ghidra 反汇编锚点（1.27，component1 映射地址）
ANCHORS = {
    "lead_byte_test": 0xFFE98051,
    "character_decoder": 0xFFF10F3A,
    "glyph_lookup": 0xFFF120A8,
    "measurement": 0xFFF122A3,
    "pixel_writer_4bpp": 0xFFF11063,
}


# ------------------------------------------------------------------ 固件行为模型
def is_lead_byte(byte: int) -> bool:
    """0xffe98051 判定：0x81..0x9F 或 0xE0..0xEF 为双字节前导。"""
    return 0x81 <= byte <= 0x9F or 0xE0 <= byte < 0xF0


def decode_next(buffer: bytes, index: int, mode: int = 1) -> tuple[int | None, int]:
    """0xfff10f3a 字符解码。返回 (码值, 消耗字节数)。

    mode != 0 为直通分支（日文/俄文显示分支走的路径）：双字节不做任何区间校验，
    直接 (lead << 8) | trail。mode == 0 会把双字节统一折成 0x81AC，并对单字节
    做 A1..DF -> 5F、5C -> A0 的映射。
    """
    if index >= len(buffer):
        return None, 0
    byte = buffer[index]
    if not is_lead_byte(byte):
        value = byte
        if mode == 0 and 0xA1 <= byte <= 0xDF:
            value = 0x5F
        elif mode == 0 and byte == 0x5C:
            value = 0xA0
        return value, 1
    if index + 1 >= len(buffer):
        return None, 0                      # 结尾孤立的前导字节：解码器返回 0 字节
    if mode == 0:
        return 0x81AC, 2
    return (byte << 8) | buffer[index + 1], 2


def descriptor(font: dict, c4: bytes, code: int):
    """0xfff120a8 字形描述符查表：返回 (width, top, bottom, height, pointer)。"""
    for lo, hi, start in font["groups"]:
        if lo <= code <= hi:
            return GLYPH_RECORD.unpack_from(c4, start + (code - lo) * GLYPH_RECORD.size)
    return None


def zh_descriptor_pointer(font: dict, c4: bytes, code: int) -> int:
    """该码位的字形指针；无该区间时返回 0。"""
    desc = descriptor(font, c4, code)
    return desc[4] if desc else 0


def run_text(buffer: bytes, font: dict, c4: bytes, mode: int = 1) -> dict:
    """0xfff122a3 测量循环：逐字符查表累加描述符首字节（宽度）。

    缺字形时查表返回 0，该字符贡献 0 宽度——不占位、不报错、不留白。
    """
    events, index, advance = [], 0, 0
    while index < len(buffer):
        code, used = decode_next(buffer, index, mode)
        if used == 0:
            break
        desc = descriptor(font, c4, code) if code is not None else None
        width = desc[0] if desc else 0
        events.append({
            "index": index,
            "bytes": buffer[index:index + used].hex(),
            "code": None if code is None else f"0x{code:04x}",
            "width_px": width,
            "has_glyph": bool(desc and desc[4]),
        })
        advance += width
        index += used
    return {"advance_px": advance, "events": events, "consumed": index}


# ------------------------------------------------------------------ 页面规格
@dataclass
class Row:
    key: str
    zh: str
    synthetic: bool = False
    en: str = ""
    jp_ptr_word: int = 0
    en_offset: int = 0
    jp_offset: int = 0


def read_cstr(data: bytes, offset: int, limit: int = 64) -> bytes:
    end = data.find(b"\0", offset, offset + limit)
    if end < 0:
        raise ValueError(f"未以 NUL 结尾的字符串：0x{offset:x}")
    return data[offset:end]


def page_items(page: dict) -> list[dict]:
    """收集标题、列表入口、实际条目与混排测试行。"""
    return [page["title"], *([page["list_item"]] if page.get("list_item") else []),
            *page["rows"], *page.get("synthetic", [])]


def load_spec(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    entries = [spec["title"], *spec["rows"]]
    if "list_item" in spec:
        entries.append(spec["list_item"])
    for entry in entries:
        for key in ("en_ptr_word", "jp_ptr_word"):
            if key in entry and isinstance(entry[key], str):
                entry[key] = int(entry[key], 0)
    return spec


def strip_icon_prefix(raw: bytes) -> tuple[bytes, int]:
    """SET 列表项前有一个 1 字节图标索引（0x01..0x1f），翻译时不得改写。"""
    if raw and 1 <= raw[0] < 0x20:
        return raw[1:], 1
    return raw, 0


def _resolve_entry(entry: dict, c1: bytes) -> dict:
    item = dict(entry)
    en_word = entry["jp_ptr_word"] - 0x0C
    en_ptr = struct.unpack_from(">I", c1, en_word)[0] - BASE
    jp_ptr = struct.unpack_from(">I", c1, entry["jp_ptr_word"])[0] - BASE
    item.update({"en_ptr_word": en_word, "en_offset": en_ptr, "jp_offset": jp_ptr})
    jp_raw = read_cstr(c1, jp_ptr)
    en_raw = read_cstr(c1, en_ptr)
    en_label, en_prefix = strip_icon_prefix(en_raw)
    jp_label, jp_prefix = strip_icon_prefix(jp_raw)
    if en_prefix != jp_prefix:
        raise ValueError(f"{entry.get('key', 'title')}: 英文/日文图标前缀不一致")
    if entry["en"].encode("ascii") != en_label:
        raise ValueError(f"{entry.get('key', 'title')}: 英文标签不符，"
                         f"期望 {entry['en']!r} 实际 {en_label!r}")
    try:
        jp_text = jp_label.decode("shift_jis")
    except UnicodeDecodeError:
        jp_text = None
    item.update({"en_text": en_label.decode("ascii"), "jp_text": jp_text,
                 "icon_prefix": jp_prefix, "jp_bytes": jp_raw, "en_bytes": en_raw})
    # 可替换区间：去掉图标前缀后的“文本 + NUL”
    item["slot_offset"] = jp_ptr + jp_prefix
    item["slot_size"] = len(jp_label) + 1
    return item


def resolve_spec(spec: dict, c1: bytes) -> dict:
    """把规格里的指针字偏移解析成 component1 文件偏移与原始字节，并校验标签。"""
    resolved = {"page": spec["page"], "title": _resolve_entry(spec["title"], c1),
                "rows": [_resolve_entry(entry, c1) for entry in spec["rows"]
                         if entry.get("jp_ptr_word")],
                "synthetic": [dict(entry) for entry in spec["rows"]
                              if not entry.get("jp_ptr_word")]}
    resolved["list_item"] = (_resolve_entry(spec["list_item"], c1)
                             if "list_item" in spec else None)
    return resolved


# ------------------------------------------------------------------ 编码
def is_hanzi(char: str) -> bool:
    """中文词表里的汉字；标点、拉丁字母与数字仍走原有编码。"""
    codepoint = ord(char)
    return (0x3400 <= codepoint <= 0x4DBF or 0x4E00 <= codepoint <= 0x9FFF
            or 0xF900 <= codepoint <= 0xFAFF or 0x20000 <= codepoint <= 0x2FA1F)


def wordlist_hanzi(page: dict) -> list[str]:
    return sorted({ch for entry in page_items(page) for ch in entry["zh"] if is_hanzi(ch)})


def encode_zh(text: str, mapping: dict[str, int]) -> tuple[bytes, list[str]]:
    """按映射把中文编码成固件可解码的字节流；返回 (字节, 无法编码的字符)。"""
    out, missing = bytearray(), []
    for char in text:
        if char in mapping:
            code = mapping[char]
            out += bytes((code >> 8, code & 0xFF))
            continue
        if is_hanzi(char):
            missing.append(char)
            continue
        try:
            out += char.encode("shift_jis")
        except UnicodeEncodeError:
            missing.append(char)
    return bytes(out), missing


def decode_text(buffer: bytes, mapping: dict[str, int] | None = None) -> str:
    """按固件路径把字节流还原成文本：私有码位用映射反查，其余按 SJIS 逐字符解码。"""
    reverse = {code: char for char, code in (mapping or {}).items()}
    out, index = [], 0
    while index < len(buffer):
        code, used = decode_next(buffer, index)
        if used == 0:
            break
        if code in reverse:
            out.append(reverse[code])
        else:
            try:
                out.append(buffer[index:index + used].decode("shift_jis"))
            except UnicodeDecodeError:
                out.append("\ufffd")
        index += used
    return "".join(out)


def encode_stock(text: str, mapping: dict | None = None) -> tuple[bytes, list[str]]:
    """不注入字形时的最佳努力：SJIS 能编的保留，编不了的直接丢弃。"""
    out, dropped = bytearray(), []
    for char in text:
        try:
            out += char.encode("shift_jis")
        except UnicodeEncodeError:
            dropped.append(char)
    return bytes(out), dropped


# ------------------------------------------------------------------ 画布 / PNG
class Canvas:
    def __init__(self, width: int, height: int, background: str):
        self.width, self.height = width, height
        self.pixels = bytearray(bytes.fromhex(background[1:]) * (width * height))

    def fill(self, left: int, top: int, width: int, height: int, color: str):
        row = bytes.fromhex(color[1:]) * max(0, width)
        for y in range(max(0, top), min(self.height, top + height)):
            start = (y * self.width + left) * 3
            self.pixels[start:start + len(row)] = row

    def set_rgb(self, x: int, y: int, rgb: tuple[int, int, int]):
        if 0 <= x < self.width and 0 <= y < self.height:
            start = (y * self.width + x) * 3
            self.pixels[start:start + 3] = bytes(rgb)

    def blend(self, x: int, y: int, ink: str, base: str, alpha: int):
        if not (0 <= x < self.width and 0 <= y < self.height) or alpha <= 0:
            return
        start = (y * self.width + x) * 3
        fg, bg = bytes.fromhex(ink[1:]), bytes.fromhex(base[1:])
        self.pixels[start:start + 3] = bytes(
            (f * alpha + b * (15 - alpha)) // 15 for f, b in zip(fg, bg))

    def png(self) -> bytes:
        stride = self.width * 3
        raw = b"".join(b"\x00" + bytes(self.pixels[y * stride:(y + 1) * stride])
                       for y in range(self.height))

        def chunk(tag: bytes, payload: bytes) -> bytes:
            return (struct.pack(">I", len(payload)) + tag + payload
                    + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def rgb565_to_rgb888(value: int) -> tuple[int, int, int]:
    return (
        ((value >> 11) & 0x1F) * 255 // 31,
        ((value >> 5) & 0x3F) * 255 // 63,
        (value & 0x1F) * 255 // 31,
    )


def stock_palette(c1: bytes, ramp: int) -> list[tuple[int, int, int]]:
    """读取 component1 原厂 16 级 RGB565 调色板 ramp。"""
    vals = struct.unpack_from(">16H", c1, PALETTE_BASE + ramp * 32)
    return [rgb565_to_rgb888(v) for v in vals]


def stock_image(c1: bytes, c4: bytes, role: int) -> tuple[int, int, bytes]:
    """按 component1 角色表从 component4 读取原厂 RGB565 位图 (width, height, raw)。"""
    img_id = struct.unpack_from(">I", c1, UI_ROLE_TABLE + role * 4)[0]
    table_off = (IMG_TABLE_LOW if img_id <= 0x25 else IMG_TABLE_HIGH) + img_id * 8
    width, height, ptr = struct.unpack_from(">HHI", c4, table_off)
    offset = ptr - RESOURCE_BASE
    return width, height, c4[offset:offset + width * height * 2]


def blit_stock_image(canvas: Canvas, image: tuple[int, int, bytes],
                     dx: int, dy: int, tile_w: int | None = None,
                     clip_h: int | None = None):
    """把原厂 RGB565 位图贴到画布；1px 宽的条带可水平平铺。"""
    width, height, raw = image
    draw_w = tile_w if tile_w is not None else width
    draw_h = min(height, clip_h) if clip_h is not None else height
    for y in range(draw_h):
        for x in range(draw_w):
            sx = 0 if width == 1 else x
            val = struct.unpack_from(">H", raw, (y * width + sx) * 2)[0]
            canvas.set_rgb(dx + x, dy + y, rgb565_to_rgb888(val))


def draw_run(canvas: Canvas, c4: bytes, font: dict, codes: list[int], x: int, y: int,
             budget: int, bottom: int,
             palette: list[tuple[int, int, int]] | None = None,
             ink: str = "#000000", base: str = "#ffffff") -> dict:
    """按固件路径逐字形贴图，水平裁到 budget、垂直裁到 bottom。"""
    drawn, clipped_px, cursor = [], 0, x
    for code in codes:
        desc = descriptor(font, c4, code)
        if not desc:
            drawn.append({"code": f"0x{code:04x}", "width_px": 0, "painted": False})
            continue
        width, top, _, height, pointer = desc
        if not pointer:                        # 空槽仍占描述符首字节的宽度（空格即此类）
            drawn.append({"code": f"0x{code:04x}", "width_px": width, "painted": False})
            cursor += width
            continue
        rows = core.glyph_raster(font, c4, code)
        painted = 0
        for row_index, values in enumerate(rows):
            py = y + top + row_index
            if py >= bottom:
                break
            for col, level in enumerate(values):
                px = cursor + col
                if px - x >= budget:
                    clipped_px += 1
                    continue
                level4 = level * 5 if font["pixel_format"] == "gray2" else level
                if palette is not None:
                    if level4 == 15:
                        continue
                    canvas.set_rgb(px, py, palette[level4])
                else:
                    canvas.blend(px, py, ink, base, 15 - level4)
                painted += 1
        drawn.append({"code": f"0x{code:04x}", "width_px": width, "painted": bool(painted)})
        cursor += width
    return {"glyphs": drawn, "advance_px": cursor - x, "clipped_px": clipped_px}


def render_page(c1: bytes, c4: bytes, fonts: list[dict], title_font: int, row_font: int,
                title_codes: list[int], rows: list[tuple[str, list[int]]],
                selected: int = 0) -> tuple[bytes, dict]:
    normal_pal = stock_palette(c1, 0x0A)
    selected_pal = stock_palette(c1, 0x0C)
    divider_rgb = stock_palette(c1, 0x03)[15]
    bg_hex = "#{:02x}{:02x}{:02x}".format(*normal_pal[15])
    div_hex = "#{:02x}{:02x}{:02x}".format(*divider_rgb)

    sel_bar = stock_image(c1, c4, 0x08)        # 原厂选中行蓝渐变条 (1x36)
    chev_norm = stock_image(c1, c4, 0x0B)      # 原厂普通态右箭头 (12x34)
    chev_sel = stock_image(c1, c4, 0x0C)       # 原厂选中态右箭头 (12x34)
    chev_dx, chev_dy = struct.unpack_from(">2h", c1, UI_RECT_TABLE + 0x580 * 8)
    row_text_x, _, row_text_right, _ = struct.unpack_from(">4h", c1, UI_RECT_TABLE + 0x579 * 8)
    row_budget = row_text_right - row_text_x + 1

    canvas = Canvas(PAGE_W, PAGE_H, bg_hex)
    canvas.fill(0, HEADER_H - 1, PAGE_W, 1, div_hex)
    title = draw_run(canvas, c4, fonts[title_font], title_codes, 12,
                     (HEADER_H - fonts[title_font]["line_height"]) // 2 - 2,
                     PAGE_W - 24, HEADER_H, palette=normal_pal)

    report_rows = []
    for index, (_, codes) in enumerate(rows):
        top = ROW_TOP + index * ROW_PITCH
        is_selected = index == selected
        if is_selected:
            blit_stock_image(canvas, sel_bar, 0, top + chev_dy, tile_w=PAGE_W, clip_h=ROW_PITCH)
            blit_stock_image(canvas, chev_sel, chev_dx, top + chev_dy)
            pal = selected_pal
        else:
            blit_stock_image(canvas, chev_norm, chev_dx, top + chev_dy)
            pal = normal_pal
        y = top + max(0, (ROW_H - fonts[row_font]["line_height"]) // 2)
        report_rows.append(draw_run(canvas, c4, fonts[row_font], codes, row_text_x, y,
                                    row_budget, top + ROW_H, palette=pal))
    return canvas.png(), {"title": title, "rows": report_rows}


# ------------------------------------------------------------------ 字形注入
def rasterize(char: str, font_path: str, width: int, height: int, oversample: int = 8,
              fill: float = 0.98, contrast: tuple[float, float] = (0.30, 0.52),
              pixel_format: str = "gray4") -> dict:
    """把字符栅格化成固件 2bpp 或 4bpp 点阵，高位优先，0=墨、满量程=底。

    以“国”的墨迹框作为对齐基准：Noto CJK 的 ascent+descent 远大于表意字面框，
    直接按行高度裁会整体缩小约 25%。先把“国”缩放到恰好等于单元格，再用同一
    变换排其他字，才能与固件字形的字面大小、基线一致。
      fill     —— 微调字面填充率；
      contrast —— 抬高对比度，压掉中间灰，逼近原厂二进制的观感。
    """
    from PIL import Image, ImageDraw, ImageFont

    chosen, best = 12, None
    for size in range(10, 30):
        box = ImageFont.truetype(font_path, size).getbbox("国")
        delta = abs((box[3] - box[1]) - height)
        if best is None or delta < best:
            chosen, best = size, delta
    size = chosen * oversample
    font = ImageFont.truetype(font_path, size)
    ref = font.getbbox("国")
    pad = abs(ref[0]) + abs(ref[1]) + 8
    canvas = Image.new("L", (ref[2] - ref[0] + 2 * pad, ref[3] - ref[1] + 2 * pad), 0)
    ImageDraw.Draw(canvas).text((pad - ref[0], pad - ref[1]), char, font=font,
                                fill=255, anchor="la")
    ink_w, ink_h = ref[2] - ref[0], ref[3] - ref[1]
    crop_w, crop_h = ink_w / fill, ink_h / fill
    left = pad + (ink_w - crop_w) / 2
    top = pad + (ink_h - crop_h) / 2
    image = canvas.crop((left, top, left + crop_w, top + crop_h)).resize(
        (width, height), Image.LANCZOS)

    if pixel_format not in ("gray2", "gray4"):
        raise ValueError(f"不支持的字形像素格式: {pixel_format}")
    bits = 2 if pixel_format == "gray2" else 4
    levels = (1 << bits) - 1
    low, span = contrast
    values = []
    for y in range(height):
        for x in range(width):
            alpha = min(1.0, max(0.0, (image.getpixel((x, y)) / 255 - low) / span))
            values.append(levels - min(levels, max(0, round(alpha * levels))))
    rows = [values[y * width:(y + 1) * width] for y in range(height)]
    packed = bytearray()
    per_byte = 8 // bits
    for row in rows:
        for x in range(0, width, per_byte):
            byte = 0
            for slot in range(per_byte):
                pixel = row[x + slot] if x + slot < width else levels
                byte |= pixel << (8 - bits * (slot + 1))
            packed.append(byte)
    ink = sum(1 for level in values if level < 8)
    return {"bitmap": bytes(packed), "ink_px": ink, "source_size_px": chosen,
            "rows": rows, "pixel_format": pixel_format}


def reference_metrics(font: dict, c4: bytes) -> tuple[int, int, int]:
    """取同字体里现成汉字的 (width, top, height)，作为注入字形的单元格。"""
    heights = {}
    for char in "日設背光":
        code = core.encode_sjis(char)
        if code is None:
            continue
        desc = descriptor(font, c4, code)
        if not desc or not desc[4]:
            continue
        widths, top, bottom, height = desc[0], desc[1], desc[2], desc[3]
        heights[(widths, top, height)] = heights.get((widths, top, height), 0) + 1
    if not heights:
        raise ValueError("字体中找不到可用于对齐的参考汉字")
    return max(heights.items(), key=lambda kv: kv[1])[0]


def free_slots(font: dict, c4: bytes, limit: int | None = 64) -> list[int]:
    """筛选非标准尾字节的候选空槽。仍需逐条验证菜单控制码和输入冲突。"""
    for lo, hi, start in font["groups"]:
        if lo == USER_AREA:
            slots = []
            for index in range(hi - lo + 1):
                code = lo + index
                trail = code & 0xFF
                if 0x40 <= trail <= 0xFC:
                    continue
                if trail in (0x00, 0x0A, 0x0D, 0xFF):
                    continue
                width, top, bottom, height, pointer = GLYPH_RECORD.unpack_from(
                    c4, start + index * 8)
                if pointer == 0 and width == 0 and height == 0:
                    slots.append(code)
            return slots if limit is None else slots[:limit]
    raise ValueError("字体中找不到 0xE040 外字区")


def inject(chars: list[str], fonts: list[dict], c4: bytes, font_path: str,
           existing_mapping: dict[str, int] | None = None) -> tuple[bytes, dict]:
    """把字符写入各字体的空槽与空闲像素区。返回 (patched c4, 记录)。"""
    patched = bytearray(c4)
    candidates = [set(free_slots(font, c4, limit=None)) for font in fonts]
    shared = sorted(set.intersection(*candidates))
    # 复用已分配的码位。新增码位避开控制字节，也不复用旧词表暂时未用的码。
    previous = existing_mapping or {}
    reserved = set(previous.values())
    if len(reserved) != len(previous):
        raise ValueError("已有映射含重复码位")
    unavailable = sorted(reserved.difference(shared))
    if unavailable:
        raise ValueError("已有码位不在所有目标字体的空槽交集中: " +
                         ", ".join(f"0x{code:04x}" for code in unavailable))
    available = [code for code in shared if (code & 0xff) >= 0x20 and code not in reserved]
    new_chars = [char for char in chars if char not in previous]
    if len(available) < len(new_chars):
        raise ValueError(f"共用空槽不足：需新增 {len(new_chars)} 字，可用 {len(available)} 个")
    mapping = {char: previous[char] for char in chars if char in previous}
    mapping.update(zip(new_chars, available))

    if patched[GLYPH_ALLOC:GLYPH_ALLOC + 4096] != b"\xff" * 4096:
        raise ValueError(f"注入区 0x{GLYPH_ALLOC:x} 不是已擦除的 0xFF 空间")

    cursor = GLYPH_ALLOC
    allocation_end = 0xEFFFF0  # Bank 1 marker sector is reserved.
    records, total = {}, 0
    for font in fonts:
        width, top, height = reference_metrics(font, c4)
        for char in chars:
            pixel_format = font["pixel_format"]
            raster = rasterize(char, font_path, width, height, pixel_format=pixel_format)
            start = cursor + (4 - cursor % 4) % 4          # 4 字节对齐
            expected_bytes = ((width * (2 if pixel_format == "gray2" else 4) + 7) // 8) * height
            if len(raster["bitmap"]) != expected_bytes:
                raise ValueError(f"{char} font {font['index']}: 点阵长度不符")
            if start < GLYPH_ALLOC or start + len(raster["bitmap"]) > allocation_end:
                raise ValueError(f"{char} font {font['index']}: 点阵超出 Bank 1 分配区")
            patched[start:start + len(raster["bitmap"])] = raster["bitmap"]
            desc = GLYPH_RECORD.pack(
                width, top, font["line_height"] - top - height, height,
                RESOURCE_BASE + start)
            slot = mapping[char]
            descriptor_offset = None
            for lo, hi, group_start in font["groups"]:
                if lo <= slot <= hi:
                    offset = group_start + (slot - lo) * GLYPH_RECORD.size
                    if offset < 0 or offset + GLYPH_RECORD.size > GLYPH_ALLOC:
                        raise ValueError(f"{char} font {font['index']}: 描述符超出字库目录")
                    if bytes(patched[offset:offset + GLYPH_RECORD.size]) != b"\0" * GLYPH_RECORD.size:
                        raise ValueError(f"{char} font {font['index']}: 空描述符槽已被占用")
                    patched[offset:offset + GLYPH_RECORD.size] = desc
                    descriptor_offset = offset
                    break
            if descriptor_offset is None:
                raise ValueError(f"{char} font {font['index']}: 共用码位不在字体目录内")
            records.setdefault(char, {})[font["index"]] = {
                "slot": f"0x{slot:04x}", "descriptor_offset": descriptor_offset,
                "bitmap_offset": start, "bitmap_bytes": len(raster["bitmap"]),
                "width": width, "top": top, "height": height,
                "source_size_px": raster["source_size_px"], "ink_px": raster["ink_px"],
            }
            if pixel_format != "gray4":
                records[char][font["index"]]["pixel_format"] = pixel_format
            total += len(raster["bitmap"])
            cursor = start + len(raster["bitmap"])
    result = {"mapping": {c: f"0x{v:04x}" for c, v in mapping.items()},
              "bytes_added": total, "alloc_base": GLYPH_ALLOC, "records": records}
    if any(font["pixel_format"] == "gray2" for font in fonts):
        result.update({"alloc_end": cursor, "slot_intersection_count": len(shared)})
    return bytes(patched), result


# ------------------------------------------------------------------ 命令
def cmd_analyze(args) -> int:
    c1, c4 = core.load_components(Path(args.components))
    spec = load_spec(Path(args.spec))
    page = resolve_spec(spec, c1)
    fonts = core.read_fonts(c1, c4)
    chars = wordlist_hanzi(page)
    report = {"page": page["page"], "glyph_policy": "NotoSansSC for every Hanzi",
              "characters": []}
    for char in chars:
        item = {"char": char, "codepoint": f"U+{ord(char):04X}"}
        try:
            raw = char.encode("shift_jis")
            item["shift_jis"] = raw.hex()
            item["firmware_code"] = f"0x{int.from_bytes(raw, 'big'):04x}"
            item["shift_jis_encodable"] = True
        except UnicodeEncodeError:
            item["shift_jis"] = None
            item["firmware_code"] = None
            item["shift_jis_encodable"] = False
        item["lead_byte_accepted"] = (None if not item["shift_jis_encodable"]
                                      or len(item["shift_jis"]) != 4
                                      else is_lead_byte(int(item["shift_jis"][:2], 16)))
        item["glyphs"] = {}
        for index in (3, 4, 6, 7):
            code = core.encode_sjis(char)
            found = code is not None and core.glyph_of(fonts[index], c4, code) is not None \
                and not core.glyph_of(fonts[index], c4, code)["empty"]
            item["glyphs"][str(index)] = bool(found)
        item["status"] = "unified-font-required"
        report["characters"].append(item)
    counts = {}
    for item in report["characters"]:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    report["summary"] = counts
    report["required_three"] = {ch: next(i for i in report["characters"] if i["char"] == ch)
                                for ch in args.require}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "analysis.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
    print(f"{'字符':<4}{'码位':<9}{'SJIS':<8}{'前导可接受':<10}{'f3':<4}{'f4':<4}{'f6':<4}{'f7':<4}状态")
    for item in report["characters"]:
        print(f"{item['char']:<4}{item['codepoint']:<9}{str(item['shift_jis']):<8}"
              f"{str(item['lead_byte_accepted']):<10}"
              + "".join(f"{'是' if item['glyphs'][str(i)] else '否':<4}" for i in (3, 4, 6, 7))
              + item["status"])
    print("汇总:", counts)
    return 0


def cmd_baseline(args) -> int:
    c1, c4 = core.load_components(Path(args.components))
    spec = load_spec(Path(args.spec))
    page = resolve_spec(spec, c1)
    fonts = core.read_fonts(c1, c4)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    result = {"page": page["page"], "variants": {}}
    for variant, text_key in (("en", "en_text"), ("jp", "jp_text")):
        def codes_of(text, font):
            buffer, dropped = bytearray(), []
            if not text:
                return [], {"advance_px": 0}, []
            for char in text:
                try:
                    buffer += char.encode("shift_jis")
                except UnicodeEncodeError:
                    dropped.append(char)
            run = run_text(bytes(buffer), font, c4)
            return [int(e["code"], 16) for e in run["events"] if e["code"]], run, dropped

        title_codes, title_run, title_dropped = codes_of(page["title"][text_key], fonts[4])
        rows = []
        for entry in page["rows"]:
            text = entry.get(text_key) or ""
            if not text:            # 合成行或已改写为中文（无法按 SJIS 解码）时跳过
                continue
            codes, run, dropped = codes_of(text, fonts[3])
            rows.append({"key": entry.get("key", "synthetic"), "text": text,
                         "codes": [f"0x{c:04x}" for c in codes],
                         "advance_px": run["advance_px"], "dropped": dropped})
        png, layout = render_page(c1, c4, fonts, 4, 3, title_codes,
                                  [(r["text"], [int(c, 16) for c in r["codes"]]) for r in rows])
        (out / f"page_{variant}.png").write_bytes(png)
        result["variants"][variant] = {
            "title": {"text": page["title"][text_key], "advance_px": title_run["advance_px"]},
            "rows": rows, "layout": layout,
        }
    (out / "baseline.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    for variant in ("en", "jp"):
        print(f"{variant}: {out / f'page_{variant}.png'}")
    return 0


def cmd_render(args) -> int:
    c1, c4 = core.load_components(Path(args.components))
    patched = Path(args.patched).read_bytes() if args.patched else c4
    spec = load_spec(Path(args.spec))
    page = resolve_spec(spec, c1)
    fonts = core.read_fonts(c1, patched)
    mapping = {}
    if args.mapping:
        mapping = {c: int(v, 0) for c, v in
                   json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    encoder = encode_zh if args.injected else encode_stock
    title_bytes, title_missing = encoder(page["title"]["zh"], mapping)
    title_run = run_text(title_bytes, fonts[4], patched)
    rows, report = [], {"page": page["page"], "variant": args.variant,
                        "title": {"text": page["title"]["zh"]}, "rows": []}
    report["title"].update({
        "bytes": title_bytes.hex(), "missing_chars": title_missing,
        "advance_px": title_run["advance_px"],
        "over_budget": title_run["advance_px"] > PAGE_W - 24,
    })
    for entry in page["rows"]:
        buffer, missing = encoder(entry["zh"], mapping)
        run = run_text(buffer, fonts[3], patched)
        codes = [int(e["code"], 16) for e in run["events"] if e["code"]]
        rows.append((entry["zh"], codes))
        span = entry.get("jp_bytes")
        report["rows"].append({
            "key": entry.get("key", "synthetic"), "zh": entry["zh"],
            "synthetic": entry.get("synthetic", False),
            "en_text": entry.get("en_text"), "jp_text": entry.get("jp_text"),
            "bytes": buffer.hex(), "byte_len_with_nul": len(buffer) + 1,
            "original_span_bytes": len(span) + 1 if span else None,
            "missing_chars": missing,
            "advance_px": run["advance_px"],
            "budget_px": TEXT_BUDGET,
            "over_budget": run["advance_px"] > TEXT_BUDGET,
            "invisible_chars": [e["code"] for e in run["events"] if not e["has_glyph"]],
        })
    png, layout = render_page(c1, patched, fonts, 4, 3, [int(e["code"], 16)
                                                        for e in title_run["events"] if e["code"]], rows)
    (out / f"page_{args.variant}.png").write_bytes(png)
    report["layout"] = layout
    (out / f"render_{args.variant}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"写出 {out / f'page_{args.variant}.png'}")
    for row in report["rows"]:
        flag = "超预算" if row["over_budget"] else "适配"
        print(f"  {row['key']:<22}{row['zh']:<12}{row['advance_px']:>4} px  {flag}"
              + (f"  缺字 {row['missing_chars']}" if row["missing_chars"] else ""))
    return 0


def cmd_inject(args) -> int:
    c1, c4 = core.load_components(Path(args.components))
    spec = load_spec(Path(args.spec))
    page = resolve_spec(spec, c1)
    fonts = core.read_fonts(c1, c4)
    mapping = None
    if args.mapping:
        mapping = {char: int(code, 0) for char, code in
                   json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}
    all_chars = wordlist_hanzi(page)
    # 先处理原来无法编码的字，再按相同规则为其他汉字生成中文专用字形。
    chars = sorted(ch for ch in all_chars if core.encode_sjis(ch) is None)
    chars += sorted(ch for ch in all_chars if core.encode_sjis(ch) is not None)
    patched, record = inject(chars, [fonts[i] for i in args.fonts], c4, args.font,
                             existing_mapping=mapping)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "component4.patched.bin").write_bytes(patched)
    record["font_source"] = {"path": str(Path(args.font).name),
                             "sha256": hashlib.sha256(Path(args.font).read_bytes()).hexdigest()}
    record["fonts"] = list(args.fonts)
    record["chars"] = chars
    record["descriptors_added"] = 0
    record["note"] = "描述符复用 0xE040 外字区空槽（原字段全 0），组件体积不变"
    (out / "glyphs.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8")
    print(f"注入 {len(chars)} 字 -> {chars}")
    print(f"映射 {record['mapping']}")
    print(f"新增点阵 {record['bytes_added']} 字节，component4 体积不变：{len(patched) == len(c4)}")
    return 0


def cmd_patch(args) -> int:
    """把中文写回 component1 的日文显示分支槽位，英文分支与图标前缀保持不动。"""
    c1, c4 = core.load_components(Path(args.components))
    page = resolve_spec(load_spec(Path(args.spec)), c1)
    mapping = {c: int(v, 0) for c, v in
               json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}
    patched = bytearray(c1)
    report = {"page": page["page"], "entries": [], "all_fit": True}

    targets = ([page["title"]] + ([page["list_item"]] if page["list_item"] else [])
               + page["rows"])
    for entry in targets:
        buffer, missing = encode_zh(entry["zh"], mapping)
        need, span = len(buffer) + 1, entry["slot_size"]
        fits = need <= span
        report["all_fit"] &= fits and not missing
        if not fits:
            raise ValueError(f"{entry.get('key', 'title')}: {need} 字节超出 {span} 字节槽位")
        if missing:
            raise ValueError(f"{entry.get('key', 'title')}: 无法编码 {missing}")

        before = bytes(patched[entry["slot_offset"]:entry["slot_offset"] + span])
        patched[entry["slot_offset"]:entry["slot_offset"] + span] = \
            buffer + b"\0" + b"\0" * (span - need)
        after = bytes(patched[entry["slot_offset"]:entry["slot_offset"] + span])

        # 槽位所有权：确认没有别的对齐指针指向该区间内部
        # 指针可以从图标前缀处或文本处开始，因此整条字符串区间都算
        low, high = BASE + entry["jp_offset"], BASE + entry["slot_offset"] + span
        owners = [offset for offset in range(0, len(c1) - 3, 4)
                  if struct.unpack_from(">I", c1, offset)[0] in range(low, high)]
        report["entries"].append({
            "key": entry.get("key", "title"), "zh": entry["zh"],
            "en_text": entry["en_text"], "jp_text": entry["jp_text"],
            "slot_offset": entry["slot_offset"], "slot_size": span,
            "bytes_written": need, "spare_bytes": span - need,
            "icon_prefix": entry["icon_prefix"],
            "before_hex": before.hex(), "after_hex": after.hex(),
            "pointer_owners": owners, "pointer_owner_unique": len(owners) == 1,
        })

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "component1.patched.bin").write_bytes(bytes(patched))
    for name in ("component2.bin", "component3.bin"):
        (out / name).write_bytes((Path(args.components) / name).read_bytes())
    (out / "component4.patched.bin").write_bytes(Path(args.patched).read_bytes())
    context = out / "pack_input"
    context.mkdir(exist_ok=True)
    (context / "component1.bin").write_bytes(bytes(patched))
    (context / "component2.bin").write_bytes((Path(args.components) / "component2.bin").read_bytes())
    (context / "component3.bin").write_bytes((Path(args.components) / "component3.bin").read_bytes())
    (context / "component4.bin").write_bytes(Path(args.patched).read_bytes())
    report["component1_sha256_before"] = hashlib.sha256(c1).hexdigest()
    report["component1_sha256_after"] = hashlib.sha256(bytes(patched)).hexdigest()
    report["english_branch_untouched"] = all(
        c1[entry["en_offset"]:entry["en_offset"] + len(entry["en_bytes"])] ==
        bytes(patched[entry["en_offset"]:entry["en_offset"] + len(entry["en_bytes"])])
        for entry in targets)
    (out / "patch.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
    print(f"{'项':<22}{'中文':<12}{'字节/槽位':>10}{'余量':>6}  指针归属")
    for item in report["entries"]:
        print(f"{item['key']:<22}{item['zh']:<12}"
              f"{item['bytes_written']:>5}/{item['slot_size']:<4}{item['spare_bytes']:>6}  "
              f"{'唯一' if item['pointer_owner_unique'] else item['pointer_owners']}")
    print("全部装入原位:", report["all_fit"], "| 英文分支未改:",
          report["english_branch_untouched"], "| 无需重定位")
    return 0


def cmd_render_real(args) -> int:
    """从改好的 component1 原始字节直接渲染：等同于固件读取该页时的输入。"""
    c1, c4 = core.load_components(Path(args.patched_dir))
    page_spec = load_spec(Path(args.spec))
    page = resolve_spec(page_spec, c1)
    fonts = core.read_fonts(c1, c4)

    def codes_at(offset, font):
        raw = read_cstr(c1, offset)
        label, _ = strip_icon_prefix(raw)
        run = run_text(label, font, c4)
        return [int(e["code"], 16) for e in run["events"] if e["code"]], run

    title_codes, title_run = codes_at(page["title"]["slot_offset"], fonts[4])
    rows, report = [], {"title": {"bytes": read_cstr(c1, page["title"]["slot_offset"]).hex(),
                                  "advance_px": title_run["advance_px"]}, "rows": []}
    for entry in page["rows"]:
        codes, run = codes_at(entry["slot_offset"], fonts[3])
        rows.append((entry["zh"], codes))
        report["rows"].append({"key": entry.get("key"), "bytes": read_cstr(c1, entry["slot_offset"]).hex(),
                               "advance_px": run["advance_px"], "budget_px": TEXT_BUDGET,
                               "over_budget": run["advance_px"] > TEXT_BUDGET,
                               "invisible": [e["code"] for e in run["events"] if not e["has_glyph"]]})
    png, layout = render_page(c1, c4, fonts, 4, 3, title_codes, rows)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "page_zh_real.png").write_bytes(png)
    report["layout"] = layout
    report["title"]["text"] = decode_text(read_cstr(c1, page["title"]["slot_offset"]),
                                          {c: int(v, 0) for c, v in json.loads(
                                              Path(args.mapping).read_text(
                                                  encoding="utf-8"))["mapping"].items()})
    (out / "render_zh_real.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
    print("写出", out / "page_zh_real.png")
    print("标题字节:", report["title"]["bytes"])
    for row in report["rows"]:
        print(f"  {row['key']:<22}{row['advance_px']:>4} px"
              + ("  超预算" if row["over_budget"] else "")
              + (f"  不可见 {row['invisible']}" if row["invisible"] else ""))
    return 0


def cmd_regress(args) -> int:
    c1, c4 = core.load_components(Path(args.components))
    patched = Path(args.patched).read_bytes()
    spec = load_spec(Path(args.spec))
    page = resolve_spec(spec, c1)
    fonts, fonts_patched = core.read_fonts(c1, c4), core.read_fonts(c1, patched)

    def en_codes(text, font, data):
        buffer = b"".join(ch.encode("shift_jis") for ch in text)
        run = run_text(buffer, font, data)
        return [int(e["code"], 16) for e in run["events"] if e["code"]], run["advance_px"]

    title_codes, title_a = en_codes(page["title"]["en_text"], fonts[4], c4)
    rows, checks = [], []
    for entry in page["rows"]:
        if not entry.get("en_text"):
            continue
        codes, advance = en_codes(entry["en_text"], fonts[3], c4)
        rows.append((entry["en_text"], codes))
        rows_after = en_codes(entry["en_text"], fonts_patched[3], patched)
        checks.append({"key": entry.get("key"), "en": entry["en_text"],
                       "advance_before": advance, "advance_after": rows_after[1],
                       "unchanged": advance == rows_after[1] and codes == rows_after[0]})
    png_before, _ = render_page(c1, c4, fonts, 4, 3, title_codes, rows)
    png_after, _ = render_page(c1, patched, fonts_patched, 4, 3, title_codes, rows)

    mapping = {c: int(v, 0) for c, v in
               json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}

    # 缺字行为：挑一个仍为空的外字区码位（未被映射占用）
    used = set(mapping.values())
    probe = next(code for code in range(0xE0FD, 0xE13F + 1)
                 if code not in used
                 and zh_descriptor_pointer(fonts_patched[3], patched, code) == 0)
    blank = run_text("背光".encode("shift_jis") + bytes.fromhex(f"{probe:04x}")
                     + "試".encode("shift_jis"), fonts_patched[3], patched)
    invisible = [e for e in blank["events"] if not e["has_glyph"]]

    # 长文本裁切：全部用词表内已可编码的字，20 字 * 16 px = 320 px > 240 px 预算
    long_text = "显示语言设置背景色对比度系统语言频率背光"
    long_bytes, long_missing = encode_zh(long_text, mapping)
    long_run = run_text(long_bytes, fonts_patched[3], patched)
    long_codes = [int(e["code"], 16) for e in long_run["events"] if e["code"]]
    normal_pal = stock_palette(c1, 0x0A)
    canvas = Canvas(PAGE_W, ROW_H, "#{:02x}{:02x}{:02x}".format(*normal_pal[15]))
    clip = draw_run(canvas, patched, fonts_patched[3], long_codes, 4,
                    (ROW_H - 21) // 2, TEXT_BUDGET, ROW_H, palette=normal_pal)
    (Path(args.out) / "clip_long.png").write_bytes(canvas.png())

    # 改后固件的真实字节：英文页必须与原厂逐字节一致
    if args.patched_dir:
        pc1, pc4 = core.load_components(Path(args.patched_dir))
        pfonts = core.read_fonts(pc1, pc4)
        ptitles, _ = en_codes(page["title"]["en_text"], pfonts[4], pc4)
        prows = [(e["en_text"], en_codes(e["en_text"], pfonts[3], pc4)[0])
                 for e in page["rows"] if e.get("en_text")]
        png_real, _ = render_page(pc1, pc4, pfonts, 4, 3, ptitles, prows)
        real = {"page_png_identical": png_real == png_before,
                "rows": [{"key": e.get("key"), "en": e["en_text"],
                          "advance_stock": en_codes(e["en_text"], fonts[3], c4)[1],
                          "advance_patched": en_codes(e["en_text"], pfonts[3], pc4)[1]}
                         for e in page["rows"] if e.get("en_text")]}
        real["all_unchanged"] = all(r["advance_stock"] == r["advance_patched"]
                                    for r in real["rows"])
    else:
        real = None

    report = {
        "english_regression": {"rows": checks,
                               "real_components": real,
                               "all_unchanged": all(c["unchanged"] for c in checks),
                               "page_png_identical": png_before == png_after},
        "missing_glyph": {"probe_code": f"0x{probe:04x}", "text": "背光 + probe + 試",
                          "advance_px": blank["advance_px"],
                          "invisible_events": invisible,
                          "behaviour": "查表返回 0 -> 贡献 0 宽度，字符消失且不留空隙"},
        "clipping": {"text": long_text, "missing_chars": long_missing,
                     "advance_px": long_run["advance_px"], "budget_px": TEXT_BUDGET,
                     "clipped_px": clip["clipped_px"],
                     "glyphs_drawn": sum(1 for g in clip["glyphs"] if g["painted"]),
                     "glyphs_total": len(clip["glyphs"])},
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "regress.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
    print("英文页回归一致:", report["english_regression"]["all_unchanged"],
          "| PNG 逐字节相同:", report["english_regression"]["page_png_identical"])
    print("缺字:", report["missing_glyph"]["behaviour"],
          f"总宽 {blank['advance_px']} px（缺字贡献 0）")
    print(f"裁切: {long_run['advance_px']} px / 预算 {TEXT_BUDGET} px，"
          f"裁掉 {clip['clipped_px']} 像素，完整绘制 {report['clipping']['glyphs_drawn']}"
          f"/{report['clipping']['glyphs_total']} 字")
    return 0


def cmd_glyphsheet(args) -> int:
    """并排对比：固件自带汉字 vs 注入字形，4 倍放大。"""
    c1, c4 = core.load_components(Path(args.components))
    patched = Path(args.patched).read_bytes()
    fonts, fonts_patched = core.read_fonts(c1, c4), core.read_fonts(c1, patched)
    mapping = {c: int(v, 0) for c, v in
               json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}
    scale, pad = 4, 4
    native = [core.encode_sjis(ch) for ch in "日設背光"]
    cells = [(f"0x{core.encode_sjis(ch):04x}", core.glyph_raster(fonts[3], c4,
                                                                  core.encode_sjis(ch)))
             for ch in "日設背光"]
    cells += [(f"0x{mapping[ch]:04x}", core.glyph_raster(fonts_patched[3], patched, mapping[ch]))
              for ch in args.chars]
    width = max(len(r[0]) for _, r in cells if r)
    height = fonts[3]["line_height"]
    canvas = Canvas(len(cells) * (width * scale + pad * 2) + pad,
                    height * scale + pad * 2 + 14, "#101010")
    canvas.fill(0, 0, canvas.width, 14, "#202020")
    for index, (label, rows) in enumerate(cells):
        if not rows:
            continue
        x0 = pad + index * (width * scale + pad * 2)
        for y, values in enumerate(rows):
            for x, level in enumerate(values):
                for dy in range(scale):
                    for dx in range(scale):
                        canvas.blend(x0 + x * scale + dx, 10 + y * scale + dy,
                                     "#ffffff", "#101010", 15 - level)
    (Path(args.out) / "glyph_compare.png").write_bytes(canvas.png())
    print("写出 glyph_compare.png：", " ".join(label for label, _ in cells))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--components", default="build/127")
    common.add_argument("--spec", default="wordlists/zh_cn_display.json")
    common.add_argument("--out", default="build/zh")

    command = commands.add_parser("analyze", parents=[common])
    command.add_argument("--require", nargs="*", default=["设", "显", "频"])
    command.set_defaults(run=cmd_analyze)

    command = commands.add_parser("baseline", parents=[common])
    command.set_defaults(run=cmd_baseline)

    command = commands.add_parser("inject", parents=[common])
    command.add_argument("--font", default="assets/fonts/NotoSansSC-Regular.otf")
    command.add_argument("--fonts", type=int, nargs="+", default=[3, 4])
    command.add_argument("--mapping", default="")
    command.set_defaults(run=cmd_inject)

    command = commands.add_parser("render", parents=[common])
    command.add_argument("--patched", default="")
    command.add_argument("--mapping", default="")
    command.add_argument("--variant", default="zh")
    command.add_argument("--injected", action="store_true")
    command.set_defaults(run=cmd_render)

    command = commands.add_parser("patch", parents=[common])
    command.add_argument("--patched", default="build/zh/component4.patched.bin")
    command.add_argument("--mapping", default="build/zh/glyphs.json")
    command.set_defaults(run=cmd_patch)

    command = commands.add_parser("render-real", parents=[common])
    command.add_argument("--patched-dir", default="build/zh/pack_input")
    command.add_argument("--mapping", default="build/zh/glyphs.json")
    command.set_defaults(run=cmd_render_real)

    command = commands.add_parser("regress", parents=[common])
    command.add_argument("--patched", default="build/zh/component4.patched.bin")
    command.add_argument("--mapping", default="build/zh/glyphs.json")
    command.add_argument("--patched-dir", default="")
    command.set_defaults(run=cmd_regress)

    command = commands.add_parser("glyphsheet", parents=[common])
    command.add_argument("--patched", default="build/zh/component4.patched.bin")
    command.add_argument("--mapping", default="build/zh/glyphs.json")
    command.add_argument("--chars", nargs="*", default=[])
    command.set_defaults(run=cmd_glyphsheet)

    args = parser.parse_args()
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
