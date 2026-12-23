"""Tests for optimized `id52 bundle -I` and the `id52 sd-app` TUI/CLI builder."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.apps import app_hub as hub
from tools.apps import bundle_tui, sd_files, storage_dump
from tools.apps.sd_loader import format as app_fmt
from tools.apps.sd_loader import sd_app_tui


class SdAppTuiAndBundleTests(unittest.TestCase):
    def test_bundle_uppercase_I_triggers_tui_and_sd_loader_defaults(self):
        registry = hub.get_module_registry()
        self.assertNotIn("sd_dump", registry)
        self.assertNotIn("sd_files", registry)
        self.assertTrue(registry["sd_loader"].default_selected)
        self.assertEqual(registry["sd_loader"].tag, "推荐")

        # Verify migrating_to_sd toggle hint when a migrating spec is present
        fake_reg = dict(registry)
        fake_reg["legacy_sd"] = hub.ModuleSpec(
            "legacy_sd", 99, 50, (), "示例迁移模块", lambda _ctx: None,
            default_selected=False, tag="迁SD", migrating_to_sd=True,
        )
        selected = {"zh_cn", "app_info", "sd_loader"}
        msg = bundle_tui._apply_toggle("legacy_sd", selected, fake_reg)
        self.assertIn("legacy_sd", selected)
        self.assertIn("id52 sd-app -I", msg)

        table = bundle_tui.render_modules_table(registry, color=False)
        self.assertIn("推荐", table)
        self.assertIn("必装", table)

        # `-I` is accepted by `id52 bundle` and invokes run_bundle_tui (cancelling returns 0)
        with patch.object(bundle_tui, "run_bundle_tui", return_value=None) as mock_tui:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = hub.main(["-I", "--plain"])
            self.assertEqual(rc, 0)
            mock_tui.assert_called_once()

    def test_sd_app_registry_and_table(self):
        reg = sd_app_tui.get_sd_app_registry()
        self.assertEqual(list(reg), ["hello", "sd_files", "sd_dump", "nes"])
        self.assertTrue(reg["hello"].ready)
        self.assertTrue(reg["sd_files"].ready)
        self.assertTrue(reg["sd_dump"].ready)
        self.assertTrue(reg["nes"].ready)

        table = sd_app_tui.render_sd_apps_table(reg, color=False)
        self.assertIn("HELLO.APP", table)
        self.assertIn("SD_FILES.APP", table)
        self.assertIn("SD_DUMP.APP", table)
        self.assertIn("就绪", table)

    def test_sd_app_build_inspect_and_fat16_image(self):
        with tempfile.TemporaryDirectory(prefix="id52-sd-app-test-") as td:
            out_dir = Path(td) / "sd_apps"
            fat_img = Path(td) / "test.img"
            reports = sd_app_tui.build_sd_apps(
                ["hello", "sd_files", "sd_dump"],
                out_dir=out_dir,
                check_disasm=True,
                fat16_img=fat_img,
            )
            self.assertEqual(len(reports), 3)
            hello_rep, files_rep, dump_rep = reports
            self.assertEqual(hello_rep.path, out_dir / "HELLO.APP")
            self.assertEqual(files_rep.path, out_dir / "SD_FILES.APP")
            self.assertEqual(dump_rep.path, out_dir / "SD_DUMP.APP")
            for rep in reports:
                self.assertTrue(rep.path.exists())
                self.assertTrue(rep.disasm_ok)
                self.assertLessEqual(rep.arena_used, app_fmt.APP_ARENA_SIZE)
                rep2 = sd_app_tui.inspect_sd_app(rep.path, check_disasm=True)
                self.assertEqual(rep2.crc32, rep.crc32)
                self.assertTrue(rep2.disasm_ok)

            self.assertEqual(hello_rep.title, "Hello RAM App")
            self.assertEqual(files_rep.title, "SD_FILES")
            self.assertEqual(dump_rep.title, "SD_DUMP")
            expected_files_ver = app_fmt.format_app_ver(sd_files.APP_VER)
            expected_dump_ver = app_fmt.format_app_ver(storage_dump.APP_VER)
            self.assertEqual(hello_rep.version_str, "v1.0.0")
            self.assertEqual(files_rep.version_str, expected_files_ver)
            self.assertEqual(dump_rep.version_str, expected_dump_ver)

            # FAT16 image contains ID-52/APPS/{HELLO,SD_FILES,SD_DUMP}.APP
            raw_img = fat_img.read_bytes()
            self.assertEqual(len(raw_img), 16 * 1024 * 1024)
            self.assertIn(b"ID-52      ", raw_img)
            self.assertIn(b"APPS       ", raw_img)
            self.assertIn(b"HELLO   APP", raw_img)
            self.assertIn(b"SD_FILESAPP", raw_img)
            self.assertIn(b"SD_DUMP APP", raw_img)
            for rep in reports:
                self.assertIn(rep.path.read_bytes(), raw_img)

            # Formatted report renders cleanly
            text = sd_app_tui.render_sd_app_report(reports, out_dir=out_dir, fat16_img=fat_img, color=False)
            self.assertIn("版本", text)
            self.assertIn("v1.0.0", text)
            self.assertIn(expected_files_ver, text)
            self.assertIn(expected_dump_ver, text)
            self.assertIn("HELLO.APP", text)
            self.assertIn("SD_FILES.APP", text)
            self.assertIn("SD_DUMP.APP", text)
            self.assertIn("0 未知", text)
            self.assertIn("SRAM Arena", text)

    def test_sd_app_cli_list_build_inspect_and_tui_fallback(self):
        with tempfile.TemporaryDirectory(prefix="id52-sd-app-cli-") as td:
            out_dir = Path(td) / "apps"

            # --list
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sd_app_tui.main(["--list", "--plain"])
            self.assertEqual(rc, 0)
            self.assertIn("HELLO.APP", buf.getvalue())
            self.assertIn("SD_FILES.APP", buf.getvalue())
            self.assertIn("SD_DUMP.APP", buf.getvalue())

            # --all
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sd_app_tui.main(["--all", "--out-dir", str(out_dir), "--plain"])
            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "HELLO.APP").exists())
            self.assertTrue((out_dir / "SD_FILES.APP").exists())
            self.assertTrue((out_dir / "SD_DUMP.APP").exists())

            # --inspect
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sd_app_tui.main(["--inspect", str(out_dir / "SD_DUMP.APP"), "--plain"])
            self.assertEqual(rc, 0)
            self.assertIn("SD_DUMP", buf.getvalue())

            # -I fallback prompt
            with (
                patch.object(sd_app_tui.curses, "wrapper", side_effect=sd_app_tui.curses.error),
                patch("builtins.input", side_effect=["", str(out_dir)]),
            ):
                choice = sd_app_tui.run_sd_app_tui(plain=True)
            self.assertIsNotNone(choice)
            assert choice is not None
            self.assertEqual(choice.slugs, ["hello", "sd_files", "sd_dump", "nes"])
            self.assertEqual(choice.out_dir, out_dir)


if __name__ == "__main__":
    unittest.main()
