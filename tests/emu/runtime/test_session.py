"""Emulator session, CLI startup, diagnostics, message timer, and rendering unit tests."""

from __future__ import annotations

import io
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, call, patch

from emu import MemoryBus, RxCpu
from emu.core.cpu import RxTrap
from emu.core.storage import Mounts
from emu.runtime.images import DeviceImages
from emu.runtime.session import EmuSession
from tests.support.firmware_cache import load_firmware_components, load_zh_patched_ext
from tools._id52 import dat
from tools._id52.text import run_text
from tools.analysis.paths import FIXTURES
from tools.analysis.research.glyphs import render_glyphs


def _word_swap(insn_bytes: bytes) -> bytes:
    """Convert LE-ordered RX instruction stream into BE MDE=0 ROM layout (addr ^ 3)."""
    padded = insn_bytes + b"\x00" * ((-len(insn_bytes)) % 4)
    return b"".join(padded[i : i + 4][::-1] for i in range(0, len(padded), 4))


class TestEmulatorCLI(unittest.TestCase):
    def test_cpython_starts_without_warmup(self):
        from emu import ui_server

        device = DeviceImages(mounts=Mounts(outputs={"rx-code": Path("rx-code.bin")}))
        with (
            patch.object(ui_server, "sys") as runtime,
            patch.object(ui_server, "open_directory", return_value=device),
            patch.object(ui_server, "EmuSession") as session,
            patch.object(ui_server, "ThreadingHTTPServer"),
            patch("builtins.print") as output,
        ):
            runtime.implementation.name = "cpython"
            ui_server.main(["--no-browser", "--dir", "device"])
        output.assert_any_call(f"RX CPU 后端 {ui_server.cpu_backend().description}", file=runtime.stderr)
        session.assert_called_once_with(b"", b"", eeprom=b"", snapshot=None, sd_image=None, mounts=device.mounts)
        session.return_value.handle_action.assert_not_called()

    def test_pypy_warmup_uses_disposable_session(self):
        from emu import ui_server

        warm, live = Mock(), Mock()
        mounts = Mounts(
            inputs={"sub-code": Path("sub-code.bin")},
            outputs={"rx-code": Path("rx-code.bin")},
            overrides={"spi": (Path("dsp.bin"), 0x40000)},
        )
        device = DeviceImages(mounts=mounts, eeprom=b"abc", eeprom_path=Path("test.bin"))
        with (
            patch.object(ui_server, "sys") as runtime,
            patch.dict(sys.modules, {"pypyjit": Mock()}),
            patch.object(ui_server, "open_directory", return_value=device),
            patch.object(ui_server, "EmuSession", side_effect=[warm, live]) as session,
            patch.object(ui_server, "make_handler") as handler,
            patch.object(ui_server, "ThreadingHTTPServer"),
            patch("builtins.print"),
        ):
            runtime.implementation.name = "pypy"
            ui_server.main(["--no-browser", "--eeprom", "test.bin", "--dir", "device"])
        read_only = Mounts(inputs={**mounts.inputs, **mounts.outputs}, overrides=mounts.overrides)
        self.assertEqual(session.call_args_list, [
            call(b"", b"", eeprom=b"abc", mounts=read_only),
            call(b"", b"", eeprom=b"abc", snapshot=None, sd_image=None, mounts=mounts),
        ])
        self.assertNotIn("eeprom_path", vars(warm))
        self.assertEqual(live.eeprom_path, Path("test.bin"))
        warm.handle_action.assert_called_once_with({"type": "tick", "count": 600})
        live.handle_action.assert_not_called()
        handler.assert_called_once_with(live)


class SessionCoreTests(unittest.TestCase):
    def test_eeprom_read_write_and_reset(self):
        rom = bytearray(0x200000)
        rom[:4] = _word_swap(bytes.fromhex("2e 00"))
        rom[-4:] = MemoryBus.ROM_BASE.to_bytes(4, "big")
        session = EmuSession(bytes(rom), b"", eeprom=b"abc")

        self.assertEqual(bytes(session.eeprom[:4]), b"abc\xff")
        self.assertIs(session.eeprom_dev.data, session.eeprom)
        session.eeprom[0x3FFFD:0x40000] = b"abc"
        session.handle_action({"type": "reset"})
        self.assertEqual(bytes(session.eeprom[:4]), b"abc\xff")
        self.assertEqual(bytes(session.eeprom[0x3FFFD:0x40000]), b"abc")
        self.assertIs(session.eeprom_dev.data, session.eeprom)

    def test_menu_pixel_writer_matches_pcode_reference(self):
        comps = load_firmware_components(127)
        zh_ext = load_zh_patched_ext()
        spec_path = FIXTURES / "p1_render/spec.txt"
        ref_path = FIXTURES / "p1_render/text.bin"
        if comps is None or zh_ext is None or not (spec_path.exists() and ref_path.exists()):
            self.skipTest("Menu render build artifacts not present")

        fb, steps = render_glyphs(comps[0], zh_ext, spec_path.read_text())
        self.assertGreater(steps, 1000)
        fb_le16 = bytearray(len(fb))
        fb_le16[0::2] = fb[1::2]
        fb_le16[1::2] = fb[0::2]
        self.assertEqual(bytes(fb_le16), ref_path.read_bytes())

    def test_menu_glyph_loop_and_decoder_widths(self):
        comps = load_firmware_components(127)
        zh_ext = load_zh_patched_ext()
        labels_path = FIXTURES / "p1_loop/labels.bin"
        if comps is None or zh_ext is None or not labels_path.exists():
            self.skipTest("Menu text loop build artifacts not present")

        mem = MemoryBus(comps[0], zh_ext)
        cpu = RxCpu(mem)
        labels = labels_path.read_bytes()
        SENTINEL = 0x0000B000
        TEXT = 0x00039000
        SP = 0x0003D000
        mem.write_u8(0x00FFA7C3, 0)
        cpu.breakpoints.add(SENTINEL)

        positions = [(5, 3), (20, 42), (20, 82), (20, 122), (20, 162), (20, 202), (20, 242)]
        font = dat.read_fonts(comps[0], zh_ext)[0]
        self.assertEqual(len(labels), len(positions) * 64)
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
            expected = run_text(chunk, font, zh_ext, mode=1)["advance_px"]
            self.assertGreater(expected, 0)
            self.assertEqual(cpu.r[1] - x, expected, f"menu label {item}")

    def test_ui_session_renders_and_handles_actions(self):
        comps = load_firmware_components(127)
        zh_ext = load_zh_patched_ext()
        if comps is None or zh_ext is None:
            self.skipTest("Firmware build artifacts not present")
        rom, _ext, dsp_rom = comps

        session = EmuSession(rom, zh_ext, dsp_rom=dsp_rom)
        png0 = session.render_png()
        self.assertTrue(png0.startswith(b"\x89PNG"))
        s0 = session.state_dict()
        self.assertEqual(s0["steps"], 60_000)

        session.handle_action({"type": "tick"})
        s1 = session.state_dict()
        self.assertGreater(s1["steps"], s0["steps"])
        self.assertGreater(s1["seq"], s0["seq"])

        session.handle_action({"type": "reset"})
        self.assertEqual(session.state_dict()["steps"], 60_000)

    def test_parse_icf_and_real_icf_if_present(self):
        from emu.utils.icf import parse_icf

        icf = "38670001\r\n#Comment=\r\n#MapRev=3\r\n0000001004DEADBEEF\r\n#CD=00\r\n"
        img = parse_icf(icf)
        self.assertEqual(len(img), 0x40000)
        self.assertEqual(img[0x10:0x14], bytes.fromhex("DEADBEEF"))
        self.assertEqual(img[0:4], b"\xff\xff\xff\xff")

        real_icf = FIXTURES / "52_JPN_250909.icf"
        if real_icf.exists():
            parsed = parse_icf(real_icf.read_text(encoding="ascii"))
            self.assertEqual(len(parsed), 0x40000)
            self.assertIn(b"IcomCloneFormat3", parsed)


class DiagnosticsTests(unittest.TestCase):
    def _session(self):
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(bytes(0x200000), b"")
        session._run_steps = Mock()
        session.status = "max_steps"
        return session

    def test_image_diagnostics_validate_headers_without_version_gate(self):
        from emu.utils.firmware import image_diagnostics

        for firmware, rx in (("1.27-000", "V4.01"), ("1.22-000", "V3.55")):
            with self.subTest(firmware=firmware):
                rom = bytearray(0x200000)
                rom[:8] = firmware.encode("ascii")
                rom[0x1C:0x28] = f"DX3867 {rx}".encode("ascii")
                diagnostics = image_diagnostics(bytes(rom))
                self.assertTrue(diagnostics["valid"])
                self.assertEqual(diagnostics["firmware"], firmware)
                self.assertEqual(diagnostics["rx"], rx)
        self.assertFalse(image_diagnostics(bytes(0x200000))["valid"])

    def test_trap_logs_once_and_reports_pc(self):
        session = self._session()
        session.cpu.pc = 0xFFE12345
        session.cpu.run = Mock(side_effect=RxTrap("Unhandled opcode 0x00 at 0xFFE12345"))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            EmuSession._run_steps(session, 10)
            EmuSession._run_steps(session, 10)
        log = stderr.getvalue()
        self.assertIn("固件执行异常", log)
        self.assertIn("0xFFE12345", log)
        self.assertEqual(log.count("固件执行异常"), 1)
        self.assertTrue(session.status.startswith("trap:"))

    def test_stall_logs_pc_and_mmio_register_hint(self):
        from emu.runtime.session import STALL_TICKS

        session = self._session()
        session.cpu.pc = 0xFFE96E45
        session.cpu.r[12] = 0x0008708A
        stderr = io.StringIO()
        with redirect_stderr(stderr), patch("emu.runtime.machine.STEPS_PER_TICK", 1):
            session._advance_ticks(STALL_TICKS)
        log = stderr.getvalue()
        self.assertIn("固件执行停滞", log)
        self.assertIn("0xFFE96E45", log)
        self.assertIn("R12=0x0008708A", log)
        self.assertEqual(log.count("固件执行停滞"), 1)


class MessageTimerTests(unittest.TestCase):
    def setUp(self):
        with patch.object(EmuSession, "_run_steps"):
            self.session = EmuSession(bytes(0x200000), b"")
        self.session._run_steps = Mock()
        self.mem = self.session.mem
        self.mem.write_u32(0x3F4BC, 122)
        self.mem.write_u16(0x3F4C2, 500)

    def test_scheduled_input_reaches_peripherals_without_writing_guest_state(self):
        self.session.schedule_encoder({"encoder": "VOL", "delta": 1})
        self.session._advance_ticks(1)
        assert self.session.subcpu is not None
        assert self.session.keypad is not None
        self.assertEqual(self.session.subcpu.encoders[1], 1)
        self.assertGreaterEqual(len(self.session.subcpu._rx_queue), 1)
        self.mem.write_u8(0x4BE0C, 1)
        self.session.schedule_key({"key": "MENU"})
        self.session._advance_ticks(1)
        self.assertEqual(self.mem.read_u8(0x4BE0C), 1)
        self.assertIn("MENU", self.session.keypad.pressed_keys)

    def test_no_host_timer_compensation(self):
        self.session._advance_ticks(8)
        self.assertEqual(self.mem.read_u16(0x44FD8), 0)
        self.assertEqual(self.mem.read_u16(0x4BA11), 0)

    def test_back_reaches_keypad_while_guest_notice_is_active(self):
        self.session.schedule_key({"key": "V_MHZ"})
        self.session._advance_ticks(1)
        self.assertEqual(self.mem.read_u16(0x44FD8), 0)
        self.assertEqual(self.mem.read_u32(0x3F4BC), 122)
        assert self.session.keypad is not None
        self.assertIn("V_MHZ", self.session.keypad.pressed_keys)

    def test_confirmation_and_untimed_prompts_keep_key_handling(self):
        for timeout, accept, cancel in [(500, 1, 0), (500, 0, 1), (0, 0, 0), (65535, 0, 0)]:
            with self.subTest(timeout=timeout, accept=accept, cancel=cancel):
                self.mem.write_u16(0x3F4C2, timeout)
                self.mem.write_u32(0x3F4C8, accept)
                self.mem.write_u32(0x3F4CC, cancel)
                self.session.handle_action({"type": "key_hold", "key": "V_MHZ"})
                self.assertEqual(self.session._active_key, "V_MHZ")
                self.assertEqual(self.mem.read_u16(0x44FD8), 0)


class HardwareDiagnosticsTests(unittest.TestCase):
    def test_session_reports_image_and_bus_diagnostics_for_non_127(self):
        rom = bytearray(0x200000)
        rom[:8] = b"1.22-000"
        rom[0x1C:0x2C] = b"DX3867 V3.55    "
        with patch.object(EmuSession, "_run_steps"):
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                hardware = EmuSession(bytes(rom), b"", diagnostics=True)

        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(hardware.hooks._hooks, {})
        self.assertEqual(hardware.mem.mmio_reads, {})
        self.assertIsNone(hardware.firmware_warning)

        hardware.mem.current_pc = 0xFFE12345
        hardware.mem.read_u8(0x0008C050)
        hardware.mem.read_u8(0x00081000)
        diagnostics = hardware.device_diagnostics()
        self.assertEqual(diagnostics["mode"], "hardware")
        self.assertIsNone(diagnostics["firmware_warning"])
        self.assertTrue(diagnostics["image"]["valid"])
        self.assertEqual(diagnostics["image"]["firmware"], "1.22-000")
        self.assertNotIn("0x0008C050", diagnostics["unimplemented_mmio"])
        self.assertEqual(diagnostics["unimplemented_mmio"]["0x00081000"]["reads"], 1)


if __name__ == "__main__":
    unittest.main()
