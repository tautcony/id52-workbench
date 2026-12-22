"""Command routing for the firmware tools and RX emulator."""

import hashlib
import io
import random
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from emu import ui_server
from emu.core.storage import PARTS
from tests.support.runtime_fixture import write_runtime
from tools._id52 import cli as firmware
from tools._id52.progress import Progress


class CommandTests(unittest.TestCase):
    def test_build_progress_for_terminal_and_log(self):
        for tty in (True, False):
            stream = io.StringIO()
            with self.subTest(tty=tty), redirect_stderr(stream), patch.object(stream, "isatty", return_value=tty):
                progress = Progress(True, 1)
                progress.stage("测试")
                for done in range(101):
                    progress.count("压缩", done, 100)
                progress.finish("完成")
                output = stream.getvalue()
                self.assertIn("[1/1]", output)
                self.assertIn("100%  100/100", output)
                self.assertEqual("\r" in output, tty)
                if not tty:
                    self.assertEqual(output.count("压缩"), 5)

    def test_build_failure_and_quiet_mode(self):
        with TemporaryDirectory(prefix="id52-test-") as tmp:
            for flag in ([], ["--no-progress"]):
                stream = io.StringIO()
                with redirect_stderr(stream), self.assertRaises(SystemExit):
                    firmware.main(["build", "--dat", str(Path(tmp) / "missing.dat"), "--no-pack", *flag])
                self.assertEqual("[1/6]" in stream.getvalue(), not flag)
                self.assertIn("missing.dat", stream.getvalue())
                self.assertNotIn("构建完成", stream.getvalue())

    def test_compression_progress_tracks_input_without_changing_bytes(self):
        data = bytes(range(256)) * 600
        counts = []
        encoded = firmware.dat.lzss_compress(data, progress=lambda done, total: counts.append((done, total)))
        self.assertEqual(encoded, firmware.dat.lzss_compress(data))
        self.assertEqual(counts[0], (0, len(data)))
        self.assertEqual(counts[-1], (len(data), len(data)))
        self.assertGreater(len(counts), 2)
        self.assertEqual(counts, sorted(counts))

    def test_lzss_matches_previous_output_across_index_resets(self):
        rng = random.Random(52)
        window = rng.randbytes(4078)
        data = window * 2 + bytes(range(255)) * 500 + b"abcde" * 15000 + bytes(65536) + rng.randbytes(200)
        encoded = firmware.dat.lzss_compress(data)
        self.assertEqual(hashlib.sha256(encoded).hexdigest(),
                         "922adb827e65c4bd256faa8b9a1eab6c797da58d2d6712c72386fed535eb2ed5")
        self.assertEqual(firmware.dat.lzss_decompress(encoded, len(data)), data)

    def test_lzss_initial_window_overlap_and_bad_streams(self):
        decode = firmware.dat.lzss_decompress
        self.assertEqual(decode(bytes.fromhex("00 ee ff"), 18), bytes(18))
        self.assertEqual(decode(bytes.fromhex("03 41 42 ee ff"), 20), b"AB" * 10)
        for raw, length in (("", 1), ("01", 1), ("00 ee", 3), ("00 ee ff", 17), ("01 41 42", 1)):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode(bytes.fromhex(raw), length)

    def test_pack_validates_reused_blocks_on_final_readback(self):
        codec = firmware.dat
        versions = ["1.00"] * 7
        images = [b"abcdefgh" * 10] * 4
        original = codec.pack(images, versions)
        size = codec.parse_header(original)["sizes"][0][0]
        stored = original[codec.HEADER_SIZE:codec.HEADER_SIZE + size]
        images[0] = b"12345678" * 10
        with self.assertRaisesRegex(ValueError, "component1"):
            codec.pack(images, versions, [stored, None, None, None])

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
            TemporaryDirectory(prefix="id52-test-") as tmp,
            patch.object(firmware.preview, "PREVIEW", Path(tmp) / "preview"),
            patch.object(firmware.preview.subprocess, "Popen") as process,
            patch.object(firmware.preview.webbrowser, "open") as show,
            redirect_stdout(io.StringIO()),
        ):
            process.return_value.__enter__.return_value.wait.return_value = 0
            self.assertEqual(firmware.main(["preview"]), 0)
            workspace = (Path(tmp) / "preview").resolve()
            commands = [call.args[0] for call in process.call_args_list]
            self.assertEqual(commands[0][2:], ["unpack", "52E127.dat", str(workspace / "components")])
            for command in commands[1:]:
                self.assertEqual(command[-2:], ["--out", str(workspace)])
            steps = [command[2:4] for command in commands]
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

    def test_dat_rejects_directory_and_attach(self):
        for options in (["--dir", "device"], ["mcp"]):
            with self.subTest(options=options), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ui_server.main([*options, "--dat", "firmware.dat"])

    @unittest.skipUnless(Path("52E127.dat").is_file(), "requires factory 52E127.dat")
    def test_dat_uses_temporary_device(self):
        with TemporaryDirectory(prefix="id52-test-") as tmp:
            source = Path(tmp) / "settings.bin"
            settings = b"x" * 0x40000
            source.write_bytes(settings)
            with (
                patch.object(ui_server, "ThreadingHTTPServer") as server,
                patch.object(ui_server, "make_handler") as handler,
                patch.object(ui_server, "sys") as runtime,
                redirect_stdout(io.StringIO()),
            ):
                runtime.implementation.name = "cpython"

                def check_device():
                    path = handler.call_args.args[0].eeprom_path
                    self.assertNotEqual(path, source)
                    self.assertEqual(path.read_bytes(), settings)
                    path.write_bytes(b"changed")

                server.return_value.serve_forever.side_effect = check_device
                ui_server.main(["--dat", "52E127.dat", "--eeprom", str(source)])
                self.assertFalse(handler.call_args.args[0].eeprom_path.parent.exists())
                self.assertEqual(source.read_bytes(), settings)

    def test_icf_conversion_and_storage_modes(self):
        with TemporaryDirectory(prefix="id52-test-") as tmp:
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

            fw_dir = root / "fw"
            write_runtime(fw_dir)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ui_server.main(["--eeprom", str(clone), "--dir", str(fw_dir)])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ui_server.main(["--icf", str(clone)])
            with (
                patch.object(ui_server, "ThreadingHTTPServer"),
                patch.object(ui_server, "make_handler") as handler,
                patch.object(ui_server, "sys") as runtime,
                redirect_stdout(io.StringIO()),
            ):
                runtime.implementation.name = "cpython"
                ui_server.main(["--icf", str(clone), "--dir", str(fw_dir)])
                self.assertEqual(len(handler.call_args.args[0].dsp_rom), PARTS["spi"].size)
            for flag, path in [("--icf", clone), ("--eeprom", raw)]:
                with (
                    patch.object(ui_server, "ThreadingHTTPServer"),
                    patch.object(ui_server, "make_handler") as handler,
                    patch.object(ui_server, "sys") as runtime,
                    redirect_stdout(io.StringIO()),
                ):
                    runtime.implementation.name = "cpython"
                    ui_server.main([flag, str(path), "--dir", str(fw_dir)])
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
        with TemporaryDirectory(prefix="id52-test-") as tmp:
            rom = Path(tmp) / "rom.bin"
            rom.write_bytes(bytes.fromhex("00000002"))
            output = io.StringIO()
            with redirect_stdout(output):
                status = firmware.main(["disasm", "0xffe00000", "0xffe00001", "--rom", str(rom)])
            self.assertEqual(status, 0)
            self.assertIn("RTS", output.getvalue())

    def test_emu_backend_uses_existing_spec_without_preparation(self):
        with TemporaryDirectory(prefix="id52-test-") as tmp:
            flash = Path(tmp) / "flash.bin"
            flash.write_bytes(b"flash")
            with patch("tools.analysis.research.glyphs.render_frame", return_value=2) as render:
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
