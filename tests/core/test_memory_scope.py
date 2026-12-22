"""Exercise memory sweep lookup in the injected code, without the scheduler."""

import json
import tempfile
import unittest
from pathlib import Path
from struct import unpack_from

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools._id52 import text as firmware_text
from tools.apps import app_hub
from tools.apps import memory_scope as ms
from tools.analysis.paths import FIXTURES


class MemoryScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rom = ms.patch((FIXTURES / "127/component1.bin").read_bytes())

    def setUp(self):
        self.mem = MemoryBus(self.rom, b"")
        self.cpu = RxCpu(self.mem)
        self.cpu.breakpoints.add(0x12340)

    def call(self, fn, band=0):
        self.cpu.r[0] = 0x7EFFC
        self.mem.write_u32(0x7EFFC, 0x12340)
        self.cpu.r[1] = band
        self.cpu.pc = ms.BASE + fn
        self.assertEqual(self.cpu.run(500000), "breakpoint", hex(self.cpu.pc))
        self.assertEqual(self.cpu.r[0], 0x7F000)
        return self.cpu.r[1]

    def test_linear(self):
        m = self.mem
        m.write_u8(0x3D738, 7)
        m.write_u8(0x3D73C, 0x10)
        m.write_u32(0x41A5C, 0x4B6C2)
        m.write_u16(0x4B6C6, 2)
        m.write_u16(0x45FDC, 5)
        for i in range(5):
            m.write_u16(0x3BBD4 + i * 2, i)
            m.write_u32(0x70B16B8 + 22816 + 4 * i, 145000000 + i * 5000)
        m.write_u8(0x3BBD4 + 0x1931, 0b11101)
        m.write_u8(0x70B16B8 + 0x864B, 0b01111)
        m.write_u8(ms.SCOPE + 2, 14)
        self.assertEqual(self.call(ms.FREQ), 145000000)
        m.write_u8(ms.SCOPE + 2, 16)
        self.assertEqual(self.call(ms.FREQ), 145015000)
        m.write_u8(ms.SCOPE + 2, 17)
        self.assertEqual(self.call(ms.FREQ), 0)

    def test_grouped(self):
        m = self.mem
        m.write_u8(0x3D739, 7)
        m.write_u8(0x3D71B, 1)
        m.write_u8(0x4B98F, 2)
        for i in range(100):
            m.write_u16(0x70BAE20 + 2 * i, i)
            m.write_u32(0x70AF4F8 + 4 * i, 433000000 + 12500 * i)
            m.write_u8(0x70AF4F8 + 6000 + i, 3)
        m.write_u8(0x70C0716 + 250, 0b10)
        m.write_u8(ms.SCOPE + 76 + 2, 19)
        self.assertEqual(self.call(ms.FREQ, 1), 433000000)
        m.write_u8(ms.SCOPE + 76 + 2, 21)
        self.assertEqual(self.call(ms.FREQ, 1), 433037500)
        self.assertEqual(self.call(ms.MODE, 1), 3)
        self.assertEqual(m.read_u8(ms.STATE + ms.STRIDE + 5), 41)
        self.assertEqual(m.read_bytes(ms.STATE, ms.STRIDE), bytes(ms.STRIDE))

    def test_gate(self):
        for enabled, mode in [(0, 0), (7, 0x20), (7, 0x40), (7, 0x80)]:
            self.mem.write_u8(0x3D738, enabled)
            self.mem.write_u8(0x3D73C, mode)
            self.assertEqual(self.call(ms.UPDATE), 0)

    def test_labels(self):
        (ptr,) = unpack_from(">I", self.rom, ms.ss.TABLE + 14 * 68 + 44)
        self.assertEqual(self.rom[ptr - ms.BASE :].split(b"\0", 1)[0], b"Scope Mode (VFO/CALL)")
        (jp,) = unpack_from(">I", self.rom, ms.ss.TABLE + 14 * 68 + 56)
        self.assertEqual(self.rom[jp - ms.BASE:].split(b"\0", 1)[0].decode("shift_jis"), "ｽｺｰﾌﾟﾓｰﾄﾞ(VFO/CALL)")
        quick = ms.FREQ + 0xE00
        self.assertEqual(self.rom[quick:].split(b"\0", 2)[1].decode("shift_jis"), "メモリースコープ")

    def test_localized_scope_labels(self):
        root = FIXTURES / "127"
        image = bytearray((root / "component1.bin").read_bytes())
        ctx = app_hub.BundleContext(image, bytearray((root / "component4.bin").read_bytes()))
        app_hub.install_zh_cn(ctx)
        ms.install_bundle(ctx)
        quick = ms.FREQ + 0xE00
        self.assertEqual(image[quick:quick + 13], b"Memory Scope\0")
        (ptr,) = unpack_from(">I", image, ms.ss.TABLE + 14 * 68 + 56)
        for start, label in [(quick + 13, "记忆频谱"), (ptr - ms.BASE, "频谱模式(VFO/CALL)")]:
            raw = bytes(image[start:image.index(0, start)])
            self.assertEqual(firmware_text.decode_text(raw, ctx.zh_mapping), label)

    def test_custom_wordlist_supplies_plugin_only_glyph(self):
        root = FIXTURES / "127"
        image = bytearray((root / "component1.bin").read_bytes())
        ctx = app_hub.BundleContext(image, bytearray((root / "component4.bin").read_bytes()))
        words = json.loads(Path("wordlists/zh_cn_menu.json").read_text(encoding="utf-8"))
        words["app_translations"]["mem_scope"] = {"メモリースコープ": "霁"}
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            path = Path(directory) / "custom.json"
            path.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
            app_hub.install_zh_cn(ctx, words_path=path)
        ms.install_bundle(ctx)
        quick = ms.FREQ + 0xE00 + 13
        self.assertEqual(image[quick:quick + 3], ctx.zh_mapping["霁"].to_bytes(2, "big") + b"\0")
        (ptr,) = unpack_from(">I", image, ms.ss.TABLE + 14 * 68 + 56)
        self.assertEqual(image[ptr - ms.BASE:].split(b"\0", 1)[0].decode("shift_jis"), "ｽｺｰﾌﾟﾓｰﾄﾞ(VFO/CALL)")

    def test_quick_scope_mode_follows_active_band(self):
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        editor = ms.fw_resolve._read_branch24_target(ms.dat.word_swap(self.rom), p.scope_hide_mode)
        for band in (0, 1):
            self.mem.write_u8(p.settings_base + 7012 + band, 0x5F)
            self.cpu.r[6] = band
            for mode in (0x20, 0x00, 0x10, 0x20):
                with self.subTest(band=band, mode=mode):
                    self.mem.write_u8(p.settings_base + 7016 + band, mode)
                    self.mem.write_u8(p.settings_base + 7016 + (band ^ 1), 0 if mode == 0x20 else 0x20)
                    self.assertEqual(bool(self.call(editor)), mode == 0x20)

    def test_squelch_gate(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        gate_pc = ms.BASE + ms.FREQ + 0xB00

        def run_gate(band, mode_byte, single_band, sq_b0, sq_b1):
            m.write_u8(p.settings_base + 7016 + band, mode_byte)
            m.write_u8(p.ram_single_band, single_band)
            m.write_u8(p.ram_rx_base + p.rx_sq_off, sq_b0)
            m.write_u8(p.ram_rx_base + p.rx_sq_off + 0x18, sq_b1)
            self.cpu.r[0] = 0x7EFF0
            m.write_u32(0x7EFF0, 0x12340)
            m.write_u32(0x7EFF0 + 16, 5)
            self.cpu.r[11] = band
            self.cpu.r[12] = 300
            self.cpu.r[13] = 6
            self.cpu.r[9] = 0
            self.cpu.pc = gate_pc
            self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
            self.assertEqual(self.cpu.r[0], 0x7EFF4)
            self.assertEqual(self.cpu.r[9], 5)
            return self.cpu.r[13], self.cpu.r[12]

        # MR linear (0x10 -> mode 0) & grouped (0x00 -> mode 2): closed squelch zeroes bar and raw RSSI
        self.assertEqual(run_gate(0, 0x10, 0, 0, 1), (0, 0))
        self.assertEqual(run_gate(0, 0x10, 0, 1, 0), (6, 300))
        self.assertEqual(run_gate(0, 0x00, 0, 0, 1), (0, 0))
        self.assertEqual(run_gate(0, 0x00, 0, 1, 0), (6, 300))
        # Single-band mode swaps rx_band (band ^ 1)
        self.assertEqual(run_gate(0, 0x00, 1, 1, 0), (0, 0))
        self.assertEqual(run_gate(0, 0x00, 1, 0, 1), (6, 300))
        # VFO (0x20 -> mode 1) is not squelch-gated
        self.assertEqual(run_gate(0, 0x20, 0, 0, 0), (6, 300))

    def test_dwell_mode(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        dwell_call_pc = ms.BASE + p.scope_dwell_call + int.from_bytes(
            ms.dat.word_swap(self.rom)[p.scope_dwell_call + 1 : p.scope_dwell_call + 4], "little", signed=True
        )
        dwell_set_pc = ms.BASE + p.scope_dwell_set + int.from_bytes(
            ms.dat.word_swap(self.rom)[p.scope_dwell_set + 1 : p.scope_dwell_set + 4], "little", signed=True
        )

        # Next-slot dwell mode: VFO fast (0x20 -> mode 1) -> 0, MR fast (0x10/0x00) -> 1, slow -> 2
        for mode_byte, slow, expected in [(0x20, 0, 0), (0x10, 0, 1), (0x00, 0, 1), (0x20, 1, 2), (0x00, 1, 2)]:
            m.write_u8(p.settings_base + 7016, mode_byte)
            m.write_u8(0x50000, 0xAA)
            m.write_u8(0x50004, 7)
            self.cpu.r[0] = 0x7EFFC
            m.write_u32(0x7EFFC, 0x12340)
            self.cpu.r[1] = slow
            self.cpu.r[6] = 0x50004
            self.cpu.r[10] = 0x50000
            self.cpu.r[11] = 0
            self.cpu.pc = dwell_set_pc
            self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
            self.assertEqual(m.read_u8(0x50000), expected)
            self.assertEqual(self.cpu.r[14], 7)

        # Dwell lookup: MR mode (0x00 -> mode 2) with field_61=1 returns 0x10 (16) even when dual-band & center_freq==0
        m.write_u8(p.settings_base + 7016, 0x00)
        self.cpu.r[0] = 0x7EFFC
        m.write_u32(0x7EFFC, 0x12340)
        self.cpu.r[1] = 1
        self.cpu.r[2] = 0
        self.cpu.r[3] = 0
        self.cpu.pc = dwell_call_pc
        self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
        self.assertEqual(self.cpu.r[1], 0x10)

    def test_mr_effective_mode_forced_center(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        m.write_u8(p.settings_base + 6981, 1)  # FIX on band 0
        m.write_u8(p.settings_base + 6982, 2)  # Scroll (FIX) on band 1
        for mode_byte, expect_fix_b0, expect_scroll_b1 in [
            (0x20, 1, 1),  # VFO keeps FIX / Scroll
            (0x00, 0, 0),  # MR grouped forces Center
            (0x10, 0, 0),  # DR linear forces Center
        ]:
            m.write_u8(p.settings_base + 7016, mode_byte)
            m.write_u8(p.settings_base + 7017, mode_byte)
            self.assertEqual(self.call(p.scope_is_fix_ui, 0), expect_fix_b0)
            self.assertEqual(self.call(p.scope_is_fix, 0), expect_fix_b0)
            self.assertEqual(self.call(p.scope_is_scroll_ui, 1), expect_scroll_b1)
            self.assertEqual(self.call(p.scope_is_scroll, 1), expect_scroll_b1)

    def test_mr_clear_guards(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        rx = ms.dat.word_swap(self.rom)
        bchk_pc = ms.fw_resolve._read_branch24_target(rx, p.scope_band_chk)
        sloop_pc = ms.fw_resolve._read_branch24_target(rx, p.scope_step_loop)
        sinit_pc = ms.fw_resolve._read_branch24_target(rx, p.scope_step_init - 2)

        m.write_u8(p.settings_base + 7016, 0x00)
        self.assertEqual(self.call(bchk_pc, 0), 0)

        self.cpu.r[7] = 5
        self.cpu.r[11] = 0
        self.assertEqual(self.call(sloop_pc, 0), 5)

        # Already initialized step (!= 0xFF): MR/DR skips scope_clear_all (preserves waterfall).
        step_addr = ms.SCOPE + 17
        m.write_u8(step_addr, 2)
        m.write_u8(0x00FF9471, 0x5A)
        self.cpu.r[1] = 4
        self.cpu.r[7] = 0
        self.cpu.r[15] = step_addr
        self.cpu.r[0] = 0x7EFFC
        m.write_u32(0x7EFFC, 0x12340)
        self.cpu.pc = ms.BASE + sinit_pc
        self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
        self.assertEqual(self.cpu.r[0], 0x7F000)
        self.assertEqual(m.read_u8(step_addr), 4)
        self.assertEqual(m.read_u8(0x00FF9471), 0x5A)

        # Cold-boot sentinel (0xFF): MR/DR still runs scope_clear_all to clear 0x00FF9471.
        m.write_u8(step_addr, 0xFF)
        m.write_u8(0x00FF9471, 0x5A)
        self.cpu.r[1] = 4
        self.cpu.r[7] = 0
        self.cpu.r[15] = step_addr
        self.cpu.r[0] = 0x7EFFC
        m.write_u32(0x7EFFC, 0x12340)
        self.cpu.pc = ms.BASE + sinit_pc
        self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
        self.assertEqual(self.cpu.r[0], 0x7F000)
        self.assertEqual(m.read_u8(step_addr), 4)
        self.assertEqual(m.read_u8(0x00FF9471), 0x00)

    def test_mr_channel_shift_delta(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        m.write_u8(p.settings_base + 7016, 0x00)  # grouped MR on band 0
        m.write_u8(p.settings_base + 6983, 0)     # Displayed Steps = ±15 (31 slots)
        m.write_u8(p.settings_base + 7012, 7)     # scope enabled
        for ch in range(3):
            m.write_u16(0x70BAE20 + 2 * ch, ch)
            m.write_u32(0x70AF4F8 + 4 * ch, 146000000 + ch * 10000)
        m.write_u8(0x70C0716, 0b111)

        # Seed STATE[0] as if center was (bank=0, ch=1), with 0xFF padding byte in slots.
        m.write_u32(ms.STATE, 0x00000001)
        m.write_u8(ms.STATE + 4, 2)
        m.write_u8(ms.STATE + 5, 31)
        for i in range(31):
            m.write_u32(ms.STATE + ms.SLOTS + i * 4, 0x00FFFFFF)
        m.write_u32(ms.STATE + ms.SLOTS + 14 * 4, 0x00FF0000)
        m.write_u32(ms.STATE + ms.SLOTS + 15 * 4, 0x00FF0001)
        m.write_u32(ms.STATE + ms.SLOTS + 16 * 4, 0x00FF0002)

        self.cpu.breakpoints.add(ms.BASE + p.scope_shift_apply)
        self.cpu.breakpoints.add(ms.BASE + p.scope_redraw + 4)

        def run_shift(target_ch):
            m.write_u8(0x4B98D, target_ch)
            self.cpu.r[0] = 0x7EFF0
            self.cpu.r[12] = 0
            self.cpu.r[13] = ms.SCOPE
            self.cpu.r[14] = 1
            self.cpu.pc = ms.BASE + p.scope_shift_entry
            self.assertEqual(self.cpu.run(500000), "breakpoint", hex(self.cpu.pc))
            return self.cpu.pc, self.cpu.r[10], self.cpu.r[8], self.cpu.r[9], self.cpu.r[14]

        # ch 1 -> ch 2: dial UP -> dir=1 (left shift), shift=1, slots refreshed
        self.assertEqual(run_shift(2), (ms.BASE + p.scope_shift_apply, 1, 1, 31, 30))
        self.assertEqual(m.read_u32(ms.STATE), 0x00000002)
        # ch 2 -> ch 2: unchanged -> noop
        self.assertEqual(run_shift(2)[0], ms.BASE + p.scope_redraw + 4)
        # ch 2 -> ch 0: dial DOWN 2 -> dir=0 (right shift), shift=2
        self.assertEqual(run_shift(0), (ms.BASE + p.scope_shift_apply, 0, 2, 31, 30))
        self.assertEqual(m.read_u32(ms.STATE), 0x00000000)

    def test_mr_scope_mode_direct_reads_forced_center(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        rx = ms.dat.word_swap(self.rom)
        ui_line_fn = ms.fw_resolve._read_branch24_target(rx, p.scope_mode_ui_line)
        cursor_fn = ms.fw_resolve._read_branch24_target(rx, p.scope_mode_cursor_src)
        band_clr_fn = ms.fw_resolve._read_branch24_target(rx, p.scope_mode_band_clr)
        self.assertEqual(cursor_fn, ms.fw_resolve._read_branch24_target(rx, p.scope_mode_cursor_wr))

        m.write_u8(p.settings_base + 6981, 1)  # FIX on band 0
        for mode_byte, expected in [(0x20, 1), (0x00, 0), (0x10, 0)]:
            m.write_u8(p.settings_base + 7016, mode_byte)
            # 1) scope_mode_ui_line: band in R3, must preserve R1, R2, R3
            self.cpu.r[1] = 0x51000
            self.cpu.r[2] = 0x52000
            self.cpu.r[3] = 0
            self.cpu.r[14] = p.settings_base
            self.cpu.r[0] = 0x7EFFC
            m.write_u32(0x7EFFC, 0x12340)
            self.cpu.pc = ms.BASE + ui_line_fn
            self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
            self.assertEqual(self.cpu.r[14], expected)
            self.assertEqual((self.cpu.r[1], self.cpu.r[2], self.cpu.r[3]), (0x51000, 0x52000, 0))

            # 2) scope_mode_cursor_src / scope_mode_cursor_wr: band in R6
            self.cpu.r[6] = 0
            self.cpu.r[14] = p.settings_base
            self.cpu.r[0] = 0x7EFFC
            m.write_u32(0x7EFFC, 0x12340)
            self.cpu.pc = ms.BASE + cursor_fn
            self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
            self.assertEqual(self.cpu.r[14], expected)

            # 3) scope_mode_band_clr: band in R1, must preserve R1
            self.cpu.r[1] = 0
            self.cpu.r[14] = p.settings_base
            self.cpu.r[0] = 0x7EFFC
            m.write_u32(0x7EFFC, 0x12340)
            self.cpu.pc = ms.BASE + band_clr_fn
            self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
            self.assertEqual(self.cpu.r[14], expected)
            self.assertEqual(self.cpu.r[1], 0)

    def test_mr_empty_channel_rf_guard(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        abort_pc = ms.BASE + p.scope_empty_rf_guard + 5
        ok_pc = ms.BASE + p.scope_empty_rf_guard + 10
        self.cpu.breakpoints.add(abort_pc)
        self.cpu.breakpoints.add(ok_pc)

        for mode_byte, scope_flags, freq_r9, expected_pc in [
            (0x20, 0x05, 0, abort_pc),  # VFO sweeping with freq=0 -> abort
            (0x00, 0x04, 0, abort_pc),  # MR scope visible but NOT sweeping -> abort
            (0x00, 0x05, 0, ok_pc),     # MR sweeping with empty center ch -> proceed
            (0x10, 0x05, 0, ok_pc),     # DR sweeping with empty center ch -> proceed
            (0x20, 0x00, 146010000, ok_pc),  # Non-zero freq -> proceed
        ]:
            m.write_u8(p.settings_base + 7016, mode_byte)
            m.write_u8(p.settings_base + 7012, scope_flags)
            self.cpu.r[0] = 0x7EFFC
            self.cpu.r[8] = 0
            self.cpu.r[9] = freq_r9
            self.cpu.pc = ms.BASE + p.scope_empty_rf_guard
            self.assertEqual(self.cpu.run(50000), "breakpoint", hex(self.cpu.pc))
            self.assertEqual(self.cpu.pc, expected_pc)

    def test_mr_squelch_and_tone_bypass(self):
        m = self.mem
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        rx = ms.dat.word_swap(self.rom)
        sq_empty_fn = ms.fw_resolve._read_branch24_target(rx, p.scope_sq_empty_ch)
        sq_tone_fn = ms.fw_resolve._read_branch24_target(rx, p.scope_sq_tone_bypass)
        sq_mode_fn = ms.fw_resolve._read_branch24_target(rx, p.scope_sq_mode_chk)

        latch = ms.fw_resolve._read_branch24_target(rx, p.scope_rx_latch)
        for band in (0, 1):
            state = p.ram_rx_base + band * 0x30
            flags = p.settings_base + 7012 + band
            m.write_u8(p.settings_base + 7010, 0x80)
            m.write_u8(flags, 5)
            m.write_u8(0x4B524 + band * 57 + 780, 3)
            m.write_u32(state, 146010000)
            self.cpu.r[8] = band
            self.assertEqual(self.call(latch), 0)
            self.assertEqual(m.read_u8(ms.RX_SWEEP + band), 1)
            self.assertEqual(m.read_u8(ms.RX_SWEEP + (band ^ 1)), 0)
            self.cpu.r[6] = band
            for swap, inhibited, tone, freq in (
                (0, 0, 0, 146010000), (1, 0, 3, 146010000),
                (0, 1, 3, 0), (1, 1, 3, 0),
            ):
                m.write_u8(state + 41, swap)
                m.write_u8(state + 32, inhibited)
                self.assertEqual(self.call(sq_tone_fn, band), tone)
                self.assertEqual(self.call(sq_empty_fn, band), freq)
            m.write_u8(state + 41, 0)
            m.write_u8(state + 32, 0)
            m.write_u32(state, 0)
            self.assertEqual(self.call(sq_empty_fn, band), 0)
            for front, tuned in ((5, 0), (5, 2), (0, 5)):
                m.write_u8(0x4B524 + band * 57 + 775, front)
                m.write_u8(state + 9, tuned)
                for status, expected in ((5, tuned), (4, front), (0, front), (1, front)):
                    m.write_u8(flags, status)
                    m.write_u8(0x50100, 0xFF)
                    self.cpu.r[14] = 0x50100
                    self.assertEqual(self.call(sq_mode_fn, band), expected)
                    self.assertEqual(m.read_u8(0x50100), 0xBF)
            # STOP before RF refresh must immediately restore all stock decisions.
            m.write_u8(flags, 0)
            m.write_u32(state, 146010000)
            self.assertEqual(self.call(sq_tone_fn, band), 3)
            self.assertEqual(self.call(sq_empty_fn, band), 0)
            self.cpu.r[8] = band
            self.call(latch)
            self.assertEqual(m.read_u8(ms.RX_SWEEP + band), 0)

    def test_single_band_foreground_uses_stock_mode(self):
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        rx = ms.dat.word_swap(self.rom)
        latch = ms.fw_resolve._read_branch24_target(rx, p.scope_rx_latch)
        mode = ms.fw_resolve._read_branch24_target(rx, p.scope_sq_mode_chk)
        m = self.mem
        for main in (0, 1):
            m.write_u8(p.settings_base + 7010, main << 6)
            m.write_u8(p.settings_base + 7012 + main, 5)
            m.write_u8(p.settings_base + 7012 + (main ^ 1), 0)
            m.write_u8(p.ram_sb_swap, 1)
            for band in (main, main ^ 1):
                m.write_u8(0x4B524 + band * 57 + 775, 5)
                m.write_u8(p.ram_rx_base + band * 0x30 + 9, 0)
                self.cpu.r[8] = band
                self.assertEqual(self.call(latch), 1)
                self.assertEqual(m.read_u8(ms.RX_SWEEP + band), int(main != band))
                self.cpu.r[6] = band
                self.cpu.r[14] = 0x50100
                self.assertEqual(self.call(mode, band), 5 if band == main else 0)

    def test_band_b_slot_validation(self):
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        m = self.mem
        m.write_u8(0x3D739, 7)
        m.write_u8(0x3D71B, 1)
        m.write_u8(0x4B98F, 2)
        for i in range(100):
            m.write_u16(0x70BAE20 + 2 * i, i)
            m.write_u32(0x70AF4F8 + 4 * i, 433000000 + 12500 * i)
        m.write_u8(0x70C0716 + 250, 0b10)
        m.write_u8(ms.SCOPE + 76 + 2, 19)
        for freq in (145000000, 146010000, 433000000):
            m.write_u32(0x70AF4F8, freq)
            for mode, valid in enumerate((1, 1, 0, 0, 0, 1)):
                m.write_u8(0x70AF4F8 + 6000, mode)
                self.assertEqual(self.call(ms.FREQ, 1), freq)
                self.assertEqual(self.call(ms.MODE, 1), mode)
                self.assertEqual(self.call(p.scope_validate, 1), valid, (freq, mode))

    def test_hardware_tone_dispatch(self):
        p = ms.fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
        hook = ms.fw_resolve._read_branch24_target(ms.dat.word_swap(self.rom), p.scope_tone_hw_bypass)
        for main in (0, 1):
            for dual, swap, flags, expected in (
                (1, 0, 5, 0), (1, 0, 0x85, 1), (0, 1, 5, 1), (0, 0, 5, 0), (1, 0, 0, 1),
            ):
                self.mem.write_u8(p.settings_base + 7010, (dual << 7) | (main << 6))
                self.mem.write_u8(p.ram_sb_swap, swap)
                self.mem.write_u8(p.settings_base + 7012 + main, flags)
                self.mem.write_u8(p.settings_base + 7012 + (main ^ 1), 0)
                for band in (main, main ^ 1):
                    self.mem.write_u8(0x4B524 + band * 57 + 780, 3)
                    self.mem.write_u32(0x4B524 + band * 57 + 766, 146010000)
                    self.cpu.r[6] = band
                    self.cpu.r[2] = 0x7EFFC + 10
                    self.cpu.r[3] = 0x7EFFC + 11
                    self.mem.write_u8(0x7EFFC + 10, 0xFF)
                    self.call(hook, band)
                    want = 1 if dual and band != main else expected
                    self.assertEqual(self.mem.read_u8(0x7EFFC + 10), want, (main, dual, swap, flags, band))
