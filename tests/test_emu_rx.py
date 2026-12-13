"""Tests for the pure-Python ID-52 Renesas RX UI emulator."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from _id52.emu import HookManager, MemoryBus, RxCpu
from _id52.emu.cli import run_p1_spec
from _id52.emu.ui_server import EmuSession


def _word_swap(insn_bytes: bytes) -> bytes:
    """Convert LE-ordered RX instruction stream into BE MDE=0 ROM layout (addr ^ 3)."""
    padded = insn_bytes + b"\x00" * ((-len(insn_bytes)) % 4)
    return b"".join(padded[i : i + 4][::-1] for i in range(0, len(padded), 4))


class TestRxEmuCore(unittest.TestCase):
    def test_memory_be_data_and_word_swapped_fetch(self):
        rom = _word_swap(bytes([0x66, 0x51, 0x02, 0x00]))  # MOV #5, R1; RTS
        mem = MemoryBus(rom)
        self.assertEqual(mem.fetch_u8(MemoryBus.ROM_BASE + 0), 0x66)
        self.assertEqual(mem.fetch_u8(MemoryBus.ROM_BASE + 1), 0x51)
        self.assertEqual(mem.fetch_u8(MemoryBus.ROM_BASE + 2), 0x02)

        mem.write_u32(0x1000, 0x12345678)
        self.assertEqual(mem.read_u8(0x1000), 0x12)
        self.assertEqual(mem.read_u16(0x1000), 0x1234)
        self.assertEqual(mem.read_u32(0x1000), 0x12345678)

    def test_hook_dispatch_and_ccrx_return(self):
        # JSR R2 (0x7F 0x12), NOP (0x03), BRK (0x00)
        rom = _word_swap(bytes([0x7F, 0x12, 0x03, 0x00]))
        mem = MemoryBus(rom)
        hooks = HookManager()
        cpu = RxCpu(mem, hooks)

        def fake_fn(c: RxCpu, m: MemoryBus) -> None:
            a = hooks.get_arg(c, m, 0)
            b = hooks.get_arg(c, m, 1)
            hooks.ret(c, m, a + b)

        hook_addr = 0x00012000
        hooks.register(hook_addr, fake_fn)

        cpu.r[0] = 0x00020000
        cpu.r[1] = 10
        cpu.r[2] = hook_addr
        # Second arg in R2 was used for JSR target; pass b=32 via stack or test R1+R2
        cpu.pc = MemoryBus.ROM_BASE
        cpu.breakpoints.add(MemoryBus.ROM_BASE + 3)  # at BRK
        reason = cpu.run(max_steps=100)
        self.assertEqual(reason, "breakpoint")
        self.assertEqual(cpu.r[1], 10 + hook_addr)
        self.assertEqual(cpu.r[0], 0x00020000)

    def test_p1_pixel_writer_matches_pcode_reference(self):
        rom_path = ROOT / "build/127/component1.bin"
        ext_path = ROOT / "build/zh/component4.patched.bin"
        spec_path = ROOT / "build/p1_render/spec.txt"
        ref_path = ROOT / "build/p1_render/text.bin"
        if not (rom_path.exists() and ext_path.exists() and spec_path.exists() and ref_path.exists()):
            self.skipTest("P1 render build artifacts not present")

        fb, steps = run_p1_spec(
            rom_path.read_bytes(),
            ext_path.read_bytes(),
            spec_path.read_text(),
        )
        self.assertGreater(steps, 1000)
        fb_le16 = bytearray(len(fb))
        fb_le16[0::2] = fb[1::2]
        fb_le16[1::2] = fb[0::2]
        self.assertEqual(bytes(fb_le16), ref_path.read_bytes())

    def test_p1_glyph_loop_and_decoder_widths(self):
        rom_path = ROOT / "build/127/component1.bin"
        ext_path = ROOT / "build/zh/component4.patched.bin"
        labels_path = ROOT / "build/p1_loop/labels.bin"
        if not (rom_path.exists() and ext_path.exists() and labels_path.exists()):
            self.skipTest("P1 loop build artifacts not present")

        mem = MemoryBus(rom_path.read_bytes(), ext_path.read_bytes())
        cpu = RxCpu(mem)
        labels = labels_path.read_bytes()
        SENTINEL = 0x0000B000
        TEXT = 0x00039000
        SP = 0x0003D000
        mem.write_u8(0x00FFA7C3, 0)
        cpu.breakpoints.add(SENTINEL)

        positions = [(5, 3), (20, 42), (20, 82), (20, 122), (20, 162), (20, 202), (20, 242)]
        widths = []
        for item, (x, top) in enumerate(positions):
            chunk = labels[item * 64 : (item + 1) * 64].split(b"\x00", 1)[0]
            mem.write_bytes(TEXT, chunk)
            mem.write_u32(SP, SENTINEL)
            mem.write_u32(SP + 4, 0x0C if item == 1 else 0x0A)
            mem.write_bytes(SP + 8, bytes([1, 1, 0, 0]))
            mem.write_u32(SP + 12, SP + 0x40)
            mem.write_u32(SP + 16, 0)
            mem.write_u16(SP + 0x40, x)
            mem.write_u16(SP + 0x42, top)
            mem.write_u16(SP + 0x44, 319)
            mem.write_u16(SP + 0x46, 279)
            cpu.r[0] = SP
            cpu.r[1] = TEXT
            cpu.r[2] = len(chunk)
            cpu.r[3] = 0
            cpu.r[4] = 0
            cpu.pc = 0xFFF10FAE
            self.assertEqual(cpu.run(max_steps=500_000), "breakpoint")
            widths.append(cpu.r[1] - x)

        self.assertEqual(widths, [100, 50, 125, 50, 50, 125, 100])

    def test_ui_session_renders_and_handles_actions(self):
        rom_path = ROOT / "build/127/component1.bin"
        ext_path = ROOT / "build/zh/component4.patched.bin"
        if not (rom_path.exists() and ext_path.exists()):
            self.skipTest("Firmware build artifacts not present")

        session = EmuSession(rom_path.read_bytes(), ext_path.read_bytes())
        png0 = session.render_png()
        self.assertTrue(png0.startswith(b"\x89PNG"))
        s0 = session.state_dict()
        self.assertEqual(s0["selected_row"], 0)

        session.handle_action({"type": "key", "key": "down"})
        s1 = session.state_dict()
        self.assertEqual(s1["selected_row"], 1)
        self.assertGreater(s1["seq"], s0["seq"])
        png1 = session.render_png()
        self.assertNotEqual(png0, png1)

        session.handle_action({"type": "hw", "hw": {"battery": 20, "tx": True}})
        self.assertEqual(session.state_dict()["hw"]["battery"], 20)
        self.assertTrue(session.state_dict()["hw"]["tx"])

    def test_cold_boot_reaches_rtos_and_vector29_tick(self):
        rom_path = ROOT / "build/127/component1.bin"
        ext_path = ROOT / "build/127/component4.bin"
        if not (rom_path.exists() and ext_path.exists()):
            self.skipTest("Firmware build artifacts not present")

        mem = MemoryBus(rom_path.read_bytes(), ext_path.read_bytes())
        hooks = HookManager()
        mem.mmio_reads[0x0008003C] = lambda a, s: 0xFF
        hooks.register(0x0007D348, lambda c, m: hooks.ret(c, m, 0))

        def eeprom_read(c: RxCpu, m: MemoryBus) -> None:
            length = c.r[3]
            if length <= 0x10000:
                m.write_bytes(c.r[2], b"\xff" * length)
            hooks.ret(c, m, 0)

        hooks.register(0xFFF01A80, eeprom_read)
        cpu = RxCpu(mem, hooks)
        cpu.pc = mem.read_u32(0xFFFFFFFC)
        self.assertEqual(cpu.pc, 0xFFFFE281)

        cpu.run(max_steps=100_000)
        self.assertEqual(cpu.intb, 0xFFE00030)
        self.assertTrue(cpu.trigger_interrupt(29, ipl=15))
        cpu.run(max_steps=50_000)
        self.assertGreater(cpu.steps, 100_000)


if __name__ == "__main__":
    unittest.main()
