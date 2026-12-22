import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.analysis import probe_memory_scope, probe_voice_recorder
from tools.analysis.paths import ASSET_OUTPUT
from tools.apps.game_2048 import generate_assets
from tools.apps.memory_scope import extract_assets as scope_assets
from tools.apps.screensaver import extract_assets as saver_assets
from tools.apps.sd_loader import menu_assets


class ProbeOutputTests(unittest.TestCase):
    def test_assets_are_generated_outside_source_directories(self):
        for module, name in ((generate_assets, "game_2048"), (scope_assets, "memory_scope"),
                             (saver_assets, "screensaver"), (menu_assets, "sd_loader")):
            self.assertEqual(module.GENERATED, ASSET_OUTPUT / name)
            self.assertNotEqual(module.GENERATED, module.ASSETS_DIR)

    def test_recorder_honors_out_without_qso_dat(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            dest = Path(tmp) / "capture"
            with patch("sys.argv", ["probe_voice_recorder", "--out", str(dest)]), \
                    patch.object(probe_voice_recorder, "make_fat32_image", side_effect=StopIteration), \
                    self.assertRaises(StopIteration):
                probe_voice_recorder.main()
            self.assertTrue(dest.is_dir())

    def test_custom_bundle_does_not_write_alongside_input(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            dat = Path(tmp) / "inputs/radio.dat"
            dat.parent.mkdir()
            dat.touch()
            probes = Path(tmp) / "outputs"
            with patch("sys.argv", ["probe_memory_scope", "--bundle", "125", "--dat", str(dat)]), \
                    patch.object(probe_memory_scope, "PROBES", probes), \
                    patch.object(probe_memory_scope, "unpack", side_effect=StopIteration), \
                    self.assertRaises(StopIteration):
                probe_memory_scope.main()
            self.assertEqual(list(dat.parent.iterdir()), [dat])
            self.assertTrue((probes / "125/scope/radio").is_dir())
