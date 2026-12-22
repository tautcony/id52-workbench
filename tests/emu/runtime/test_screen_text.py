"""Exercise firmware-agnostic LCD layout classification and text capture."""

import unittest
from struct import pack_into

from emu.core import nor
from emu.hardware.board.mono_lcd import MONO_WIDTH
from emu.runtime.display_text import _GLYPH_LOOP
from emu.runtime.screen_layout import classify
from emu.runtime.session import EmuSession
from emu.utils import glyph_map
from tests.emu.runtime.test_snapshot import _make_rom

_WHITE = b"\xff\xff"
_BLACK = b"\x00\x00"
_GRAY = b"\x84\x10"
_BLUE = b"\x00\x1f"


def _fill_rect(fb: bytearray, x0: int, y0: int, x1: int, y1: int, color: bytes) -> None:
    row = color * (x1 - x0)
    for y in range(y0, y1):
        start = (320 * y + x0) * 2
        fb[start:start + len(row)] = row


def _make_st7796s_frame(bg: bytes = _WHITE) -> bytearray:
    return bytearray(bg * (320 * 280))


def _mono_frame_from_gram(gram: bytearray) -> bytes:
    from emu.hardware.board.mono_lcd import MonoLcdController
    lcd = MonoLcdController()
    lcd._gram[:] = gram
    lcd._dirty = True
    return lcd.frame_bytes()


def _set_mono_pixel(gram: bytearray, x: int, y: int, on: bool = True) -> None:
    idx = (y >> 3) * MONO_WIDTH + x
    bit = 1 << (y & 7)
    if on:
        gram[idx] |= bit
    else:
        gram[idx] &= ~bit


class ScreenLayoutTests(unittest.TestCase):
    def test_st7796s_layouts_without_firmware_metadata(self):
        # Blank frame
        fb = _make_st7796s_frame()
        self.assertEqual(classify(bytes(fb))["kind"], "blank")

        # Main screen (24px status bar separator)
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 23, 320, 24, _GRAY)
        self.assertEqual(classify(bytes(fb)), {"kind": "main", "title": "主屏"})

        # List screen (40px title bar + 3 populated rows + cursor on row 2)
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 39, 320, 40, _GRAY)
        for i in range(3):
            _fill_rect(fb, 12, 48 + 40 * i, 100, 62 + 40 * i, _BLACK)
        _fill_rect(fb, 0, 80, 300, 118, _BLUE)
        res = classify(bytes(fb))
        self.assertEqual(res["kind"], "list")
        self.assertEqual(res["cursor"], 2)
        self.assertEqual(res["item_count"], 3)

        # Popup screen (QUICK overlay with 4 rows and cursor on row 3)
        fb = _make_st7796s_frame()
        for i in range(4):
            _fill_rect(fb, 30, 28 + 40 * i, 120, 42 + 40 * i, _BLACK)
        _fill_rect(fb, 16, 100, 290, 138, _BLUE)
        res = classify(bytes(fb))
        self.assertEqual(res["kind"], "popup")
        self.assertEqual(res["cursor"], 3)
        self.assertEqual(res["item_count"], 4)

        # Editor screen
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 39, 320, 40, _GRAY)
        _fill_rect(fb, 140, 140, 185, 160, _BLUE)
        self.assertEqual(classify(bytes(fb))["kind"], "editor")

        # Detail screen
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 39, 320, 40, _GRAY)
        _fill_rect(fb, 20, 60, 120, 80, _BLACK)
        self.assertEqual(classify(bytes(fb))["kind"], "detail")

    def test_id50_mono_layouts(self):
        gram = bytearray(128 * 13)
        self.assertEqual(classify(_mono_frame_from_gram(gram), "id50-mono")["kind"], "blank")

        # Main screen: full-width divider at y=8
        for x in range(128):
            _set_mono_pixel(gram, x, 8)
        self.assertEqual(classify(_mono_frame_from_gram(gram), "id50-mono")["kind"], "main")

        # List screen: title divider at y=12, 4 populated rows, inverted cursor on row 2 (y=29..43)
        gram = bytearray(128 * 13)
        for x in range(128):
            _set_mono_pixel(gram, x, 12)
        for row in range(4):
            for x in range(8, 40):
                _set_mono_pixel(gram, x, 18 + row * 15)
        for y in range(29, 44):
            for x in range(120):
                _set_mono_pixel(gram, x, y)
        res = classify(_mono_frame_from_gram(gram), "id50-mono")
        self.assertEqual(res["kind"], "list")
        self.assertEqual(res["cursor"], 2)
        self.assertEqual(res["item_count"], 4)

        # 2x2 MENU grid: title divider at y=12, focus box on bottom-left (cursor 3)
        gram = bytearray(128 * 13)
        for x in range(128):
            _set_mono_pixel(gram, x, 12)
        for x in range(2, 62):
            _set_mono_pixel(gram, x, 56)
            _set_mono_pixel(gram, x, 94)
        for tx, ty in ((20, 25), (80, 25), (20, 70), (80, 70)):
            _set_mono_pixel(gram, tx, ty)
        res = classify(_mono_frame_from_gram(gram), "id50-mono")
        self.assertEqual(res["kind"], "grid")
        self.assertEqual(res["cursor"], 3)
        self.assertEqual(res["item_count"], 4)


class ScreenTextTests(unittest.TestCase):
    def setUp(self):
        # Deliberately use an unrecognized/custom ROM (no 1.27 version header)
        # to guarantee zero dependence on firmware identity or RAM offsets.
        rom = bytearray(_make_rom())
        for i, byte in enumerate(_GLYPH_LOOP):
            rom[(0x100 + i) ^ 3] = byte
        self.session = EmuSession(bytes(rom), b"")
        self.ram = self.session.mem.ram_low

    def draw(self, x, y, text):
        cpu = self.session.cpu
        cpu.pc = self.session.mem.ROM_BASE + 0x100
        cpu.r[:3] = [0x3000, 0x4000, len(text)]
        self.ram[0x4000:0x4000 + len(text)] = text
        pack_into(">I", self.ram, 0x300C, 0x4100)
        pack_into(">4H", self.ram, 0x4100, x, y, 319, y + 20)
        cpu.step()
        self.assertEqual(cpu.r[0], 0x3000 - 32)
        self.assertFalse(self.session.hooks._hooks)

    def set_frame(self, fb: bytearray) -> None:
        self.session.lcd._gram[:] = fb
        self.session.lcd._dirty = True
        self.session.lcd.total_frames += 1

    def view(self):
        return self.session.state_dict()["devices"]["screen"]

    def test_private_glyphs_follow_embedded_map_not_fixed_codes(self):
        from tools._id52 import dat, text
        from tools.analysis.paths import FIXTURES

        fixture = FIXTURES / "127"
        if not (fixture / "component4.bin").is_file():
            self.skipTest("Font fixture required")
        rom = (fixture / "component1.bin").read_bytes()
        flash = (fixture / "component4.bin").read_bytes()
        font = dat.read_fonts(rom, flash)[0]
        slots = {"级": 0xE32B, "请": 0xE428, "钟": 0xE43D}
        mem = self.session.mem
        mem.ext_flash = bytearray(flash)
        mem.nor = nor.ParallelNor(mem.ext_flash)
        for mapping in (slots, dict(zip(slots, reversed(list(slots.values()))))):
            patched, info = text.inject(list(slots), [font], flash, "assets/fonts/NotoSansSC-Regular.otf",
                                        existing_mapping=mapping)
            metadata = info["unicode_map"]
            self.assertEqual(metadata["offset"] % 4, 0)
            self.assertEqual(metadata["offset"] + metadata["size"], info["alloc_end"])
            self.assertEqual(len(patched), len(flash))
            mem.nor.commit(0, patched)
            for line in ("固件升级", "主CPU固件", "正在写入，", "请等待2分钟。"):
                raw = b"".join(mapping[c].to_bytes(2, "big") if c in mapping else c.encode("cp932")
                               for c in line)
                self.draw(5, 3, raw)
                self.assertEqual(self.view()["title"], line)
            self.draw(5, 3, "ファームアップ".encode("cp932"))
            self.assertEqual(self.view()["title"], "ファームアップ")

    def test_map_discovery_is_bank_local_and_snapshot_safe(self):
        mem = self.session.mem
        mem.ext_flash = bytearray(nor.END * 2)
        mem.nor = nor.ParallelNor(mem.ext_flash)
        for bank, label in enumerate(("新", "𠀀")):
            mem.nor.commit(bank * nor.END + 73, glyph_map.encode({label: 0xE123}))
        for bank, expected in [(0, "新"), (1, "𠀀"), (0, "新")]:
            mem.nor_page = bank
            self.draw(5, 3, bytes.fromhex("e123"))
            self.assertEqual(self.view()["title"], expected)
        mem.ext_flash[73:73 + 22] = glyph_map.encode({"改": 0xE123})
        self.session.display_text.restore([])
        self.draw(5, 3, bytes.fromhex("e123"))
        self.assertEqual(self.view()["title"], "改")

    def test_update_dialog_hides_file_list_and_cursor(self):
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 39, 320, 40, _GRAY)
        _fill_rect(fb, 0, 201, 320, 238, _BLUE)
        _fill_rect(fb, 10, 61, 310, 218, _BLACK)
        _fill_rect(fb, 12, 63, 308, 216, _WHITE)
        for x, y, t in [(5, 3, b"Update"), (289, 19, b"1/1"), (5, 42, b"52E123"),
                        (5, 82, b"52E125"), (5, 202, b"ID52-BUN"), (19, 70, b"CPU"),
                        (19, 106, b"Writing"), (19, 142, b"Wait")]:
            self.draw(x, y, t)
            _fill_rect(fb, x + 1, y + 3, x + 5, y + 9, _BLACK)
        self.set_frame(fb)
        view = self.view()
        self.assertEqual((view["kind"], view["title"], view["page"]), ("dialog", "Update", 1))
        self.assertEqual(view["lines"], ["CPU", "Writing", "Wait"])
        self.assertEqual(view["items"], [])
        self.assertIsNone(view["cursor"])

    def test_universal_list_cursor_and_snapshot(self):
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 39, 320, 40, _GRAY)
        _fill_rect(fb, 0, 80, 300, 118, _BLUE)
        _fill_rect(fb, 5, 3, 60, 15, _BLACK)
        _fill_rect(fb, 289, 19, 305, 30, _BLACK)
        for i in range(3):
            color = _WHITE if i == 1 else _BLACK
            _fill_rect(fb, 5, 44 + 40 * i, 60, 56 + 40 * i, color)
        self.set_frame(fb)

        self.draw(5, 3, b"GPS Select")
        self.draw(289, 19, b"1/1")
        for i, label in enumerate([b"OFF", b"ON", b"Manual"]):
            self.draw(5, 42 + 40 * i, label)

        view = self.view()
        self.assertEqual(view["source"], "layout+text")
        self.assertEqual(view["kind"], "list")
        self.assertEqual(view["title"], "GPS Select")
        self.assertEqual((view["page"], view["pages"], view["cursor"]), (1, 1, 2))
        self.assertEqual(view["selected"], {"label": "ON"})
        self.assertEqual(view["lines"], [])

        snapshot = self.session.save_snapshot()
        self.draw(5, 42, b"changed")
        self.session.load_snapshot(snapshot)
        self.assertEqual(self.view(), view)

    def test_pixel_liveness_prunes_erased_splash_and_popup_text(self):
        # Simulate splash text drawn earlier, then erased when MAIN renders.
        self.draw(80, 120, b"ALL RESET")
        self.draw(53, 24, b"FM")
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 23, 320, 24, _GRAY)
        _fill_rect(fb, 53, 26, 70, 36, _BLACK)  # Only "FM" has live pixels on screen
        self.set_frame(fb)
        view = self.view()
        self.assertEqual(view["kind"], "main")
        self.assertEqual(view["lines"], ["FM"])

        # Open QUICK popup with 2 items, cursor on item 2
        popup_fb = _make_st7796s_frame()
        _fill_rect(popup_fb, 16, 60, 290, 98, _BLUE)
        _fill_rect(popup_fb, 19, 24, 120, 36, _BLACK)
        _fill_rect(popup_fb, 19, 64, 60, 76, _WHITE)
        self.set_frame(popup_fb)
        self.draw(19, 22, b"Band Select")
        self.draw(19, 62, b"DUP")
        pview = self.view()
        self.assertEqual(pview["kind"], "popup")
        self.assertEqual(pview["cursor"], 2)
        self.assertEqual(pview["selected"], {"label": "DUP"})

        # Close QUICK popup -> back to MAIN; popup rows must not leak
        self.set_frame(fb)
        self.draw(53, 24, b"FM")
        self.assertEqual(self.view()["kind"], "main")
        self.assertEqual(self.view()["lines"], ["FM"])

    def test_position_redraw_and_paging(self):
        self.draw(5, 3, b"GPS POSITION")
        self.draw(289, 19, b"1/5")
        for i, ch in enumerate(b"35\xdf40.57'N"):
            self.draw(101 + i * 16, 42, bytes([ch]))
        self.draw(82, 162, b"ALT:")
        self.draw(158, 162, b"130ft")
        self.draw(158, 162, b"131ft")
        view = self.view()
        self.assertEqual(view["page"], 1)
        self.assertEqual(view["pages"], 5)
        self.assertEqual(view["lines"], ["35°40.57'N", "ALT: 131ft"])

        # Flip to page 2 -> clears body runs below y=19
        self.draw(289, 19, b"2/5")
        self.draw(5, 249, b"RX")
        view2 = self.view()
        self.assertEqual(view2["page"], 2)
        self.assertEqual(view2["lines"], ["RX"])

    def test_id52_plus_attaches_text_hook(self):
        rom = bytearray(_make_rom())
        for i, byte in enumerate(_GLYPH_LOOP):
            rom[(0x100 + i) ^ 3] = byte
        plus = EmuSession(bytes(rom), b"", model="ID-52 PLUS")
        self.assertTrue(plus.display_text.active)
        self.assertEqual(plus.state_dict()["devices"]["screen"]["source"], "layout+text")

    def test_unknown_rom_without_glyph_loop_still_reports_layout(self):
        # No _GLYPH_LOOP in ROM -> layout-only fallback, never "unsupported"
        plain = EmuSession(_make_rom(), b"")
        self.assertFalse(plain.display_text.active)
        fb = _make_st7796s_frame()
        _fill_rect(fb, 0, 23, 320, 24, _GRAY)
        plain.lcd._gram[:] = fb
        plain.lcd._dirty = True
        plain.lcd.total_frames += 1
        view = plain.state_dict()["devices"]["screen"]
        self.assertEqual(view["source"], "layout")
        self.assertEqual(view["kind"], "main")
        self.assertEqual(view["title"], "主屏")
