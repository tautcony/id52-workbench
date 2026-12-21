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
