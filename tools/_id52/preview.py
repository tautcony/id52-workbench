#!/usr/bin/env python3
"""默认生成并打开 SET > Display 首屏的英、日、中文对照图。"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import subprocess
import sys
import webbrowser
import zlib
from dataclasses import dataclass
from pathlib import Path

from tools.analysis.paths import PREVIEW

from . import dat as core
from .dat import COMPONENT1_BASE as BASE
from .dat import RESOURCE_BASE as RESOURCE_BASE
from .display.layout import PAGE_H as PAGE_H
from .display.layout import PAGE_W as PAGE_W
from .display.layout import ROW_LOCAL_BOTTOM as ROW_LOCAL_BOTTOM
from .display.layout import ROW_LOCAL_RIGHT as ROW_LOCAL_RIGHT
from .display.layout import ROW_LOCAL_X as ROW_LOCAL_X
from .display.layout import ROW_LOCAL_Y as ROW_LOCAL_Y
from .display.layout import ROW_TEXT_ROLE as ROW_TEXT_ROLE
from .display.layout import TEXT_BUDGET as TEXT_BUDGET
from .text import GLYPH_ALLOC as GLYPH_ALLOC
from .text import GLYPH_RECORD as GLYPH_RECORD
from .text import USER_AREA as USER_AREA
from .text import decode_next as decode_next
from .text import decode_text as decode_text
from .text import descriptor as descriptor
from .text import encode_stock
from .text import encode_zh as encode_zh
from .text import free_slots as free_slots
from .text import inject as inject
from .text import is_hanzi as is_hanzi
from .text import is_lead_byte as is_lead_byte
from .text import rasterize as rasterize
from .text import reference_metrics as reference_metrics
from .text import run_text as run_text
from .text import zh_descriptor_pointer as zh_descriptor_pointer

FONT_DIRECTORY = core.FONT_DIRECTORY  # 0x4D010
GLYPH_PIXELS = (0x33F8F8, 0xCCD294)   # 原厂字模像素区（已排满，无空洞）
# 手册同尺寸原厂菜单截图：标题栏 0..39，列表首行 y=40，行距 40。
ROW_TOP, ROW_PITCH, ROW_H = 40, 40, 40
HEADER_H = 40
DEFAULT_MENU_FONT = 0
TITLE_FONT = DEFAULT_MENU_FONT
ROW_FONT = DEFAULT_MENU_FONT
PAGE_COUNTER_FONT = 3
TITLE_X, TITLE_Y = 5, 3
ROW_PARENT_X = 1

PALETTE_BASE = 0x41790 + 0x6A        # component1 调色板表（每条 ramp 16 个 RGB565）
UI_ROLE_TABLE = 0x41790 + 0x4CC      # component1 UI 图像角色 -> 图像 ID 表
UI_RECT_TABLE = 0x159A8              # component1 UI 布局坐标表（0xFFE159A8）
IMG_TABLE_LOW = 0x3BA8               # component4 图像表 0（id <= 0x25）
IMG_TABLE_HIGH = 0xD3676C - 0x130    # component4 图像表 1（0x26 <= id <= 0x349）

# 静态解码锚点（1.27，component1 映射地址）
ANCHORS = {
    "lead_byte_test": 0xFFE98051,
    "character_decoder": 0xFFF10F3A,
    "glyph_lookup": 0xFFF120A8,
    "measurement": 0xFFF122A3,
    "pixel_writer_4bpp": 0xFFF11063,
}


@dataclass
class Row:
    key: str
    zh: str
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
    """收集标题、列表入口与固件真实条目。"""
    return [page["title"], *([page["list_item"]] if page.get("list_item") else []),
            *page["rows"]]


def load_spec(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    entries = [spec["title"], *spec["rows"], *spec.get("retained_noncontiguous", [])]
    if "list_item" in spec:
        entries.append(spec["list_item"])
    for entry in entries:
        for key in ("en_ptr_word", "jp_ptr_word"):
            if key in entry and isinstance(entry[key], str):
                entry[key] = int(entry[key], 0)
    return spec


def _resolve_entry(entry: dict, c1: bytes) -> dict:
    from . import catalog

    item = dict(entry)
    en_word = entry.get("en_ptr_word", entry["jp_ptr_word"] - catalog.LANG_STRIDE)
    en = catalog.string_slot(c1, en_word)
    jp = catalog.string_slot(c1, entry["jp_ptr_word"])
    item.update({"en_ptr_word": en_word, "en_offset": en["offset"], "jp_offset": jp["offset"]})
    en_raw, jp_raw = en["raw"], jp["raw"]
    en_icon, en_label = catalog.split_icon(en_raw)
    jp_icon, jp_label = catalog.split_icon(jp_raw)
    if en_icon != jp_icon or en_label is None or jp_label is None:
        raise ValueError(f"{entry.get('key', 'title')}: 英文/日文图标前缀不一致")
    jp_prefix = int(bool(jp_icon))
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
    item["slot_offset"] = jp["offset"] + jp_prefix
    item["slot_size"] = len(jp_label) + 1
    return item


def resolve_spec(spec: dict, c1: bytes) -> dict:
    """把规格里的指针字偏移解析成 component1 文件偏移与原始字节，并校验标签。"""
    resolved = {"page": spec["page"], "title": _resolve_entry(spec["title"], c1),
                "rows": [_resolve_entry(entry, c1) for entry in spec["rows"]],
                "retained_noncontiguous": [_resolve_entry(entry, c1) for entry in spec.get("retained_noncontiguous", [])]}
    resolved["list_item"] = (_resolve_entry(spec["list_item"], c1)
                             if "list_item" in spec else None)
    return resolved


def wordlist_hanzi(page: dict) -> list[str]:
    return sorted({ch for entry in page_items(page) for ch in entry["zh"] if is_hanzi(ch)})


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
    """Expand RGB565 channels by bit replication, matching the LCD path."""
    red = (value >> 11) & 0x1F
    green = (value >> 5) & 0x3F
    blue = value & 0x1F
    return (
        (red << 3) | (red >> 2),
        (green << 2) | (green >> 4),
        (blue << 3) | (blue >> 2),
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


def row_text_rect(c1: bytes, parent_x: int, parent_y: int,
                  role: int = ROW_TEXT_ROLE) -> tuple[int, int, int, int]:
    """将固件矩形表中的局部坐标叠加到父矩形原点。"""
    x0, y0, x1, y1 = struct.unpack_from(">4h", c1, UI_RECT_TABLE + role * 8)
    return parent_x + x0, parent_y + y0, x1 - x0 + 1, y1 - y0 + 1


def row_text_rect_local(c1: bytes, role: int = ROW_TEXT_ROLE) -> tuple[int, int, int, int]:
    """返回原厂局部 (x,y,width,height)，不叠加外层父矩形。"""
    return row_text_rect(c1, 0, 0, role)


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
        if rows is None:
            continue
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
    from .display.stock_menu import render_stock_menu
    # The 24 Display entries occupy four pages of six rows.
    counter = [int(event["code"], 16) for event in run_text(
        b"1/4", fonts[PAGE_COUNTER_FONT], c4)["events"] if event["code"]]
    return render_stock_menu(c1, c4, fonts, title_codes, rows,
                             title_font=title_font, row_font=row_font,
                             selected=selected, page_counter_codes=counter,
                             scroll_state=(1, 4))


def render_row_local(c1: bytes, c4: bytes, font: dict, codes: list[int]) -> tuple[bytes, dict]:
    """渲染一条原厂局部文字矩形对照图，不叠加父矩形或页面装饰。"""
    x0, y0, width, height = row_text_rect_local(c1)
    palette = stock_palette(c1, 0x0A)
    background = "#{:02x}{:02x}{:02x}".format(*palette[15])
    canvas = Canvas(width, height, background)
    drawn = draw_run(canvas, c4, font, codes, 0, 0, width, height, palette=palette)
    return canvas.png(), {
        **drawn,
        "role": f"0x{ROW_TEXT_ROLE:03x}",
        "local_rect": [x0, y0, width, height],
        "coordinates": "local_only_no_parent_transform",
    }


def cmd_analyze(args) -> int:
    c1, c4 = core.load_components(Path(args.components))
    spec = load_spec(Path(args.spec))
    page = resolve_spec(spec, c1)
    fonts = core.read_fonts(c1, c4)
    chars = wordlist_hanzi(page)
    report: dict = {"page": page["page"], "glyph_policy": "NotoSansSC for every Hanzi",
                    "characters": []}
    for char in chars:
        item: dict = {"char": char, "codepoint": f"U+{ord(char):04X}"}
        try:
            raw = char.encode("shift_jis")
            shift_jis_hex: str | None = raw.hex()
            item["shift_jis"] = shift_jis_hex
            item["firmware_code"] = f"0x{int.from_bytes(raw, 'big'):04x}"
            item["shift_jis_encodable"] = True
        except UnicodeEncodeError:
            shift_jis_hex = None
            item["shift_jis"] = None
            item["firmware_code"] = None
            item["shift_jis_encodable"] = False
        item["lead_byte_accepted"] = (None if shift_jis_hex is None or len(shift_jis_hex) != 4
                                      else is_lead_byte(int(shift_jis_hex[:2], 16)))
        item["glyphs"] = {}
        for index in (3, 4, 6, 7):
            code = core.encode_sjis(char)
            glyph = core.glyph_of(fonts[index], c4, code) if code is not None else None
            found = glyph is not None and not glyph["empty"]
            item["glyphs"][str(index)] = bool(found)
        item["status"] = "unified-font-required"
        report["characters"].append(item)
    counts = {}
    for item in report["characters"]:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    report["summary"] = counts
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

        title_codes, title_run, title_dropped = codes_of(page["title"][text_key], fonts[TITLE_FONT])
        rows = []
        for entry in page["rows"]:
            text = entry.get(text_key) or ""
            if not text:
                continue
            codes, run, dropped = codes_of(text, fonts[ROW_FONT])
            rows.append({"key": entry.get("key", ""), "text": text,
                         "codes": [f"0x{c:04x}" for c in codes],
                         "advance_px": run["advance_px"], "dropped": dropped})
        png, layout = render_page(c1, c4, fonts, TITLE_FONT, ROW_FONT, title_codes,
                                  [(r["text"], [int(c, 16) for c in r["codes"]]) for r in rows])
        (out / f"page_{variant}.png").write_bytes(png)
        if rows:
            local_png, local_layout = render_row_local(
                c1, c4, fonts[ROW_FONT], [int(c, 16) for c in rows[0]["codes"]])
            (out / f"row_local_{variant}.png").write_bytes(local_png)
        else:
            local_layout = None
        result["variants"][variant] = {
            "title": {"text": page["title"][text_key], "advance_px": title_run["advance_px"]},
            "rows": rows, "layout": layout, "local_row_layout": local_layout,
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
    title_run = run_text(title_bytes, fonts[TITLE_FONT], patched)
    rows, report = [], {"page": page["page"], "variant": args.variant,
                        "title": {"text": page["title"]["zh"]}, "rows": []}
    report["title"].update({
        "bytes": title_bytes.hex(), "missing_chars": title_missing,
        "advance_px": title_run["advance_px"],
        "over_budget": title_run["advance_px"] > PAGE_W - 24,
    })
    for entry in page["rows"]:
        buffer, missing = encoder(entry["zh"], mapping)
        run = run_text(buffer, fonts[ROW_FONT], patched)
        codes = [int(e["code"], 16) for e in run["events"] if e["code"]]
        rows.append((entry["zh"], codes))
        span = entry.get("jp_bytes")
        report["rows"].append({
            "key": entry.get("key", ""), "zh": entry["zh"],
            "en_text": entry.get("en_text"), "jp_text": entry.get("jp_text"),
            "bytes": buffer.hex(), "byte_len_with_nul": len(buffer) + 1,
            "original_span_bytes": len(span) + 1 if span else None,
            "missing_chars": missing,
            "advance_px": run["advance_px"],
            "budget_px": TEXT_BUDGET,
            "over_budget": run["advance_px"] > TEXT_BUDGET,
            "invisible_chars": [e["code"] for e in run["events"] if not e["has_glyph"]],
        })
    png, layout = render_page(c1, patched, fonts, TITLE_FONT, ROW_FONT, [int(e["code"], 16)
                                                        for e in title_run["events"] if e["code"]], rows)
    (out / f"page_{args.variant}.png").write_bytes(png)
    local_png, local_layout = render_row_local(c1, patched, fonts[ROW_FONT], rows[0][1]) if rows else (None, None)
    if local_png:
        (out / f"row_local_{args.variant}.png").write_bytes(local_png)
    report["layout"] = layout
    report["local_row_layout"] = local_layout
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
    # 按能否使用原厂编码分组排序，以固定单页原型的码位分配。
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

        # 列表指针可以指向图标前缀或文本起点，扫描范围覆盖两者。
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
    """从改后的 component1 文本槽读取字节并渲染首屏。"""
    c1, c4 = core.load_components(Path(args.patched_dir))
    page_spec = load_spec(Path(args.spec))
    page = resolve_spec(page_spec, c1)
    fonts = core.read_fonts(c1, c4)

    mapping = {char: int(code, 0) for char, code in
               json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}

    def read_entry(entry, font):
        raw = read_cstr(c1, entry["slot_offset"])
        run = run_text(raw, font, c4)
        codes = [int(event["code"], 16) for event in run["events"] if event["code"]]
        return codes, {"bytes": raw.hex(), "text": decode_text(raw, mapping),
                       "expected_text": entry["zh"], "advance_px": run["advance_px"],
                       "invisible": [event["code"] for event in run["events"] if not event["has_glyph"]]}

    title_codes, title = read_entry(page["title"], fonts[TITLE_FONT])
    rows, report = [], {"title": title, "rows": []}
    for entry in page["rows"]:
        codes, row = read_entry(entry, fonts[ROW_FONT])
        rows.append((row["text"], codes))
        row.update(key=entry["key"], budget_px=TEXT_BUDGET,
                   over_budget=row["advance_px"] > TEXT_BUDGET)
        report["rows"].append(row)
    png, layout = render_page(c1, c4, fonts, TITLE_FONT, ROW_FONT, title_codes, rows)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "page_zh_real.png").write_bytes(png)
    local_png, local_layout = render_row_local(c1, c4, fonts[ROW_FONT], rows[0][1]) if rows else (None, None)
    if local_png:
        (out / "row_local_zh_real.png").write_bytes(local_png)
    report["layout"] = layout
    report["local_row_layout"] = local_layout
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

    title_codes, title_a = en_codes(page["title"]["en_text"], fonts[TITLE_FONT], c4)
    rows, checks = [], []
    for entry in page["rows"]:
        if not entry.get("en_text"):
            continue
        codes, advance = en_codes(entry["en_text"], fonts[ROW_FONT], c4)
        rows.append((entry["en_text"], codes))
        rows_after = en_codes(entry["en_text"], fonts_patched[ROW_FONT], patched)
        checks.append({"key": entry.get("key"), "en": entry["en_text"],
                       "advance_before": advance, "advance_after": rows_after[1],
                       "unchanged": advance == rows_after[1] and codes == rows_after[0]})
    png_before, _ = render_page(c1, c4, fonts, TITLE_FONT, ROW_FONT, title_codes, rows)
    png_after, _ = render_page(c1, patched, fonts_patched, TITLE_FONT, ROW_FONT, title_codes, rows)

    mapping = {c: int(v, 0) for c, v in
               json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}

    # 使用仍为空的外字码位测量缺字时的宽度。
    used = set(mapping.values())
    probe = next(code for code in range(0xE0FD, 0xE13F + 1)
                 if code not in used
                 and zh_descriptor_pointer(fonts_patched[3], patched, code) == 0)
    blank = run_text("背光".encode("shift_jis") + bytes.fromhex(f"{probe:04x}")
                     + "試".encode("shift_jis"), fonts_patched[3], patched)
    invisible = [e for e in blank["events"] if not e["has_glyph"]]

    if args.patched_dir:
        pc1, pc4 = core.load_components(Path(args.patched_dir))
        pfonts = core.read_fonts(pc1, pc4)
        ptitles, _ = en_codes(page["title"]["en_text"], pfonts[TITLE_FONT], pc4)
        prows = [(e["en_text"], en_codes(e["en_text"], pfonts[ROW_FONT], pc4)[0])
                 for e in page["rows"] if e.get("en_text")]
        png_real, _ = render_page(pc1, pc4, pfonts, TITLE_FONT, ROW_FONT, ptitles, prows)
        real = {"page_png_identical": png_real == png_before,
                "rows": [{"key": e.get("key"), "en": e["en_text"],
                          "advance_stock": en_codes(e["en_text"], fonts[ROW_FONT], c4)[1],
                          "advance_patched": en_codes(e["en_text"], pfonts[ROW_FONT], pc4)[1]}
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
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "regress.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
    print("英文页回归一致:", report["english_regression"]["all_unchanged"],
          "| PNG 逐字节相同:", report["english_regression"]["page_png_identical"])
    print("缺字:", report["missing_glyph"]["behaviour"],
          f"总宽 {blank['advance_px']} px（缺字贡献 0）")
    return 0


def cmd_glyphsheet(args) -> int:
    """将原厂和补充字形放大四倍并排显示。"""
    c1, c4 = core.load_components(Path(args.components))
    patched = Path(args.patched).read_bytes()
    fonts, fonts_patched = core.read_fonts(c1, c4), core.read_fonts(c1, patched)
    mapping = {c: int(v, 0) for c, v in
               json.loads(Path(args.mapping).read_text(encoding="utf-8"))["mapping"].items()}
    scale, pad = 4, 4
    spec = load_spec(Path(args.spec))
    page = resolve_spec(spec, c1)
    chars = args.chars or wordlist_hanzi(page)
    cells = []
    for char in chars:
        stock_code = core.encode_sjis(char)
        if stock_code is not None:
            stock_glyph = core.glyph_raster(fonts[ROW_FONT], c4, stock_code)
            if stock_glyph:
                cells.append((f"{char} stock 0x{stock_code:04x}", stock_glyph))
        code = mapping.get(char)
        if code is not None:
            glyph = core.glyph_raster(fonts_patched[ROW_FONT], patched, code)
            if glyph:
                cells.append((f"{char} zh 0x{code:04x}", glyph))
    width = max(len(r[0]) for _, r in cells if r)
    height = fonts[ROW_FONT]["line_height"]
    canvas = Canvas(len(cells) * (width * scale + pad * 2) + pad,
                    height * scale + pad * 2 + 14, "#101010")
    canvas.fill(0, 0, canvas.width, 14, "#202020")
    for index, (_label, rows) in enumerate(cells):
        if not rows:
            continue
        x0 = pad + index * (width * scale + pad * 2)
        for y, values in enumerate(rows):
            for x, level in enumerate(values):
                for dy in range(scale):
                    for dx in range(scale):
                        canvas.blend(x0 + x * scale + dx, 10 + y * scale + dy,
                                     "#ffffff", "#101010", 15 - level)
    Path(args.out).mkdir(parents=True, exist_ok=True)
    (Path(args.out) / "glyph_compare.png").write_bytes(canvas.png())
    print("写出 glyph_compare.png：", " ".join(label for label, _ in cells))
    return 0


def cmd_splice(args) -> int:
    """并排输出主流程生成的三张原尺寸菜单图。"""
    from PIL import Image

    out = Path(args.out)
    names = ("page_en.png", "page_jp.png", "page_zh_real.png")
    result = Image.new("RGB", (PAGE_W * len(names), PAGE_H))
    for index, name in enumerate(names):
        path = out / name
        with Image.open(path) as image:
            if image.size != (PAGE_W, PAGE_H):
                raise ValueError(f"{path} 尺寸为 {image.size}，预期 {(PAGE_W, PAGE_H)}")
            result.paste(image.convert("RGB"), (index * PAGE_W, 0))
    path = out / "page_en-jp-zh_splice.png"
    result.save(path)
    print(f"三语对照图：{path}")
    return 0


def run_preview(*, verify: bool = False, show: bool = True, output: Path = PREVIEW) -> int:
    """生成三语对照图，仅在 verify 模式执行完整验证。"""
    from tools.analysis.research.screenshots import SCREENSHOT

    root = Path(__file__).resolve().parents[2]
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    components = output / "components"
    cli = [sys.executable, str(root / "tools/id52.py")]

    with (output / "run.log").open("w", encoding="utf-8") as log:
        def emit(message):
            if verify:
                print(message, flush=True)
            print(message, file=log, flush=True)

        def run(*command):
            emit("\n$ " + " ".join(command))
            with subprocess.Popen([*command], cwd=root, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8") as task:
                assert task.stdout is not None
                for line in task.stdout:
                    emit(line.rstrip("\n"))
                if status := task.wait():
                    if not verify:
                        print(f"预览失败，详见 {log.name}", file=sys.stderr)
                    raise SystemExit(status)

        required = ["component1.elf", *(f"component{i}.bin" for i in range(1, 5))]
        if any(not (components / name).is_file() for name in required):
            run(*cli, "unpack", "52E127.dat", str(components))

        def step(name, *extra):
            run(*cli, "preview", name, "--out", str(output), *extra)

        if verify:
            step("analyze")
        step("baseline")
        step("inject")
        if verify:
            step("render", "--variant", "zh_stock")
            step("render", "--variant", "zh", "--injected")
            step("glyphsheet", "--chars", *"显示设置背光定时器亮度暗屏")
        for name in ("patch", "render-real", "splice"):
            step(name)

        image = output / "page_en-jp-zh_splice.png"
        print(f"Display 英 / 日 / 中对照图：{image}")
        if not verify:
            if show:
                webbrowser.open(image.as_uri())
            return 0

        run(*cli, "text", "render-glyphs", "--work-dir", str(output))
        report = output / "menu-screen-validation.json"
        if SCREENSHOT.is_file():
            run(*cli, "screenshot", "check", "--work-dir", str(output), "--report", str(report), "--comparison-image",
                str(output / "time_set_reference_vs_render.png"))
        else:
            payload = {
                "status": "unverified",
                "reason": "official TIME SET screenshot missing; no screenshot comparison was run",
                "missing_reference": str(SCREENSHOT.relative_to(root)),
            }
            rendered = json.dumps(payload, ensure_ascii=False, indent=2)
            report.write_text(rendered + "\n", encoding="utf-8")
            emit(rendered)
        step("regress", "--patched-dir", str(output / "pack_input"))
        run(*cli, "pack", "--base", "52E127.dat", "--src", str(output / "pack_input"),
            "--out", str(output / "52E127-zh-proto-verify-only.dat"))
        run(sys.executable, "-m", "tools.analysis.prepare_fixtures",
            "--pcode-frame", str(output / "p1_render/text.bin"),
            *(["--inventory", str(SCREENSHOT.parent)] if SCREENSHOT.is_file() else []))
        run(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".")
        emit(f"单页复现完成：{output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 preview", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-open", action="store_true", help="只生成三语对照图，不自动打开")
    parser.add_argument("--out", type=Path, default=PREVIEW, help="预览工作目录（默认 %(default)s）")
    commands = parser.add_subparsers(dest="command")
    verify = commands.add_parser("verify", help="运行完整验证，包括 Ghidra、回归、打包与单元测试")
    verify.add_argument("--out", type=Path, default=argparse.SUPPRESS)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--components", type=Path)
    common.add_argument("--spec", default="wordlists/zh_cn_display.json")
    common.add_argument("--out", type=Path, default=argparse.SUPPRESS)

    command = commands.add_parser("analyze", parents=[common])
    command.set_defaults(run=cmd_analyze)

    command = commands.add_parser("baseline", parents=[common])
    command.set_defaults(run=cmd_baseline)

    command = commands.add_parser("inject", parents=[common])
    command.add_argument("--font", default="assets/fonts/NotoSansSC-Regular.otf")
    command.add_argument("--fonts", type=int, nargs="+", default=[0, 3, 4])
    command.add_argument("--mapping", default="")
    command.set_defaults(run=cmd_inject)

    command = commands.add_parser("render", parents=[common])
    command.add_argument("--patched", default="")
    command.add_argument("--mapping", default="")
    command.add_argument("--variant", default="zh")
    command.add_argument("--injected", action="store_true")
    command.set_defaults(run=cmd_render)

    command = commands.add_parser("patch", parents=[common])
    command.add_argument("--patched", type=Path)
    command.add_argument("--mapping", type=Path)
    command.set_defaults(run=cmd_patch)

    command = commands.add_parser("render-real", parents=[common])
    command.add_argument("--patched-dir", type=Path)
    command.add_argument("--mapping", type=Path)
    command.set_defaults(run=cmd_render_real)

    command = commands.add_parser("regress", parents=[common])
    command.add_argument("--patched", type=Path)
    command.add_argument("--mapping", type=Path)
    command.add_argument("--patched-dir", default="")
    command.set_defaults(run=cmd_regress)

    command = commands.add_parser("glyphsheet", parents=[common])
    command.add_argument("--patched", type=Path)
    command.add_argument("--mapping", type=Path)
    command.add_argument("--chars", nargs="*", default=[])
    command.set_defaults(run=cmd_glyphsheet)

    command = commands.add_parser("splice", help="拼接英文、日文与汉化预览")
    command.add_argument("--out", type=Path, default=argparse.SUPPRESS)
    command.set_defaults(run=cmd_splice)

    args = parser.parse_args(argv)
    if args.command is None:
        return run_preview(show=not args.no_open, output=args.out)
    if args.command == "verify":
        return run_preview(verify=True, output=args.out)
    if args.command != "splice":
        args.components = args.components or args.out / "components"
    if args.command == "render-real":
        args.patched_dir = args.patched_dir or args.out / "pack_input"
    if args.command in {"patch", "regress", "glyphsheet", "render-real"} or getattr(args, "injected", False):
        if args.command != "render-real":
            args.patched = args.patched or args.out / "component4.patched.bin"
        args.mapping = args.mapping or args.out / "glyphs.json"
    return args.run(args)
