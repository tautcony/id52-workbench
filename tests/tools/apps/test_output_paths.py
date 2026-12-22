import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tools.analysis.paths import BUILD, SD_APPS
from tools.apps import app_hub, bundle_tui, sd_files, storage_dump
from tools.apps.sd_loader import demo_app, sd_app_tui


class OutputPathTests(unittest.TestCase):
    def test_bundle_uses_base_name_unless_overridden(self):
        with patch.object(app_hub, "build_bundle_dat") as build, patch.object(app_hub, "print_inspect"):
            for base in ("52E122.dat", "52E126.dat", "custom/image.v2.dat"):
                app_hub.main(["--base", base, "--with", "sd_loader"])
                self.assertEqual(build.call_args.args[0], BUILD / "bundles" / f"{Path(base).stem}-bundle.dat")
            app_hub.main(["--base", "52E123.dat", "--with", "sd_loader", "--out", "mine.dat"])
            self.assertEqual(build.call_args.args[0], Path("mine.dat"))

    def test_sd_app_builders_share_destination(self):
        self.assertEqual(SD_APPS, BUILD / "sd_apps")
        self.assertEqual(sd_app_tui.DEFAULT_SD_APPS_DIR, SD_APPS)
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp, contextlib.redirect_stdout(io.StringIO()):
            for module, filename in ((demo_app, "HELLO.APP"), (sd_files, "SD_FILES.APP"), (storage_dump, "SD_DUMP.APP")):
                with patch.object(module, "SD_APPS", Path(tmp)), patch("sys.argv", [module.__name__]):
                    module.main()
                self.assertTrue((Path(tmp) / filename).is_file())

    @patch("curses.has_colors", return_value=False)
    @patch("curses.curs_set")
    def test_tui_paths_follow_inputs_until_customized(self, *_):
        screen = Mock()
        screen.getmaxyx.return_value = (50, 160)
        for custom in (None, Path("custom.dat")):
            screen.getch.side_effect = [ord("b"), ord("s"), 10]
            with patch.object(bundle_tui, "_prompt_line", side_effect=["52E123.dat", None]):
                choice = bundle_tui._curses_selector(
                    screen, app_hub.get_module_registry(), default_out=custom, default_base=Path("52E125.dat"),
                    default_selected={"sd_loader"}, default_bank1=None,
                )
            self.assertEqual(choice.out_path, custom or BUILD / "bundles/52E123-bundle.dat")
            self.assertEqual(choice.export_sd_apps_dir, SD_APPS)
        for custom in (None, Path("custom.img")):
            screen.getch.side_effect = [ord("o"), 10] if custom else [ord("o"), ord("m"), 10]
            with patch.object(bundle_tui, "_prompt_line", side_effect=["elsewhere", None]):
                choice = sd_app_tui._curses_sd_app_selector(
                    screen, sd_app_tui.get_sd_app_registry(), default_out_dir=SD_APPS,
                    default_selected={"hello"}, default_check_disasm=True, default_fat16_img=custom,
                )
            self.assertEqual(choice.fat16_img, custom or Path("elsewhere/id52-sd-apps.img"))
