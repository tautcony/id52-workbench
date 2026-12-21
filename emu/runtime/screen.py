"""Universal semantic screen state from LCD layout and optional text capture."""

from emu.runtime.display_text import join_row
from emu.runtime.screen_layout import classify, dialog_bounds


def screen_state(session, frame=None):
    """Build a firmware-agnostic summary of the current emulator screen.

    Layer 1 (always available): hardware visibility, RF tuning, and LCD
    framebuffer layout classification (kind, cursor, item count).
    Layer 2 (when a compatible text renderer is detected): live drawn title,
    page indicator, menu item labels, and body lines.
    """
    visible = session.display_visible()
    source = "off" if not visible else ("layout+text" if session.display_text.active else "layout")
    result = dict(
        kind="unknown" if visible else "off",
        visible=visible,
        source=source,
        title=None,
        items=[],
        cursor=None,
        selected=None,
        lines=[],
        tuned_hz=list(session.rf.tuned),
    )
    if not visible:
        return result
    if frame is None:
        frame = session.lcd.frame_bytes()

    layout = classify(frame, lcd_kind=session.model.lcd_kind)
    item_count = layout.pop("item_count", 0)
    labels = layout.pop("labels", None)
    if layout:
        result.update(layout)

    live_frame = frame if session.lcd.total_frames > 0 else None
    rows = session.display_text.rows(live_frame)

    bounds = dialog_bounds(frame) if session.model.lcd_kind == "st7796s" else None
    if bounds:
        left, top, right, bottom = bounds
        result.update(kind="dialog", cursor=None, title=None)
        rows = {y: parts if y in (3, 19) else [(x, t) for x, t in parts if left <= x < right]
                for y, parts in rows.items() if top <= y <= bottom or y in (3, 19)}

    if result["kind"] == "grid":
        if labels is not None:
            result["items"] = [dict(label=t or None) for t in labels]
        elif item_count:
            result["items"] = [dict(label=None) for _ in range(item_count)]
        rows = {y: parts for y, parts in rows.items() if y <= 19}

    if result["kind"] in ("main", "popup"):
        popup = result["kind"] == "popup"
        for i in range(6):
            parts = rows.pop(22 + 40 * i, [])
            if popup and parts:
                while i >= len(result["items"]):
                    result["items"].append(dict(label=None))
                result["items"][i]["label"] = join_row(parts)
        if popup:
            while len(result["items"]) < item_count:
                result["items"].append(dict(label=None))
            rows = {y: parts for y, parts in rows.items() if y < 19 or y > 261}
    else:
        title = rows.pop(3, [])
        if title:
            result["title"] = join_row(title)
        if result["kind"] in ("unknown", "blank") and (title or rows):
            result["kind"] = "detail"
        if 19 in rows:
            page, sep, pages = join_row(rows[19]).partition("/")
            if sep and page.isdecimal() and pages.isdecimal() and 1 <= int(page) <= int(pages):
                result.update(page=int(page), pages=int(pages))
                rows.pop(19)

    if result["kind"] == "list":
        for i in range(6):
            parts = rows.pop(42 + i * 40, [])
            if parts:
                while i >= len(result["items"]):
                    result["items"].append(dict(label=None))
                result["items"][i]["label"] = join_row(parts)
        while len(result["items"]) < item_count:
            result["items"].append(dict(label=None))

    cursor = result["cursor"]
    if cursor and 1 <= cursor <= len(result["items"]):
        result["selected"] = result["items"][cursor - 1]

    if result["title"] == "GPS POSITION":
        compass = []
        for y in list(rows):
            if 40 <= y < 122:
                compass.extend(t for x, t in rows[y] if x < 90 and t in "NESW")
                rows[y] = [(x, t) for x, t in rows[y] if x >= 90 or t not in "NESW"]
        if compass:
            rows[120] = [(0, " ".join(c for c in "NESW" if c in compass))]
    if result["title"] == "GPS INFORMATION":
        satellites = []
        for y in list(rows):
            if 40 <= y < 205:
                satellites.extend(t for x, t in rows[y] if x < 180)
                rows[y] = [(x, t) for x, t in rows[y] if x >= 180]
        if satellites:
            rows[75] = [(0, " ".join(sorted(satellites)))]

    result["lines"] = [join_row(parts) for _, parts in sorted(rows.items()) if parts]
    return result
