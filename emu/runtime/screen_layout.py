"""Classify LCD layouts from framebuffer pixels, without firmware or RAM access."""

from struct import unpack_from
from zlib import crc32

# Optional visual names for known 32x32 ST7796S menu icons (CRC covers only
# the central 32x32 pixels, excluding focus border and caption). Unknown icons
# keep their slot and cursor position with label=None.
_ICONS = {
    0x22FD83DE: "VOICE", 0x1006EF4E: "RECORD", 0xB82E913C: "FM RADIO",
    0x88885867: "SCOPE", 0xA45AEAF9: "CD", 0x329B6C6E: "DV GW",
    0xA09EF8FA: "PICTURE", 0x9C38B808: "GPS", 0xB3267576: "SET",
    0xB6C0B632: "MEMORY",
}

_ST7796S_W = 320
_ST7796S_H = 280
_MONO_W = 128
_MONO_H = 104
_MONO_OX = 32
_MONO_OY = 36
_MONO_SCALE = 2
_MONO_ON = b"\x00\x00"


def _blue(frame: bytes, x: int, y: int) -> bool:
    p = unpack_from(">H", frame, (_ST7796S_W * y + x) * 2)[0]
    return (p & 31) > max((p >> 11) + 10, ((p >> 6) & 31) + 4)


def _bar(frame: bytes, y: int, left: int = 0, right: int = _ST7796S_W) -> bool:
    start = (_ST7796S_W * y + left) * 2
    return frame[start:start + 2] * (right - left) == frame[start:(_ST7796S_W * y + right) * 2]


def _box_has_content(frame: bytes, x0: int, y0: int, x1: int, y1: int) -> bool:
    """Return True if the rectangle contains at least two distinct RGB565 pixel values."""
    base = frame[(_ST7796S_W * y0 + x0) * 2:(_ST7796S_W * y0 + x0) * 2 + 2]
    width = x1 - x0
    expected = base * width
    for y in range(y0, y1, 2):
        start = (_ST7796S_W * y + x0) * 2
        if frame[start:start + width * 2] != expected:
            return True
    return False


def _count_rows(frame: bytes, y_start: int, step: int, count: int, x0: int, x1: int, cursor: int) -> int:
    """Count populated list/popup rows from top, always at least covering cursor."""
    populated = 0
    for i in range(count):
        y0 = y_start + step * i
        if _box_has_content(frame, x0, y0, x1, y0 + 28):
            populated = i + 1
    return max(populated, cursor)


def _grid(frame: bytes, cursor: int) -> dict:
    labels: list[str | None] = []
    for y in (55, 134, 213):
        for x in (38, 144, 250):
            offset = (_ST7796S_W * y + x) * 2
            tile = b"".join(frame[i:i + 64] for i in range(offset, offset + 32 * 640, 640))
            if tile == tile[:2] * 1024:
                labels.append(None)
            else:
                labels.append(_ICONS.get(crc32(tile)))
    # Trim trailing empty slots past the cursor.
    empty_mask = []
    for y in (55, 134, 213):
        for x in (38, 144, 250):
            offset = (_ST7796S_W * y + x) * 2
            tile = b"".join(frame[i:i + 64] for i in range(offset, offset + 32 * 640, 640))
            empty_mask.append(tile == tile[:2] * 1024)
    while len(labels) > cursor and empty_mask[len(labels) - 1]:
        labels.pop()
    return dict(kind="grid", title="MENU", cursor=cursor, labels=labels)


def dialog_bounds(frame: bytes) -> tuple[int, int, int, int] | None:
    """Find the full-width inset double frame used by modal messages."""
    if len(frame) != _ST7796S_W * _ST7796S_H * 2:
        return None
    stride = _ST7796S_W * 2
    left, right = 10, _ST7796S_W - 10
    middle = (_ST7796S_H // 2) * stride + left * 2
    edge = frame[middle:middle + 2]
    # Two outer pixels, a contrasting gap and the inner rule on both sides.
    if frame[middle + 4:middle + 6] == edge:
        return None

    def sides(y):
        row = y * stride
        return (frame[row + left * 2:row + left * 2 + 4] == edge * 2
                and frame[row + right * 2 - 4:row + right * 2] == edge * 2)

    top = bottom = _ST7796S_H // 2
    if not sides(top):
        return None
    while top > 0 and sides(top - 1):
        top -= 1
    while bottom < _ST7796S_H - 1 and sides(bottom + 1):
        bottom += 1
    if bottom - top < 40 or top < 1 or bottom == _ST7796S_H - 1:
        return None
    if not all(_bar(frame, y, left, right) for y in (top, top + 1, bottom - 1, bottom)):
        return None
    return left + 5, top + 5, right - 5, bottom - 5


def _classify_st7796s(frame: bytes) -> dict:
    if len(frame) != _ST7796S_W * _ST7796S_H * 2:
        return {}
    if frame == frame[:2] * (_ST7796S_W * _ST7796S_H):
        return dict(kind="blank", title="空白屏")
    # Full-width separators distinguish the 40px title bar from the 24px status bar.
    if _bar(frame, 39) and frame[39 * 640:40 * 640] != frame[40 * 640:41 * 640]:
        for i, y in enumerate((43, 122, 202)):
            for j, x in enumerate((54, 160, 266)):
                if all(_blue(frame, x + dx, y) for dx in (-32, 0, 32)) and not _blue(frame, x, y + 4):
                    return _grid(frame, 3 * i + j + 1)
        for i in range(6):
            y = 43 + 40 * i
            if all(_blue(frame, x, y) for x in (6, 150, 290)):
                cursor = i + 1
                item_count = _count_rows(frame, 46, 40, 6, 8, 296, cursor)
                return dict(kind="list", title="菜单列表", cursor=cursor, item_count=item_count)
        if all(_blue(frame, x, 144) for x in (145, 160, 175)):
            return dict(kind="editor", title="数值编辑")
        return dict(kind="detail", title="详情")
    for i in range(6):
        if all(_blue(frame, x, 23 + 40 * i) for x in (20, 150, 285)):
            cursor = i + 1
            item_count = _count_rows(frame, 26, 40, 6, 24, 284, cursor)
            return dict(kind="popup", title="QUICK", cursor=cursor, item_count=item_count)
    if _bar(frame, 23) and frame[23 * 640:24 * 640] != frame[24 * 640:25 * 640]:
        return dict(kind="main", title="主屏")
    return {}


def _mono_rows(frame: bytes) -> list[list[int]]:
    """Sample the 128x104 1-bit monochrome area from a 320x280 RGB565 frame."""
    rows: list[list[int]] = []
    for y in range(_MONO_H):
        fy = _MONO_OY + y * _MONO_SCALE
        base = (fy * _ST7796S_W + _MONO_OX) * 2
        row = [1 if frame[base + x * 4:base + x * 4 + 2] == _MONO_ON else 0 for x in range(_MONO_W)]
        rows.append(row)
    return rows


def _classify_id50_mono(frame: bytes) -> dict:
    if len(frame) != _ST7796S_W * _ST7796S_H * 2:
        return {}
    rows = _mono_rows(frame)
    ink = [sum(r) for r in rows]
    total_ink = sum(ink)
    if total_ink == 0 or total_ink == _MONO_W * _MONO_H:
        return dict(kind="blank", title="空白屏")
    # Titled screens draw a full-width horizontal divider at y=12.
    if ink[12] >= 120 and ink[11] < 60 and ink[13] < 60:
        # 6-row menu list: selected row is a 15px inverted dark band starting at y=14+15*i.
        for i in range(6):
            y0 = 14 + 15 * i
            y1 = min(y0 + 15, _MONO_H)
            dark_rows = sum(1 for y in range(y0, y1) if ink[y] >= 80)
            if dark_rows >= 10:
                cursor = i + 1
                populated = 0
                for j in range(6):
                    ry0 = 14 + 15 * j
                    ry1 = min(ry0 + 15, _MONO_H)
                    if sum(sum(rows[y][:120]) for y in range(ry0, ry1)) > 0:
                        populated = j + 1
                return dict(kind="list", title="菜单列表", cursor=cursor, item_count=max(populated, cursor))
        # 2x2 MENU icon grid: selected tile has thick top/bottom border lines (~56..60px).
        tile_boxes = (
            (15, 53, 2, 62),
            (15, 53, 66, 126),
            (56, 94, 2, 62),
            (56, 94, 66, 126),
        )
        for idx, (yt, yb, x0, x1) in enumerate(tile_boxes):
            top_bar = sum(rows[yt][x0:x1]) >= 50 or sum(rows[yt + 1][x0:x1]) >= 50
            bot_bar = sum(rows[yb][x0:x1]) >= 50 or sum(rows[yb + 1][x0:x1]) >= 50
            if top_bar and bot_bar:
                cursor = idx + 1
                populated = 0
                for j, (ty0, ty1, tx0, tx1) in enumerate(tile_boxes):
                    if sum(sum(rows[y][tx0 + 4:tx1 - 4]) for y in range(ty0 + 4, ty1 - 4)) > 0:
                        populated = j + 1
                return dict(kind="grid", title="MENU", cursor=cursor, item_count=max(populated, cursor))
        return dict(kind="detail", title="详情")
    # Main screen draws a full-width status bar divider at y=8.
    if ink[8] >= 120 and ink[7] < 60 and ink[9] < 60:
        return dict(kind="main", title="主屏")
    return {}


def classify(frame: bytes, lcd_kind: str = "st7796s") -> dict:
    """Classify screen layout purely from the LCD framebuffer and controller type."""
    if lcd_kind == "id50-mono":
        return _classify_id50_mono(frame)
    return _classify_st7796s(frame)
