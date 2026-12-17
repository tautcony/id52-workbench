"""Phase 2 & Section 4.3 LCD controller unit and firmware verification tests."""

from __future__ import annotations

import struct
import unittest
from pathlib import Path

from emu.hardware.board.lcd import FB_SIZE, HEIGHT, LcdController, WIDTH
from emu.core.memory import MemoryBus
from emu.runtime.session import EmuSession

ROOT = Path(__file__).resolve().parents[1]
COMP1 = ROOT / "build" / "127" / "component1.bin"
COMP4 = ROOT / "build" / "127" / "component4.bin"
EEPROM_PATH = ROOT / "52_eeprom.bin"

LCD_CMD_ADDR = 0x0600FFFE
LCD_DATA_ADDR = 0x0601FFFE
FB_BASE = 0x0000B8DC


def _make_bus() -> tuple[MemoryBus, LcdController]:
    rom = bytearray(0x4000)
    struct.pack_into("<I", rom, len(rom) - 4, 0xFFFFC000)
    mem = MemoryBus(bytes(rom), b"")
    lcd = LcdController()
    lcd.install(mem)
    return mem, lcd


def _make_dummy_session() -> EmuSession:
    # Minimal ROM: reset vector -> 0xFFFFC000, infinite `bra .` (0x2E 0x00)
    rom = bytearray(0x4000)
    rom[0] = 0x2E
    rom[1] = 0x00
    struct.pack_into("<I", rom, len(rom) - 4, 0xFFFFC000)
    return EmuSession(bytes(rom), b"", legacy_hle=False)


def _write_cmd(mem: MemoryBus, cmd: int) -> None:
    mem.write_u16(LCD_CMD_ADDR, cmd)


def _write_data(mem: MemoryBus, val: int) -> None:
    mem.write_u16(LCD_DATA_ADDR, val)


def _set_window(mem: MemoryBus, x0: int, y0: int, x1: int, y1: int) -> None:
    _write_cmd(mem, 0x2A)  # CASET
    _write_data(mem, (x0 >> 8) & 0xFF)
    _write_data(mem, x0 & 0xFF)
    _write_data(mem, (x1 >> 8) & 0xFF)
    _write_data(mem, x1 & 0xFF)

    _write_cmd(mem, 0x2B)  # PASET
    _write_data(mem, (y0 >> 8) & 0xFF)
    _write_data(mem, y0 & 0xFF)
    _write_data(mem, (y1 >> 8) & 0xFF)
    _write_data(mem, y1 & 0xFF)


def _pixel_offset(x: int, y: int) -> int:
    return (y * WIDTH + x) * 2


def _rgb565_be(color: int) -> bytes:
    return bytes([(color >> 8) & 0xFF, color & 0xFF])


class LcdControllerUnitTests(unittest.TestCase):
    """Synthetic bus-level unit tests for LcdController via MemoryBus."""

    def test_four_distinct_corner_colors(self) -> None:
        mem, lcd = _make_bus()
        corners = {
            (0, 0): 0xF800,           # red
            (WIDTH - 1, 0): 0x07E0,   # green
            (0, HEIGHT - 1): 0x001F,  # blue
            (WIDTH - 1, HEIGHT - 1): 0xFFE0,  # yellow
        }
        for (x, y), color in corners.items():
            _set_window(mem, x, y, x, y)
            _write_cmd(mem, 0x2C)
            _write_data(mem, color)

        raw = lcd.frame_bytes()
        self.assertEqual(len(raw), FB_SIZE)
        self.assertEqual(len(raw), 179_200)
        for (x, y), color in corners.items():
            off = _pixel_offset(x, y)
            self.assertEqual(raw[off : off + 2], _rgb565_be(color))

    def test_single_pixel_window(self) -> None:
        mem, lcd = _make_bus()
        x, y = 123, 77
        color = 0xA55A

        before = lcd.frame_bytes()
        _set_window(mem, x, y, x, y)
        _write_cmd(mem, 0x2C)
        _write_data(mem, color)
        after = lcd.frame_bytes()

        off = _pixel_offset(x, y)
        self.assertEqual(after[off : off + 2], _rgb565_be(color))
        self.assertEqual(after[:off], before[:off])
        self.assertEqual(after[off + 2 :], before[off + 2 :])

        # Verify all 4 direct neighbors are untouched (still zero).
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            noff = _pixel_offset(nx, ny)
            self.assertEqual(after[noff : noff + 2], b"\x00\x00")

    def test_row_wrap_and_window_wrap(self) -> None:
        mem, lcd = _make_bus()
        x0, x1 = 10, 12  # width = 3
        y0, y1 = 20, 21  # height = 2 -> 6 pixels
        colors = [0x1111, 0x2222, 0x3333, 0x4444, 0x5555, 0x6666, 0x7777]

        _set_window(mem, x0, y0, x1, y1)
        _write_cmd(mem, 0x2C)
        for color in colors:
            _write_data(mem, color)

        self.assertEqual(lcd.total_frames, 1)
        self.assertEqual(lcd.total_pixels, 7)

        raw = lcd.frame_bytes()
        # 7th pixel wraps back to (10, 20), overwriting 0x1111 with 0x7777.
        expected_window = {
            (10, 20): 0x7777,
            (11, 20): 0x2222,
            (12, 20): 0x3333,
            (10, 21): 0x4444,
            (11, 21): 0x5555,
            (12, 21): 0x6666,
        }
        for py in range(HEIGHT):
            for px in range(WIDTH):
                off = _pixel_offset(px, py)
                if (px, py) in expected_window:
                    self.assertEqual(raw[off : off + 2], _rgb565_be(expected_window[(px, py)]))
                else:
                    self.assertEqual(raw[off : off + 2], b"\x00\x00")

    def test_window_reset_ramwrc_and_incomplete_transfer(self) -> None:
        mem, lcd = _make_bus()
        # Sub-window (4..5, 6..7) = 2x2 = 4 pixels.
        _set_window(mem, 4, 6, 5, 7)
        _write_cmd(mem, 0x2C)
        _write_data(mem, 0x0101)  # (4, 6)
        _write_data(mem, 0x0202)  # (5, 6)

        # Continue at current cursor (4, 7) with RAMWRC (0x3C).
        _write_cmd(mem, 0x3C)
        _write_data(mem, 0x0303)  # (4, 7)
        # Leave (5, 7) unwritten (incomplete transfer), interrupt with new window.
        _set_window(mem, 20, 30, 21, 30)
        _write_cmd(mem, 0x2C)
        _write_data(mem, 0xCAFE)  # (20, 30)
        _write_data(mem, 0xBEEF)  # (21, 30)

        raw = lcd.frame_bytes()
        expected = {
            (4, 6): 0x0101,
            (5, 6): 0x0202,
            (4, 7): 0x0303,
            (20, 30): 0xCAFE,
            (21, 30): 0xBEEF,
        }
        for py in range(HEIGHT):
            for px in range(WIDTH):
                off = _pixel_offset(px, py)
                if (px, py) in expected:
                    self.assertEqual(raw[off : off + 2], _rgb565_be(expected[(px, py)]))
                else:
                    self.assertEqual(raw[off : off + 2], b"\x00\x00")

    def test_swreset_vs_reset(self) -> None:
        mem, lcd = _make_bus()
        _write_cmd(mem, 0x11)  # SLPOUT
        _write_cmd(mem, 0x29)  # DISPON
        _write_cmd(mem, 0x36)  # MADCTL
        _write_data(mem, 0x48)
        _set_window(mem, 10, 20, 30, 40)
        _write_cmd(mem, 0x2C)
        _write_data(mem, 0x1234)  # writes (10, 20)

        # SWRESET (0x01) resets registers & exits RAMWR, preserving GRAM.
        _write_cmd(mem, 0x01)
        self.assertFalse(lcd.display_on)
        self.assertFalse(lcd.sleep_out)
        self.assertEqual(lcd.madctl, 0)
        self.assertEqual(lcd.diagnostics()["window"], (0, 0, WIDTH - 1, HEIGHT - 1))

        # Writing data after SWRESET must not stream into GRAM (exited RAMWR).
        _write_data(mem, 0xFFFF)
        raw_after_swreset = lcd.frame_bytes()
        self.assertEqual(
            raw_after_swreset[_pixel_offset(10, 20) : _pixel_offset(10, 20) + 2],
            _rgb565_be(0x1234),
        )
        self.assertEqual(
            raw_after_swreset[_pixel_offset(0, 0) : _pixel_offset(0, 0) + 2],
            b"\x00\x00",
        )

        # reset() clears GRAM to all zeros and bumps generation.
        gen_before = lcd.generation
        lcd.reset()
        self.assertEqual(lcd.generation, gen_before + 1)
        self.assertEqual(lcd.frame_bytes(), bytes(FB_SIZE))

    def test_ramwr_frame_boundary_commit(self) -> None:
        mem, lcd = _make_bus()
        _set_window(mem, 0, 0, 1, 1)  # 2x2 = 4 pixels
        _write_cmd(mem, 0x2C)
        _write_data(mem, 0x1111)
        _write_data(mem, 0x2222)
        cgen_mid = lcd.committed_generation
        # Mid-transfer: committed_snapshot() must remain at the previous committed frame.
        cgen, craw = lcd.committed_snapshot()
        self.assertEqual(cgen, cgen_mid)
        self.assertEqual(craw, bytes(FB_SIZE))

        # Complete the remaining 2 pixels of the 2x2 window.
        _write_data(mem, 0x3333)
        _write_data(mem, 0x4444)
        self.assertEqual(lcd.committed_generation, cgen_mid + 1)
        cgen, raw = lcd.committed_snapshot()
        self.assertEqual(cgen, cgen_mid + 1)
        self.assertEqual(raw[_pixel_offset(0, 0) : _pixel_offset(0, 0) + 2], _rgb565_be(0x1111))
        self.assertEqual(raw[_pixel_offset(1, 1) : _pixel_offset(1, 1) + 2], _rgb565_be(0x4444))

    def test_invalid_write_width(self) -> None:
        mem, lcd = _make_bus()
        _set_window(mem, 0, 0, 0, 0)
        _write_cmd(mem, 0x2C)
        _write_data(mem, 0x5678)
        before = lcd.frame_bytes()

        # 1-byte and 4-byte writes to command and data addresses (all within
        # the 0x06000000..0x06020000 display I/O window).
        mem.write_u8(LCD_CMD_ADDR, 0x01)
        mem.write_u8(LCD_DATA_ADDR, 0xFF)
        mem.write_u32(LCD_CMD_ADDR, 0x00000028)
        mem.write_u32(LCD_DATA_ADDR - 2, 0xDEADBEEF)

        self.assertEqual(lcd.invalid_writes, 4)
        self.assertEqual(lcd.frame_bytes(), before)

    def test_snapshot_and_generation_consistency(self) -> None:
        session = _make_dummy_session()

        # Idle frame consistency.
        raw0 = session.frame_raw()
        gen0 = session.lcd.generation
        self.assertEqual(session.state_dict()["lcd_generation"], gen0)
        png0 = session.frame_png()
        self.assertEqual(png0, session.render_png())
        # Repeated idle calls must not bump generation.
        self.assertEqual(session.frame_raw(), raw0)
        self.assertEqual(session.state_dict()["lcd_generation"], gen0)
        self.assertEqual(session.frame_png(), png0)

        # Mutate GRAM via display bus.
        _set_window(session.mem, 5, 5, 5, 5)
        _write_cmd(session.mem, 0x2C)
        _write_data(session.mem, 0xF800)

        raw1 = session.frame_raw()
        gen1 = session.lcd.generation
        self.assertGreater(gen1, gen0)
        self.assertNotEqual(raw1, raw0)
        self.assertEqual(session.state_dict()["lcd_generation"], gen1)
        png1 = session.frame_png()
        self.assertNotEqual(png1, png0)
        self.assertEqual(png1, session.render_png())


@unittest.skipUnless(
    COMP1.exists() and COMP4.exists() and EEPROM_PATH.exists(),
    "build/127/component1.bin, component4.bin, or 52_eeprom.bin not available",
)
class LcdFirmwareVerificationTests(unittest.TestCase):
    """End-to-end firmware verification of ST7796S GRAM vs FB_BASE."""

    def test_boot_vol_and_partial_window_update(self) -> None:
        dsp_path = COMP1.parent / "component3.bin"
        session = EmuSession(
            COMP1.read_bytes(),
            COMP4.read_bytes(),
            eeprom=EEPROM_PATH.read_bytes(),
            dsp_rom=dsp_path.read_bytes() if dsp_path.exists() else None,
        )

        # Boot to standby UI (7000 ticks for hardware EEPROM and Sub-CPU boot)
        # and finish any in-flight frame transfer.
        session._advance_ticks(7000)
        for _ in range(300):
            if session.frame_raw() == session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2):
                break
            session._advance_ticks(1)

        self.assertTrue(session.lcd.display_on)
        self.assertTrue(session.lcd.sleep_out)
        self.assertEqual(session.lcd.madctl, 0x48)
        self.assertEqual(session.lcd.colmod, 0x55)
        self.assertGreaterEqual(session.lcd.total_frames, 1)

        # 100% pixel-exact match vs FB_BASE (0x0000B8DC).
        gram = session.frame_raw()
        fb_ram = session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2)
        self.assertEqual(len(gram), FB_SIZE)
        self.assertEqual(gram, fb_ram)

        # Snapshot & PNG consistency.
        self.assertEqual(session.state_dict()["lcd_generation"], session.lcd.generation)
        self.assertEqual(session.frame_png(), session.render_png())

        # Trigger VOL+1 and advance 200 ticks (plus finish any in-flight transfer).
        gen_before_vol = session.lcd.generation
        session.handle_action({"type": "encoder", "encoder": "VOL", "delta": 1})
        session._advance_ticks(200)
        for _ in range(300):
            if session.frame_raw() == session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2):
                break
            session._advance_ticks(1)

        gram_after_vol = session.frame_raw()
        fb_after_vol = session.mem.read_bytes(FB_BASE, WIDTH * HEIGHT * 2)
        self.assertEqual(gram_after_vol, fb_after_vol)
        self.assertGreater(session.lcd.generation, gen_before_vol)

        # Partial window update on live GRAM: 10x10 window (10..19, 20..29).
        before_partial = gram_after_vol
        patch_color = 0x07E0
        patch_bytes = _rgb565_be(patch_color)
        _set_window(session.mem, 10, 20, 19, 29)
        _write_cmd(session.mem, 0x2C)
        for _ in range(100):
            _write_data(session.mem, patch_color)

        after_partial = session.frame_raw()
        patch_row = patch_bytes * 10
        row_bytes = WIDTH * 2
        for py in range(HEIGHT):
            row_start = py * row_bytes
            if 20 <= py <= 29:
                x0 = row_start + 10 * 2
                x1 = row_start + 20 * 2
                self.assertEqual(after_partial[row_start:x0], before_partial[row_start:x0])
                self.assertEqual(after_partial[x0:x1], patch_row)
                self.assertEqual(after_partial[x1 : row_start + row_bytes], before_partial[x1 : row_start + row_bytes])
            else:
                self.assertEqual(
                    after_partial[row_start : row_start + row_bytes],
                    before_partial[row_start : row_start + row_bytes],
                )


if __name__ == "__main__":
    unittest.main()
