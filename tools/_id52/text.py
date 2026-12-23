"""ID-52E 菜单字符解码、测宽、编码与字形注入。"""

from __future__ import annotations

from functools import lru_cache

from emu.utils import glyph_map

from . import dat as core
from .dat import GLYPH_RECORD, RESOURCE_BASE

GLYPH_ALLOC = 0xD40000                # Unified NOR Pool 起点（64 KiB 对齐，前留 31.86 KiB 原厂安全缓冲）
USER_AREA = 0xE040                    # JIS 外字区起点，也是字体记录里的第三段区间


def is_lead_byte(byte: int) -> bool:
    """0xffe98051 判定：0x81..0x9F 或 0xE0..0xEF 为双字节前导。"""
    return 0x81 <= byte <= 0x9F or 0xE0 <= byte < 0xF0


def decode_next(buffer: bytes, index: int, mode: int = 1) -> tuple[int | None, int]:
    """按 0xFFF10F3A 解码，返回码值和消耗的字节数。

    汉化沿用日文显示分支的直通模式，保留汉字外字码位的两个字节。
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
    """按 0xFFF122A3 累加描述符宽度。缺少描述符的字符贡献零宽。"""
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


def is_hanzi(char: str) -> bool:
    """中文词表里的汉字；标点、拉丁字母与数字仍走原有编码。"""
    codepoint = ord(char)
    return (0x3400 <= codepoint <= 0x4DBF or 0x4E00 <= codepoint <= 0x9FFF
            or 0xF900 <= codepoint <= 0xFAFF or 0x20000 <= codepoint <= 0x2FA1F)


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


def _pack_rows(rows: list[list[int]], width: int, bits: int) -> bytes:
    """将二维灰度矩阵按固件高位优先格式打包为字节流。"""
    levels = (1 << bits) - 1
    packed = bytearray()
    per_byte = 8 // bits
    for row in rows:
        for x in range(0, width, per_byte):
            byte = 0
            for slot in range(per_byte):
                pixel = row[x + slot] if x + slot < width else levels
                byte |= pixel << (8 - bits * (slot + 1))
            packed.append(byte)
    return bytes(packed)


@lru_cache(maxsize=16)
def _face_metrics(font_path, width, height, oversample, fill):
    from PIL import ImageFont

    ref_chars = "国永储显"
    stroke_k = 0.008

    chosen, best = 12, None
    for size in range(10, 32):
        tf = ImageFont.truetype(font_path, size)
        sw = round(width * stroke_k)
        bbs = [tf.getbbox(c, anchor="la", stroke_width=sw) for c in ref_chars]
        uy0 = min(b[1] for b in bbs)
        uy1 = max(b[3] for b in bbs)
        delta = abs((uy1 - uy0) - height)
        if best is None or delta < best:
            chosen, best = size, delta

    size = chosen * oversample
    font = ImageFont.truetype(font_path, size)
    sw = round(width * oversample * stroke_k)
    bbs = [font.getbbox(c, anchor="la", stroke_width=sw) for c in ref_chars]
    ux0 = min(b[0] for b in bbs)
    uy0 = min(b[1] for b in bbs)
    ux1 = max(b[2] for b in bbs)
    uy1 = max(b[3] for b in bbs)
    box_h = (uy1 - uy0) / fill
    box_w = box_h * (width / height)
    cx = (ux0 + ux1) / 2
    cy = (uy0 + uy1) / 2

    return font, chosen, sw, box_w, box_h, cx, cy


def rasterize(char: str, font_path: str, width: int, height: int, oversample: int = 8,
              fill: float = 0.96, contrast: tuple[float, float] = (0.08, 0.84),
              pixel_format: str = "gray4") -> dict:
    """按固件格式栅格化字形，高位优先，零值表示墨色。

    用代表性汉字并集框统一字面尺寸、基线与 1:1 比例，避免高宽比拉伸或裁剪高窄字。
    """
    from PIL import Image, ImageDraw

    if pixel_format not in ("gray2", "gray4"):
        raise ValueError(f"不支持的字形像素格式: {pixel_format}")
    font, chosen, sw, box_w, box_h, cx, cy = _face_metrics(font_path, width, height, oversample, fill)
    pad = 64
    cw_px = int(box_w + 2 * pad)
    ch_px = int(box_h + 2 * pad)
    ox = cw_px / 2 - cx
    oy = ch_px / 2 - cy
    crop_left = cw_px / 2 - box_w / 2
    crop_top = ch_px / 2 - box_h / 2

    canvas = Image.new("L", (cw_px, ch_px), 0)
    ImageDraw.Draw(canvas).text((ox, oy), char, font=font, fill=255, anchor="la", stroke_width=sw)
    image = canvas.crop((crop_left, crop_top, crop_left + box_w, crop_top + box_h)).resize(
        (width, height), Image.Resampling.LANCZOS)

    bits = 2 if pixel_format == "gray2" else 4
    levels = (1 << bits) - 1
    low, span = contrast
    values = []
    for y in range(height):
        for x in range(width):
            px = image.getpixel((x, y))
            assert isinstance(px, int | float)
            alpha = min(1.0, max(0.0, (px / 255 - low) / span))
            values.append(levels - min(levels, max(0, round(alpha * levels))))
    rows = [values[y * width:(y + 1) * width] for y in range(height)]
    packed = _pack_rows(rows, width, bits)
    ink = sum(1 for level in values if level <= levels // 2)
    return {"bitmap": packed, "ink_px": ink, "source_size_px": chosen,
            "rows": rows, "pixel_format": pixel_format}


def reference_metrics(font: dict, c4: bytes) -> tuple[int, int, int]:
    """统计同字体里原厂 JIS 一级汉字的众数 (width, top, height)，作为注入字形的单元格。"""
    heights = {}
    for code in range(0x889F, 0x9873):
        desc = descriptor(font, c4, code)
        if not desc or not desc[4]:
            continue
        key = (desc[0], desc[1], desc[3])
        heights[key] = heights.get(key, 0) + 1
    if not heights:
        for char in "日設背光":
            code = core.encode_sjis(char)
            if code is None:
                continue
            desc = descriptor(font, c4, code)
            if desc and desc[4]:
                key = (desc[0], desc[1], desc[3])
                heights[key] = heights.get(key, 0) + 1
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
           existing_mapping: dict[str, int] | None = None, *,
           redraw_hanzi: bool = False, progress=None) -> tuple[bytes, dict]:
    """所有点阵重新栅格化。全量构建允许替换同一汉字的原有码位，原型默认只用空槽。"""
    patched = bytearray(c4)
    candidates = [set(free_slots(font, c4, limit=None)) for font in fonts]
    shared = sorted(set.intersection(*candidates))
    # 为旧词表保留已分配的码位，使现有文本能继续回读。
    previous = existing_mapping or {}
    reserved = set(previous.values())
    if len(reserved) != len(previous):
        raise ValueError("已有映射含重复码位")
    unavailable = sorted(reserved.difference(shared))
    if unavailable:
        raise ValueError("已有码位不在所有目标字体的空槽交集中: " +
                         ", ".join(f"0x{code:04x}" for code in unavailable))
    available = [code for code in shared if (code & 0xff) >= 0x20 and code not in reserved]
    native = {}
    if redraw_hanzi:
        for char in chars:
            code = core.encode_sjis(char)
            if (char not in previous and is_hanzi(char) and code is not None
                    and all(zh_descriptor_pointer(font, c4, code) for font in fonts)):
                native[char] = code
    new_chars = [char for char in chars if char not in previous and char not in native]
    if len(available) < len(new_chars):
        raise ValueError(f"共用空槽不足：需新增 {len(new_chars)} 字，可用 {len(available)} 个")
    mapping = {char: previous[char] for char in chars if char in previous}
    mapping.update(native)
    mapping.update(zip(new_chars, available))

    if patched[GLYPH_ALLOC:GLYPH_ALLOC + 4096] != b"\xff" * 4096:
        raise ValueError(f"注入区 0x{GLYPH_ALLOC:x} 不是已擦除的 0xFF 空间")

    cursor = GLYPH_ALLOC
    allocation_end = 0xEFFFF0  # Bank 1 marker sector is reserved.
    records, total = {}, 0
    for font in fonts:
        width, top, height = reference_metrics(font, c4)
        pixel_format = font["pixel_format"]
        bits = 2 if pixel_format == "gray2" else 4
        levels = (1 << bits) - 1
        for index, char in enumerate(chars, 1):
            raster = rasterize(char, font_path, width, height, pixel_format=pixel_format)
            rows = raster["rows"]
            non_empty = [idx for idx, row in enumerate(rows) if any(v < levels for v in row)]
            if non_empty:
                first, last = non_empty[0], non_empty[-1]
                rows = rows[first:last + 1]
                glyph_top = top + first
                glyph_height = last - first + 1
                bitmap = _pack_rows(rows, width, bits)
            else:
                glyph_top = top
                glyph_height = height
                bitmap = raster["bitmap"]
            start = cursor + (4 - cursor % 4) % 4
            expected_bytes = ((width * bits + 7) // 8) * glyph_height
            if len(bitmap) != expected_bytes:
                raise ValueError(f"{char} font {font['index']}: 点阵长度不符")
            if start < GLYPH_ALLOC or start + len(bitmap) > allocation_end:
                raise ValueError(f"{char} font {font['index']}: 点阵超出 Bank 1 分配区")
            if patched[cursor:start + len(bitmap)] != b"\xff" * (start + len(bitmap) - cursor):
                raise ValueError(f"{char} font {font['index']}: 点阵分配区已被占用")
            patched[start:start + len(bitmap)] = bitmap
            desc = GLYPH_RECORD.pack(
                width, glyph_top, font["line_height"] - glyph_top - glyph_height, glyph_height,
                RESOURCE_BASE + start)
            slot = mapping[char]
            descriptor_offset = None
            for lo, hi, group_start in font["groups"]:
                if lo <= slot <= hi:
                    offset = group_start + (slot - lo) * GLYPH_RECORD.size
                    if offset < 0 or offset + GLYPH_RECORD.size > GLYPH_ALLOC:
                        raise ValueError(f"{char} font {font['index']}: 描述符超出字库目录")
                    if char not in native and any(patched[offset:offset + GLYPH_RECORD.size]):
                        raise ValueError(f"{char} font {font['index']}: 空描述符槽已被占用")
                    patched[offset:offset + GLYPH_RECORD.size] = desc
                    descriptor_offset = offset
                    break
            if descriptor_offset is None:
                raise ValueError(f"{char} font {font['index']}: 共用码位不在字体目录内")
            records.setdefault(char, {})[font["index"]] = {
                "slot": f"0x{slot:04x}", "descriptor_offset": descriptor_offset,
                "bitmap_offset": start, "bitmap_bytes": len(bitmap),
                "width": width, "top": glyph_top, "height": glyph_height,
                "source_size_px": raster["source_size_px"], "ink_px": raster["ink_px"],
            }
            if pixel_format != "gray4":
                records[char][font["index"]]["pixel_format"] = pixel_format
            total += len(bitmap)
            cursor = start + len(bitmap)
            if progress:
                progress(f"字体 {font['index']} 字形", index, len(chars))
    result = {"mapping": {c: f"0x{v:04x}" for c, v in mapping.items()},
              "bytes_added": total, "alloc_base": GLYPH_ALLOC, "records": records}
    if redraw_hanzi:
        result["redrawn_native"] = sorted(native)
    if mapping:
        table = glyph_map.encode(mapping)
        start = (cursor + 3) & ~3
        end = start + len(table)
        if end > allocation_end or patched[cursor:end] != b"\xff" * (end - cursor):
            raise ValueError("Unicode 映射表超出字形分配区或覆盖已有资源")
        patched[start:end] = table
        result["unicode_map"] = {"offset": start, "size": len(table), "count": len(mapping)}
        cursor = end
    result.update({"alloc_end": cursor, "slot_intersection_count": len(shared)})
    return bytes(patched), result
