"""Command routing for the firmware tools and RX emulator."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from emu import ui_server
from tools._id52 import cli as firmware


class CommandTests(unittest.TestCase):
    def test_top_level_help_groups_commands_without_changing_routing(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(firmware.main([]), 0)
        help_text = output.getvalue()
        workflow, checks = help_text.split("验证与测试")
        self.assertIn("主流程", workflow)
        self.assertIn("  build ", workflow)
        self.assertIn("  screenshot ", checks)
        self.assertIn("  update ", checks)

    def test_grouped_help_names_the_selected_action(self):
        for group, actions in (
            ("text", ["render-glyphs", "measure-width", "render-lines"]),
            ("screenshot", ["check", "match-font"]),
            ("update", ["check"]),
        ):
            for action in actions:
                with self.subTest(group=group, action=action):
                    output = io.StringIO()
                    with redirect_stdout(output), self.assertRaises(SystemExit) as exit_code:
                        firmware.main([group, action, "--help"])
                    self.assertEqual(exit_code.exception.code, 0)
                    self.assertIn(f"id52 {group} {action}", output.getvalue())

    def test_preview_opens_comparison_without_running_verification(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(firmware.preview, "__file__", str(Path(tmp) / "tools/_id52/preview.py")),
            patch.object(firmware.preview.subprocess, "Popen") as process,
            patch.object(firmware.preview.webbrowser, "open") as show,
            redirect_stdout(io.StringIO()),
        ):
            process.return_value.__enter__.return_value.wait.return_value = 0
            self.assertEqual(firmware.main(["preview"]), 0)
            steps = [call.args[0][2:4] for call in process.call_args_list]
            self.assertEqual(steps[1:], [["preview", step] for step in
                                         ("baseline", "inject", "patch", "render-real", "splice")])
            show.assert_called_once()
            self.assertTrue(show.call_args.args[0].endswith("/page_en-jp-zh_splice.png"))
            show.reset_mock()
            self.assertEqual(firmware.main(["preview", "--no-open"]), 0)
            show.assert_not_called()

    def test_ui_help_only_offers_runtime_options(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as status:
            ui_server.main(["--help"])
        self.assertEqual(status.exception.code, 0)
        self.assertIn("--eeprom", output.getvalue())
        self.assertNotIn("disasm", output.getvalue())
        self.assertNotIn("render-glyphs", output.getvalue())

    def test_icf_conversion_and_storage_modes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, clone, restored = root / "a.bin", root / "a.icf", root / "b.bin"
            image = b"abc" + b"\xff" * (0x40000 - 4) + b"x"
            raw.write_bytes(image)
            firmware.main(["icf", str(raw), str(clone)])
            original = clone.read_bytes()
            firmware.main(["icf", str(clone), str(restored)])
            self.assertEqual(restored.read_bytes(), image)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ui_server.main([])

            rom = root / "rom"
            rom.write_bytes(bytes(0x1ffffc) + bytes.fromhex("ffe00000"))
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ui_server.main(["--eeprom", str(clone), "--rom", str(rom), "--dsp", str(rom), "--ext", str(rom)])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ui_server.main(["--icf", str(clone), "--rom", str(rom), "--ext", str(rom)])
            fw_dir = root / "fw"
            fw_dir.mkdir()
            (fw_dir / "component1.bin").write_bytes(rom.read_bytes())
            (fw_dir / "component3.bin").write_bytes(bytes(0x40000))
            (fw_dir / "component4.bin").write_bytes(rom.read_bytes())
            with (
                patch.object(ui_server, "ThreadingHTTPServer"),
                patch.object(ui_server, "make_handler") as handler,
                patch.object(ui_server, "sys") as runtime,
                redirect_stdout(io.StringIO()),
            ):
                runtime.implementation.name = "cpython"
                ui_server.main(["--icf", str(clone), "--dir", str(fw_dir)])
                self.assertEqual(len(handler.call_args.args[0].dsp_rom), 0x40000)
            for flag, path in [("--icf", clone), ("--eeprom", raw)]:
                with (
                    patch.object(ui_server, "ThreadingHTTPServer"),
                    patch.object(ui_server, "make_handler") as handler,
                    patch.object(ui_server, "sys") as runtime,
                    redirect_stdout(io.StringIO()),
                ):
                    runtime.implementation.name = "cpython"
                    ui_server.main([flag, str(path), "--rom", str(rom), "--dsp", str(rom), "--ext", str(rom)])
                    session = handler.call_args.args[0]
                    # Write b"Z" to EEPROM physical address 0x00001 via real PORT1 I2C bit-bang.
                    from emu.hardware.board.eeprom import SCL_PIN, SDA_PIN
                    from emu.hardware.onchip.gpio import GPIO_BASE, PORT1
                    def _scl(lvl, s=session):
                        podr = s.mem.read_u8(GPIO_BASE + 0x20 + PORT1)
                        podr = (podr | (1 << SCL_PIN)) if lvl else (podr & ~(1 << SCL_PIN))
                        s.mem.write_u8(GPIO_BASE + 0x20 + PORT1, podr)
                        s.mem.write_u8(GPIO_BASE + 0x00 + PORT1, s.mem.read_u8(GPIO_BASE + 0x00 + PORT1) | (1 << SCL_PIN))
                    def _sda(low, s=session):
                        if low:
                            s.mem.write_u8(GPIO_BASE + 0x20 + PORT1, s.mem.read_u8(GPIO_BASE + 0x20 + PORT1) & ~(1 << SDA_PIN))
                            s.mem.write_u8(GPIO_BASE + 0x00 + PORT1, s.mem.read_u8(GPIO_BASE + 0x00 + PORT1) | (1 << SDA_PIN))
                        else:
                            s.mem.write_u8(GPIO_BASE + 0x00 + PORT1, s.mem.read_u8(GPIO_BASE + 0x00 + PORT1) & ~(1 << SDA_PIN))
                    def _tx(b):
                        for i in range(7, -1, -1):
                            _sda(((b >> i) & 1) == 0)
                            _scl(1)
                            _scl(0)
                        _sda(False)
                        _scl(1)
                        _scl(0)
                    _sda(False)
                    _scl(1)
                    _sda(True)
                    _scl(0)  # START
                    for byte in (0xA0, 0x00, 0x01, ord("Z")):
                        _tx(byte)
                    _sda(True)
                    _scl(1)
                    _sda(False)  # STOP
                    self.assertEqual(session.eeprom[:3], b"aZc")
            self.assertEqual(clone.read_bytes(), original)
            self.assertEqual(raw.read_bytes(), b"aZc" + image[3:])

    def test_disasm_reads_rom(self):
        with TemporaryDirectory() as tmp:
            rom = Path(tmp) / "rom.bin"
            rom.write_bytes(bytes.fromhex("00000002"))
            output = io.StringIO()
            with redirect_stdout(output):
                status = firmware.main(["disasm", "0xffe00000", "0xffe00001", "--rom", str(rom)])
            self.assertEqual(status, 0)
            self.assertIn("RTS", output.getvalue())

    def test_emu_backend_uses_existing_spec_without_preparation(self):
        with TemporaryDirectory() as tmp:
            flash = Path(tmp) / "flash.bin"
            flash.write_bytes(b"flash")
            with patch("tools._id52.research.glyphs.render_frame", return_value=2) as render:
                status = firmware.main([
                    "text", "render-glyphs", "--backend", "emu", "--spec", "menu.txt",
                    "--ext", str(flash), "--rom", "rom.bin", "--out", "output.bin",
                ])
            self.assertEqual(status, 2)
            self.assertEqual(render.call_args.args[:4], (
                Path("rom.bin"), b"flash", Path("menu.txt"), Path("output.bin"),
            ))

    def test_rejects_other_backend_options(self):
        for backend, option in (("ghidra", "--spec"), ("emu", "--verify")):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as status:
                firmware.main(["text", "render-glyphs", "--backend", backend, option, "file"])
            self.assertEqual(status.exception.code, 2)
