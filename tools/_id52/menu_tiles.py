"""ID-52E 1.27 九宫格与状态栏位图标签，RGB565、两套主题、两种选中状态。"""

import struct

from . import bitmaps, dat, text
from .preview import IMG_TABLE_HIGH


def tile_offset(data, image_id):
    w, h, ptr = struct.unpack_from(">HHI", data, IMG_TABLE_HIGH + image_id * 8)
    offset = ptr - dat.RESOURCE_BASE
    if (w, h) != (106, 24) or not 0 <= offset <= len(data) - w * h * 2:
        raise ValueError(f"主菜单标签资源异常：{image_id}")
    return offset


FIRST_IDS = (347, 357, 735, 745)
TILE = struct.Struct(">2544H")
CHANNELS = ((11, 31), (5, 63), (0, 31))


def _pixels(data, image_id):
    return TILE.unpack_from(data, tile_offset(data, image_id))


def _background(data, index):
    """用同一图标的英日标签互补倒影，被两版文字同时遮挡处取邻域插值。"""
    pairs = [(_pixels(data, 347 + index + delta), _pixels(data, 735 + index + delta))
             for delta in (0, -20)]
    layers = [list(pixels) for pixels in pairs[0]]
    missing = set()
    for pos in range(106, 19 * 106):
        y, x = divmod(pos, 106)
        # 1.27 的倒影位于中央 70 列，外侧仅有旧字的抗锯齿像素。
        if x < 18 or x >= 88:
            layers[0][pos], layers[1][pos] = 0xffff, 0
            continue
        # 浅底深字、深底浅字。绿通道有 6 位，背景的亮度差随倒影淡出而增加。
        contrast, light, dark = max(
            (((a[pos] >> 5) & 63) - ((b[pos] >> 5) & 63), a[pos], b[pos]) for a, b in pairs
        )
        if contrast >= 43 + y:
            layers[0][pos], layers[1][pos] = light, dark
        else:
            missing.add(pos)

    for pos in missing:
        neighbors = []
        for step in (-106, 106, -1, 1):
            for distance in range(1, 20):
                other = pos + step * distance
                if not 0 <= other < len(layers[0]) or (abs(step) == 1 and other // 106 != pos // 106):
                    break
                if other not in missing:
                    neighbors.append((other, 1 / distance ** 2))
                    break
        weight = sum(w for _, w in neighbors)
        for pixels in layers:
            pixels[pos] = sum(round(sum(((pixels[n] >> shift) & mask) * w for n, w in neighbors)
                                    / weight) << shift for shift, mask in CHANNELS)
    return layers


LABEL_W, LABEL_H = 106, 24
LABEL_FG_LIGHT = 0x2945
LABEL_FG_DARK = 0xBDF7
LABEL_BG_LIGHT = 0xFFFF
LABEL_BG_DARK = 0x0000


def _blend(bg, fg, level):
    return sum((((fg >> shift & mask) * (15 - level) + (bg >> shift & mask) * level + 7)
                // 15) << shift for shift, mask in CHANNELS)


def render_label_rgb565(data, font, label, *, dark=False, mapping=None):
    """用固件 font 3 渲染 106×24 主菜单标签，返回大端 RGB565 字节流。"""
    encoded, missing = text.encode_zh(label, mapping or {})
    run = text.run_text(encoded, font, data)
    if missing or run["advance_px"] > 96:
        raise ValueError(f"主菜单标签无法绘制：{label}")
    bg = LABEL_BG_DARK if dark else LABEL_BG_LIGHT
    fg = LABEL_FG_DARK if dark else LABEL_FG_LIGHT
    pixels = [bg] * (LABEL_W * LABEL_H)
    x = (LABEL_W - run["advance_px"]) // 2
    for event in run["events"]:
        code = int(event["code"], 16)
        glyph = dat.glyph_of(font, data, code)
        rows = dat.glyph_raster(font, data, code)
        if rows and glyph is not None:
            y0 = glyph["top"]
            if y0 + len(rows) > 21:
                raise ValueError(f"主菜单标签字形超界：{label}")
            for y, row in enumerate(rows, y0):
                for dx, level in enumerate(row):
                    if 0 <= x + dx < LABEL_W and 0 <= y < LABEL_H:
                        pixels[LABEL_W * y + x + dx] = _blend(pixels[LABEL_W * y + x + dx], fg, level)
        x += event["width_px"]
    return TILE.pack(*pixels)


def render_label_image(data, font, label, *, dark=False, mapping=None):
    """用固件 font 3 渲染 106×24 主菜单标签，返回 PIL RGB 图像。"""
    raw = render_label_rgb565(data, font, label, dark=dark, mapping=mapping)
    return bitmaps.rgb_image(raw, 0, LABEL_W, LABEL_H)


def render(data, font, mapping, labels):
    result = bytearray(data)
    for index, label in enumerate(labels):
        if not label:
            continue
        encoded, missing = text.encode_zh(label, mapping)
        run = text.run_text(encoded, font, data)
        if missing or run["advance_px"] > 92:
            raise ValueError(f"主菜单标签无法绘制：{label}")
        layers = _background(data, index)
        x = (106 - run["advance_px"]) // 2
        for event in run["events"]:
            rows = dat.glyph_raster(font, data, int(event["code"], 16))
            if not rows or len(rows) > 18:
                raise ValueError(f"主菜单标签字形异常：{label}")
            for y, row in enumerate(rows, (19 - len(rows)) // 2):
                for dx, level in enumerate(row):
                    pos = 106 * y + x + dx
                    for pixels, foreground in zip(layers, (0x2945, 0xbdf7)):
                        pixels[pos] = _blend(pixels[pos], foreground, level)
            x += event["width_px"]

        for pixels, first in zip(layers, (347, 735)):
            TILE.pack_into(result, tile_offset(data, first + index), *pixels)
            # GPS 的两张图仅选中框不同，取差异掩码，保留各图标原来的边框。
            normal = _pixels(data, first + 6)
            selected = _pixels(data, first + 16)
            frame = _pixels(data, first + 10 + index)
            for pos, (a, b) in enumerate(zip(normal, selected)):
                y, x = divmod(pos, 106)
                if a != b or y == 0 or y >= 19 or x < 4 or x >= 102:
                    pixels[pos] = frame[pos]
            TILE.pack_into(result, tile_offset(data, first + 10 + index), *pixels)
    return bytes(result)


def review_image(data):
    """从构建后的实际图像表拼出两套主题的普通和选中状态。"""
    from PIL import Image

    sheet = Image.new("RGB", (106 * len(FIRST_IDS), 79 * 10))
    for column, first in enumerate(FIRST_IDS):
        for row in range(10):
            for delta, y, height in ((20, 0, 55), (0, 55, 24)):
                image_id = first + row + delta
                w, h, ptr = struct.unpack_from(">HHI", data, IMG_TABLE_HIGH + image_id * 8)
                if (w, h) != (106, height):
                    raise ValueError(f"主菜单图像尺寸异常：{image_id}")
                image = bitmaps.rgb_image(data, ptr - dat.RESOURCE_BASE, w, h)
                sheet.paste(image, (106 * column, row * 79 + y))
    return sheet


def translations(catalog, words):
    values = words.get("bitmap_translations", {})
    if not isinstance(values, dict):
        raise ValueError("bitmap_translations 必须为对象")
    result = {}
    for key, pair in values.items():
        group = catalog["bitmap_texts"].get(key)
        if (not group or not isinstance(pair, list) or len(pair) != 2 or pair[0] != group["jp"]
                or not isinstance(pair[1], str) or not pair[1].strip() or not pair[1].isprintable()):
            raise ValueError(f"位图译文或原文不匹配：{key} {pair}")
        result[key] = pair[1]
    return result


def render_badges(data, catalog, labels, font_path):
    from PIL import Image, ImageDraw, ImageFont

    result = bytearray(data)
    for key, label in labels.items():
        group = catalog["bitmap_texts"][key]
        if group["layout"] == "menu":
            continue
        radio = group["layout"] == "radio"
        x, y, width, height = (3, 1, 65, 14) if radio else (23, 0, 127, 20)
        font = ImageFont.truetype(str(font_path), 52 if radio else 56)
        left, top, right, bottom = font.getbbox(label)
        w, h = (right - left + 3) // 4, (bottom - top + 3) // 4
        if w > width or h > height or not w or not h:
            raise ValueError(f"位图 {key} 译文超出 {width}×{height}：{label}")
        mask = Image.new("L", (width * 4, height * 4))
        dx = (width - w) // 2 if radio else 0
        ImageDraw.Draw(mask).text((dx * 4 - left, (height - h) // 2 * 4 - top),
                                  label, font=font, fill=255)
        mask = mask.resize((width, height), Image.Resampling.LANCZOS)
        for theme, image_id in enumerate(group["ids"]):
            row = catalog["bitmaps"][image_id]
            bg, fg = ((0x0a10, (0xffff, 0xe73c)[theme]) if radio else
                      ((0xffff, 0)[theme], (0x2945, 0xd69a)[theme]))
            offset = int(row["offset"], 16)
            for j in range(height):
                for i in range(width):
                    pos = offset + 2 * ((j + y) * row["width"] + i + x)
                    px = mask.getpixel((i, j))
                    level = int(px) if isinstance(px, (int, float)) else 0
                    pixel = _blend(bg, fg, 15 - round(level / 17))
                    struct.pack_into(">H", result, pos, pixel)
    return bytes(result)


def badge_review(original, patched, catalog):
    from PIL import Image

    ids = [i for group in catalog["bitmap_texts"].values() if group["layout"] != "menu"
           for i in group["ids"]]
    sheet = Image.new("RGB", (310, len(ids) * 24), "#8795a5")
    for n, image_id in enumerate(ids):
        row = catalog["bitmaps"][image_id]
        w, h = row["width"], row["height"]
        for column, data in enumerate((original, patched)):
            image = bitmaps.rgb_image(data, int(row["offset"], 16), w, h)
            sheet.paste(image, (column * 155 + (155 - w) // 2, n * 24 + 2))
    return sheet
