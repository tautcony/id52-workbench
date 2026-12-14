"""ID-52E 菜单字符解码、测宽、编码与字形注入。"""

from __future__ import annotations

from . import dat as core
from .dat import GLYPH_RECORD, RESOURCE_BASE

GLYPH_ALLOC = 0xD3808C                # IMAGE_TABLE.stop，紧跟图片表后的 0xFF 空洞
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


def rasterize(char: str, font_path: str, width: int, height: int, oversample: int = 8,
              fill: float = 0.98, contrast: tuple[float, float] = (0.25, 0.52),
              pixel_format: str = "gray4") -> dict:
    """按固件格式栅格化字形，高位优先，零值表示墨色。

    用“国”的墨迹框统一字面尺寸和基线，因为 Noto CJK 的行高包含较多留白。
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
                                fill=255, anchor="la", stroke_width=round(width * oversample * 0.0115))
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
    ink = sum(1 for level in values if level <= levels // 2)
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
            start = cursor + (4 - cursor % 4) % 4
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
