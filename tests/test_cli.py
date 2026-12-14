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
    def test_grouped_help_names_the_selected_action(self):
        for group, actions in (
            ("text", ["render-glyphs", "measure-width", "render-lines"]),
            ("screenshot", ["check", "match-font"]),
            ("update", ["check", "package", "audit"]),
        ):
            for action in actions:
                with self.subTest(group=group, action=action):
                    output = io.StringIO()
                    with redirect_stdout(output), self.assertRaises(SystemExit) as exit_code:
                        firmware.main([group, action, "--help"])
                    self.assertEqual(exit_code.exception.code, 0)
                    self.assertIn(f"id52 {group} {action}", output.getvalue())

    def test_ui_help_only_offers_runtime_options(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as status:
            ui_server.main(["--help"])
        self.assertEqual(status.exception.code, 0)
        self.assertIn("--eeprom", output.getvalue())
        self.assertNotIn("disasm", output.getvalue())
        self.assertNotIn("render-glyphs", output.getvalue())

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
