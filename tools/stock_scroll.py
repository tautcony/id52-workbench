"""Renderer for the stock ID-52 vertical menu scrollbar.

Geometry and colors come from the original C1/C4 resource tables. The positions
mirror FUN_fff12f6d and its piecewise integer interpolation helper
FUN_fffebf0ba, checked against the official SET (2/3) screen.
"""

from __future__ import annotations

import struct

import id52_zh_proto as proto


SCROLL_RECT_ROLES = {
    "full": 0x551,       # (310, 40, 318, 278), SET display-sized list
    "short_top": 0x552,  # (310, 40, 318, 238)
    "short_bottom": 0x553,  # (310, 80, 318, 278)
}
COLOR_TABLE = 0x41790
COLOR_GROUP_STRIDE = 0x0BBC


def _style_color(c1: bytes, group: int, color_index: int) -> tuple[int, int, int]:
    value = struct.unpack_from(">H", c1,
                               COLOR_TABLE + group * COLOR_GROUP_STRIDE + color_index * 2)[0]
    return proto.rgb565_to_rgb888(value)


def _fill_rgb(canvas, x0: int, y0: int, x1: int, y1: int,
              color: tuple[int, int, int]) -> None:
    """Fill inclusive coordinates with a stock palette color."""
    for y in range(max(0, y0), min(canvas.height, y1 + 1)):
        for x in range(max(0, x0), min(canvas.width, x1 + 1)):
            canvas.set_rgb(x, y, color)


def scrollbar_layout(c1: bytes, scroll_state: tuple[int, int],
                     rect_role: int = SCROLL_RECT_ROLES["full"]) -> dict:
    """Return stock inclusive rectangles for ``(current page, total pages)``.

    The caller should omit the scrollbar for an unpaginated screen such as
    TIME SET's 1/1 page. Stock menu callers invoke the painter only when the
    total page count exceeds one.
    """
    current_page, total_pages = scroll_state
    if total_pages < 2 or not 1 <= current_page <= total_pages:
        raise ValueError("scroll_state must be a valid page in a multi-page menu")
    left, top, right, bottom = struct.unpack_from(">4h", c1,
                                                  proto.UI_RECT_TABLE + rect_role * 8)
    thumb_height = max(11, (((total_pages >> 1) + bottom - 17 - top) // total_pages))
    # FUN_fff12f6d passes knots [0, pages - 1] and [0, doubled travel] to
    # FUN_fffebf0ba, which linearly interpolates at current_page - 1. The caller
    # then converts the doubled result with (result + 1) >> 1.
    doubled_travel = (bottom - (thumb_height + 17) - top) * 2
    scaled = ((current_page - 1) * doubled_travel) // (total_pages - 1)
    offset = (scaled + 1) // 2
    thumb_top = top + offset + 9
    thumb_bottom = top + offset + thumb_height + 8
    return {
        "rect_role": f"0x{rect_role:03x}",
        "bounds_inclusive": [left, top, right, bottom],
        "current_page": current_page,
        "total_pages": total_pages,
        "thumb_height_px": thumb_height,
        "layers": [
            {"name": "top_cap", "role": "0x00e", "xy": [left + 1, top]},
            {"name": "top_edge", "rect": [left + 1, top + 9, right, top + 9], "color_index": "0x16"},
            {"name": "track", "rect": [left + 1, top + 10, right, bottom - 10], "color_index": "0x15"},
            {"name": "thumb_top_edge", "rect": [left + 1, thumb_top, right, thumb_top], "color_index": "0x16"},
            {"name": "thumb", "rect": [left + 1, thumb_top + 1, right, thumb_bottom - 1], "color_index": "0x17"},
            {"name": "thumb_bottom_edge", "rect": [left + 1, thumb_bottom, right, thumb_bottom], "color_index": "0x16"},
            {"name": "bottom_edge", "rect": [left + 1, bottom - 9, right, bottom - 9], "color_index": "0x16"},
            {"name": "bottom_cap", "role": "0x00f", "xy": [left + 1, bottom - 8]},
        ],
    }


def draw_scrollbar(canvas, c1: bytes, c4: bytes,
                   scroll_state: tuple[int, int],
                   rect_role: int = SCROLL_RECT_ROLES["full"],
                   palette_group: int = 0) -> dict:
    """Draw the stock scrollbar and return an auditable layout report."""
    layout = scrollbar_layout(c1, scroll_state, rect_role)
    bounds = layout["bounds_inclusive"]
    left, top, right, bottom = bounds

    # FUN_fff12f6d first clears the full frame with color 0x16, then draws the
    # end caps and the track/thumb from the three C1 style entries.
    _fill_rgb(canvas, left, top, right + 1, bottom, _style_color(c1, palette_group, 0x16))
    for layer in layout["layers"]:
        if "role" in layer:
            role = int(layer["role"], 0)
            proto.blit_stock_image(canvas, proto.stock_image(c1, c4, role), *layer["xy"])
        else:
            x0, y0, x1, y1 = layer["rect"]
            _fill_rgb(canvas, x0, y0, x1, y1,
                      _style_color(c1, palette_group, int(layer["color_index"], 0)))
    layout["stock_palette_group"] = palette_group
    return layout
