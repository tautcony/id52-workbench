"""Observe a compatible RX text renderer before it rasterizes a string."""

import re
from struct import unpack_from

from emu.core import nor
from emu.utils import glyph_map

# PUSHM R6-R13 and the CC-RX glyph loop prologue, in RX fetch order.
# Matches uniquely across ID-52 (1.22–1.27, patched/ZH) and ID-52 PLUS firmwares.
_GLYPH_LOOP = bytes.fromhex("6e6d 60c0 660d ab85 ef4c ef3b ef2a ef19 efd8 d45002")
_W = 320
_H = 280


# Match whole firmware characters, including non-SJIS extension slots.
_DOUBLE_BYTE = re.compile(rb"[\x81-\x9f\xe0-\xef].", re.DOTALL)


def _decode(raw: bytes, mapping: dict[int, str]) -> str:
    parts = []
    start = 0
    if mapping:
        for match in _DOUBLE_BYTE.finditer(raw):
            char = mapping.get(int.from_bytes(match[0], "big"))
            if char is not None:
                parts.extend((raw[start:match.start()].decode("cp932", "replace"), char))
                start = match.end()
    parts.append(raw[start:].decode("cp932", "replace"))
    return "".join(parts).replace("ﾟ", "°")


def _region_has_ink(frame: bytes, x: int, y: int, right: int, bottom: int, length: int) -> bool:
    """Return True if the drawn text's bounding box in the LCD frame is not uniform background."""
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(_W - 1, right, x0 + max(length * 14, 20))
    y1 = min(_H - 1, bottom, y0 + 20)
    if x1 <= x0 or y1 <= y0:
        return True
    width = x1 - x0 + 1
    first = frame[(y0 * _W + x0) * 2:(y0 * _W + x0) * 2 + 2]
    expected = first * width
    for row in range(y0, y1 + 1, 2):
        start = (row * _W + x0) * 2
        if frame[start:start + width * 2] != expected:
            return True
    return False


class DisplayText:
    """Firmware-agnostic CC-RX glyph-loop observer with LCD pixel-liveness pruning."""

    def __init__(self, session):
        self.runs: dict[tuple[int, int], tuple[str, int, int]] = {}
        self.active = False
        self.mem = session.mem
        self._maps: dict[int, tuple[int, dict[int, str]]] = {}
        if session.model.lcd_kind != "st7796s":
            return
        code = self.mem.code
        offset = code.find(_GLYPH_LOOP)
        if offset >= 0 and code.find(_GLYPH_LOOP, offset + 1) < 0:
            session.cpu.pushm_trace[self.mem.ROM_BASE + offset] = self.observe
            self.active = True

    def _mapping(self) -> dict[int, str]:
        mem = self.mem
        bank = mem.nor_page
        written = mem.nor.chip.written if mem.nor is not None else 0
        cached = self._maps.get(bank)
        if cached is None or cached[0] != written:
            mapping = glyph_map.read(mem.ext_flash, bank * nor.END, (bank + 1) * nor.END)
            self._maps[bank] = (written, mapping)
            return mapping
        return cached[1]

    def observe(self, sp: int, ptr: int, limit: int) -> None:
        # CC-RX: R1 string, R2 byte limit, stack argument +12 points to the clip rectangle.
        mem = self.mem
        ram = mem.ram_low
        if not 0 <= sp <= len(ram) - 16:
            return
        rect = unpack_from(">I", ram, sp + 12)[0]
        if rect > len(ram) - 8:
            return
        x, y, right, bottom = unpack_from(">4H", ram, rect)
        if not (x <= right < _W and y <= bottom < _H):
            return
        for base, buf in ((0, ram), (mem.ROM_BASE, mem.rom), (mem.RAM_HIGH_BASE, mem.ram_high)):
            pos = ptr - base
            if 0 <= pos < len(buf):
                raw = bytes(buf[pos:pos + (limit & 255)]).split(b"\0", 1)[0]
                break
        else:
            return
        text = raw.decode("ascii") if raw.isascii() else _decode(raw, self._mapping())
        text = "".join(c for c in text if c.isprintable())
        prev = self.runs.get((y, x))
        prev_text = prev[0] if prev else None
        # Screen/page transition heuristics derived purely from standard UI coordinates.
        if (y == 3 and x <= 10) or (y == 1 and (3, 5) in self.runs):
            self.runs.clear()
        elif y == 19 and prev_text != text:
            self.runs = {k: v for k, v in self.runs.items() if k[0] < 19}
        elif y == 22 and x == 19 and prev_text is not None and prev_text != text:
            for row in range(22, 262, 40):
                self.runs.pop((row, 19), None)
        if text.strip() and ((y, x) in self.runs or len(self.runs) < 512):
            self.runs[y, x] = (text, right, bottom)
        else:
            self.runs.pop((y, x), None)

    def rows(self, frame: bytes | None = None) -> dict[int, list[tuple[int, str]]]:
        """Return live text runs grouped by y coordinate, pruning runs erased from the LCD."""
        if frame is not None and len(frame) == _W * _H * 2 and frame != frame[:2] * (_W * _H):
            stale = [
                key for key, (text, right, bottom) in self.runs.items()
                if not _region_has_ink(frame, key[1], key[0], right, bottom, len(text))
            ]
            for key in stale:
                self.runs.pop(key, None)
        grouped: dict[int, list[tuple[int, str]]] = {}
        for (y, x), (text, _, _) in sorted(self.runs.items()):
            grouped.setdefault(y, []).append((x, text))
        return grouped

    def snapshot(self) -> list[list]:
        return [[y, x, text, right, bottom] for (y, x), (text, right, bottom) in self.runs.items()]

    def restore(self, data) -> None:
        self._maps.clear()
        self.runs.clear()
        if not isinstance(data, list):
            return
        # Support both new [[y, x, s, right, bottom], ...] and legacy [key, [[y, x, s], ...]].
        entries = data[1] if (len(data) == 2 and isinstance(data[0], (list, tuple)) and isinstance(data[1], list)
                              and (not data[1] or isinstance(data[1][0], list))) else data
        for item in entries:
            if not isinstance(item, list) or len(item) < 3:
                continue
            y, x, s = item[0], item[1], item[2]
            right = item[3] if len(item) > 3 and type(item[3]) is int else _W - 1
            bottom = item[4] if len(item) > 4 and type(item[4]) is int else min(_H - 1, y + 20)
            if (isinstance(s, str) and type(x) is int and type(y) is int
                    and 0 <= x <= right < _W and 0 <= y <= bottom < _H):
                self.runs[y, x] = (s, right, bottom)


def join_row(parts: list[tuple[int, str]]) -> str:
    line = ""
    last = -1
    for x, text in parts:
        if line and (x - last > 28 or (line.endswith(":") and len(text) > 1)):
            line += " "
        line += text
        last = x
    return " ".join(line.split())
