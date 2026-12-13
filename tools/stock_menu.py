"""Evidence-based renderer for stock ID-52 SET menu layers."""

from __future__ import annotations

import struct

import id52_zh_proto as proto
from stock_scroll import draw_scrollbar
from stock_menu_text import (TITLE_FONT, TITLE_ORIGIN, ROW_FONT, ROW_PITCH,
                             NORMAL_RAMP, SELECTED_RAMP, TITLE_RAMP,
                             PAGE_COUNTER_FONT, PAGE_COUNTER_ORIGIN,
                             PAGE_COUNTER_RAMP)

PAGE_W, PAGE_H = 320, 280
HEADER_IMAGE_ROLE = 0x12
SELECTION_IMAGE_ROLE = 0x10
NORMAL_ARROW_ROLE = 0x0B
SELECTED_ARROW_ROLE = 0x0C
ROW_TOP = 40
ROW_RECT_SINGLE = 0x554
ROW_RECT_MULTI = 0x55A
ROW_TEXT_ROLE_SINGLE = 0x579
ROW_TEXT_ROLE_MULTI = 0x57B
SEPARATOR_SINGLE = 0x184F8
SEPARATOR_MULTI = 0x18520
PALETTE_WORD_TABLE = 0x41790
THEMED_IMAGE_ROLE_TABLE = 0x41C5C
OUTER_FRAME_RECT_OFFSET = 0x18320
HEADER_RULE_RECT_OFFSET = 0x18338
HEADER_TEXTURE_RECT_OFFSET = 0x18358


def _color_word(c1: bytes, index: int, group: int = 0) -> tuple[int, int, int]:
    val = struct.unpack_from(">H", c1, PALETTE_WORD_TABLE + group * 0xBBC + index * 2)[0]
    return proto.rgb565_to_rgb888(val)


def _fill(canvas, rect, color):
    x0, y0, x1, y1 = rect
    for y in range(max(0, y0), min(canvas.height, y1 + 1)):
        for x in range(max(0, x0), min(canvas.width, x1 + 1)):
            canvas.set_rgb(x, y, color)


def _outline(canvas, rect, color):
    x0, y0, x1, y1 = rect
    _fill(canvas, (x0, y0, x1, y0), color)
    _fill(canvas, (x0, y1, x1, y1), color)
    _fill(canvas, (x0, y0, x0, y1), color)
    _fill(canvas, (x1, y0, x1, y1), color)


def _rect(c1: bytes, role: int):
    return struct.unpack_from(">4h", c1, proto.UI_RECT_TABLE + role * 8)


def _image_meta(c1: bytes, c4: bytes, role: int, theme: int = 0):
    table_offset = THEMED_IMAGE_ROLE_TABLE + theme * 0xBBC + role * 4
    image_id = struct.unpack_from(">I", c1, table_offset)[0]
    width, height, _ = proto.stock_image(c1, c4, role)
    image_table = (proto.IMG_TABLE_LOW if image_id <= 0x25 else proto.IMG_TABLE_HIGH) + image_id * 8
    _, _, ptr = struct.unpack_from(">HHI", c4, image_table)
    return {"role": role, "image_id": image_id, "table_offset": image_table,
            "component4_table_offset": image_table,
            "bitmap_offset": ptr - proto.RESOURCE_BASE, "width": width, "height": height,
            "role_table_offset": table_offset}


def _tile(canvas, image, x, y, width, height=None):
    source_w, source_h, raw = image
    draw_h = min(source_h, height) if height is not None else source_h
    for dy in range(draw_h):
        for dx in range(width):
            value = struct.unpack_from(">H", raw,
                                       (dy * source_w + (dx % source_w)) * 2)[0]
            canvas.set_rgb(x + dx, y + dy, proto.rgb565_to_rgb888(value))


def render_stock_menu(c1: bytes, c4: bytes, fonts: list[dict], title_codes: list[int],
                      rows: list[tuple[str, list[int]]], *, title_font: int = TITLE_FONT,
                      row_font: int = ROW_FONT, selected: int | None = 0,
                      page_counter_codes: list[int] | None = None,
                      scroll_state: tuple[int, int] | None = None,
                      scroll_rect_role: int = 0x551,
                      row_icons: list[dict] | None = None,
                      palette_group: int = 0,
                      reference_name: str | None = None) -> tuple[bytes, dict]:
    """Render proven stock layers; rows are ``(label, encoded glyph codes)``.

    ``row_icons`` entries may specify ``{"role": int, "xy": [x,y]}`` for real
    firmware image roles. The renderer never invents icon pixels.
    """
    if len(rows) > 6:
        raise ValueError("the stock SET viewport displays at most six rows")
    if selected is not None and not 0 <= selected < len(rows):
        raise ValueError("selected row is outside the visible rows")
    if scroll_state is not None and scroll_state[1] <= 1:
        raise ValueError("scrollbar is only present when total pages exceeds one")

    canvas = proto.Canvas(PAGE_W, PAGE_H, "#000000")
    # Firmware clears the screen using themed word 0x12, then draws the title texture.
    bg = _color_word(c1, 0x12, palette_group)
    outer_frame_rect = struct.unpack_from(">4h", c1, OUTER_FRAME_RECT_OFFSET)
    header_rule_rect = struct.unpack_from(">4h", c1, HEADER_RULE_RECT_OFFSET)
    header_rect = struct.unpack_from(">4h", c1, HEADER_TEXTURE_RECT_OFFSET)
    _fill(canvas, outer_frame_rect, bg)
    frame_color = _color_word(c1, 0x11, palette_group)
    _outline(canvas, outer_frame_rect, frame_color)
    _fill(canvas, header_rule_rect, frame_color)
    header = proto.stock_image(c1, c4, HEADER_IMAGE_ROLE)
    _tile(canvas, header, header_rect[0], header_rect[1],
          header_rect[2] - header_rect[0] + 1, header_rect[3] - header_rect[1] + 1)
    title = proto.draw_run(canvas, c4, fonts[title_font], title_codes,
                           *TITLE_ORIGIN, PAGE_W - TITLE_ORIGIN[0], 40,
                           palette=proto.stock_palette(c1, TITLE_RAMP))

    multi = scroll_state is not None
    row_base = ROW_RECT_MULTI if multi else ROW_RECT_SINGLE
    line_base = SEPARATOR_MULTI if multi else SEPARATOR_SINGLE
    row_reports = []
    rectangle_fills = [
        {"name": "screen_clear", "source": "C1 rectangle + palette word 0x12",
         "rect": list(outer_frame_rect), "word_index": "0x12",
         "offset": PALETTE_WORD_TABLE + palette_group * 0xBBC + 0x12 * 2},
        {"name": "outer_frame", "source": "C1 rectangle + palette word 0x11",
         "rect": list(outer_frame_rect), "word_index": "0x11",
         "offset": PALETTE_WORD_TABLE + palette_group * 0xBBC + 0x11 * 2,
         "mode": "outline"},
        {"name": "header_rule", "source": "C1 rectangle + palette word 0x11",
         "rect": list(header_rule_rect), "word_index": "0x11",
         "offset": PALETTE_WORD_TABLE + palette_group * 0xBBC + 0x11 * 2},
    ]
    for i, (label, codes) in enumerate(rows):
        rect_role = row_base + i
        rect = _rect(c1, rect_role)
        _fill(canvas, rect, bg)
        rectangle_fills.append({"name": "row_fill", "source": "C1 UI rect + palette word 0x12",
                                "role": f"0x{rect_role:03x}", "rect": list(rect),
                                "word_index": "0x12",
                                "offset": PALETTE_WORD_TABLE + palette_group * 0xBBC + 0x12 * 2})
        if selected == i:
            sr_role = 0x575 if multi else 0x574
            sx, sy, ex, ey = struct.unpack_from(">4h", c1, proto.UI_RECT_TABLE + sr_role * 8)
            x0, y0, _, _ = rect
            sel_rect = (x0 + sx, y0 + sy, x0 + ex, y0 + ey)
            _tile(canvas, proto.stock_image(c1, c4, SELECTION_IMAGE_ROLE),
                  sel_rect[0], sel_rect[1], sel_rect[2] - sel_rect[0] + 1,
                  sel_rect[3] - sel_rect[1] + 1)
        # Menu text geometry is independently matched to the stock TIME SET screen.
        parent_x, parent_y = 1, ROW_TOP + i * ROW_PITCH
        text_role = ROW_TEXT_ROLE_MULTI if multi else ROW_TEXT_ROLE_SINGLE
        tx, ty, budget, text_h = proto.row_text_rect(c1, parent_x, parent_y, text_role)
        palette = proto.stock_palette(c1, SELECTED_RAMP if selected == i else NORMAL_RAMP)
        text = proto.draw_run(canvas, c4, fonts[row_font], codes, tx, ty, budget, ty + text_h,
                              palette=palette)
        arrow_role = SELECTED_ARROW_ROLE if selected == i else NORMAL_ARROW_ROLE
        arrow_rect_role = 0x581 if multi else 0x580
        arrow_local = _rect(c1, arrow_rect_role)
        ax, ay = parent_x + arrow_local[0], parent_y + arrow_local[1]
        arrow = proto.stock_image(c1, c4, arrow_role)
        proto.blit_stock_image(canvas, arrow, ax, ay)
        row_reports.append({"label": label, "rect_role": f"0x{rect_role:03x}",
                            "rect": list(rect), "text_origin": [tx, ty],
                            "text_origin_px": [tx, ty],
                            "text_rect_role": f"0x{text_role:03x}",
                            "text": text, "selected": selected == i,
                            "arrow": {"role": arrow_role, "xy": [ax, ay]}})

    # Separators are C1 rect fills using stock palette word 0x18.
    separators = []
    for i in range(5):
        line = struct.unpack_from(">4h", c1, line_base + i * 8)
        _fill(canvas, line, _color_word(c1, 0x18, palette_group))
        separators.append(list(line))
        rectangle_fills.append({"name": "separator", "source": "C1 separator rect + palette word 0x18",
                                "rect": list(line), "word_index": "0x18",
                                "offset": PALETTE_WORD_TABLE + palette_group * 0xBBC + 0x18 * 2})

    icon_layers = []
    for layer in row_icons or []:
        role, (x, y) = int(layer["role"]), layer["xy"]
        proto.blit_stock_image(canvas, proto.stock_image(c1, c4, role), x, y)
        icon_layers.append({**_image_meta(c1, c4, role), "xy": list(layer["xy"])})

    counter = None
    if page_counter_codes:
        counter = proto.draw_run(canvas, c4, fonts[PAGE_COUNTER_FONT], page_counter_codes,
                                 *PAGE_COUNTER_ORIGIN, 31, 39,
                                 palette=proto.stock_palette(c1, PAGE_COUNTER_RAMP))
    scroll = draw_scrollbar(canvas, c1, c4, scroll_state, scroll_rect_role,
                            palette_group) if scroll_state else None
    layers = [_image_meta(c1, c4, HEADER_IMAGE_ROLE),
              _image_meta(c1, c4, SELECTION_IMAGE_ROLE),
              _image_meta(c1, c4, NORMAL_ARROW_ROLE),
              _image_meta(c1, c4, SELECTED_ARROW_ROLE)]
    layers.extend(icon_layers)
    if scroll:
        for layer in scroll["layers"]:
            if "role" in layer:
                role = int(layer["role"], 0)
                layers.append(_image_meta(c1, c4, role))
    return canvas.png(), {
        "title": title, "rows": row_reports, "page_counter": counter,
        "separators": {"source": "C1 rectangle table + palette word 0x18",
                       "table_offset": line_base, "rects": separators},
        "scrollbar": scroll,
        "stock_resources": {
            "background": {"source": "C1 palette", "word_index": "0x12",
                           "ramp": None,
                           "palette_group": palette_group,
                           "offset": PALETTE_WORD_TABLE + palette_group * 0xBBC + 0x12 * 2,
                           "rgb": list(bg)},
            "header_texture": {"source": "C1 themed image role", "role": HEADER_IMAGE_ROLE,
                               **_image_meta(c1, c4, HEADER_IMAGE_ROLE)},
            "layers": layers,
            "palette_group": palette_group,
            "rect_fills": rectangle_fills,
        },
        "coordinates": {"size": [PAGE_W, PAGE_H], "title_font": title_font,
                        "title_origin": list(TITLE_ORIGIN),
                        "title_origin_px": list(TITLE_ORIGIN), "row_font": row_font,
                        "row_pitch": ROW_PITCH, "first_row_top": ROW_TOP,
                        "layout_basis": "stock resource tables + TIME SET text match"},
        "stock_frame": {"source": "C1 rect + palette word 0x11",
                        "outer_rect": list(outer_frame_rect),
                        "outer_rect_offset": OUTER_FRAME_RECT_OFFSET,
                        "header_rule_rect": list(header_rule_rect),
                        "header_rule_rect_offset": HEADER_RULE_RECT_OFFSET,
                        "palette_offset": PALETTE_WORD_TABLE + palette_group * 0xBBC + 0x11 * 2,
                        "rgb": list(frame_color)},
        "header_texture_rect": {"source": "C1 display rectangle",
                                 "offset": HEADER_TEXTURE_RECT_OFFSET,
                                 "rect": list(header_rect)},
        "unresolved_layers": [],
        "reference_name": reference_name,
    }
