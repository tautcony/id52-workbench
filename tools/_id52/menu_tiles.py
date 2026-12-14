"""ID-52E 1.27 九宫格菜单日文标签，RGB565、两套主题、两种选中状态。"""

import struct

from . import dat, text
from .preview import IMG_TABLE_HIGH

LABELS = ("语音发送", "语音备忘", "收音机", "存储管理", "接收历史",
          "DV网关", None, "设置", "图片传输", "频谱")


def tile_offset(data, image_id):
    w, h, ptr = struct.unpack_from(">HHI", data, IMG_TABLE_HIGH + image_id * 8)
    offset = ptr - dat.RESOURCE_BASE
    if (w, h) != (106, 24) or not 0 <= offset <= len(data) - w * h * 2:
        raise ValueError(f"主菜单标签资源异常：{image_id}")
    return offset


def render(data, font, mapping):
    result = bytearray(data)
    for first, background, foreground in ((347, 0xffff, 0x2945), (735, 0, 0xbdf7)):
        ramp = [sum((((foreground >> shift & mask) * (15 - level)
                      + (background >> shift & mask) * level + 7) // 15) << shift
                    for shift, mask in ((11, 31), (5, 63), (0, 31))) for level in range(16)]
        for state in (first, first + 10):
            # GPS 标签两侧为空，可复用同主题的选中框圆角。
            template = tile_offset(data, state + 6)
            for index, label in enumerate(LABELS):
                if not label:
                    continue
                dest = tile_offset(data, state + index)
                for y in range(24):
                    start = dest + y * 212
                    src = template + y * 212
                    edge = 14 if y < 18 else 26
                    fill = data[src + 26:src + 28] if y >= 18 else background.to_bytes(2, "big")
                    result[start + 8:start + 204] = (data[src + 8:src + edge] + fill * (106 - edge)
                                                 + data[src + 212 - edge:src + 204])
                encoded, missing = text.encode_zh(label, mapping)
                run = text.run_text(encoded, font, data)
                if missing or run["advance_px"] > 92:
                    raise ValueError(f"主菜单标签无法绘制：{label}")
                x = (106 - run["advance_px"]) // 2
                for event in run["events"]:
                    rows = dat.glyph_raster(font, data, int(event["code"], 16))
                    if not rows or len(rows) > 18:
                        raise ValueError(f"主菜单标签字形异常：{label}")
                    for y, row in enumerate(rows, (19 - len(rows)) // 2):
                        for dx, level in enumerate(row):
                            struct.pack_into(">H", result, dest + 2 * (106 * y + x + dx), ramp[level])
                    x += event["width_px"]
    return bytes(result)
