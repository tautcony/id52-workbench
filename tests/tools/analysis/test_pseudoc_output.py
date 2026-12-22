import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.analysis import export_pseudoc_skeleton as skeleton
from tools.analysis.paths import BUILD


class PseudocOutputTests(unittest.TestCase):
    def test_cli_derives_directory_from_rom_or_honors_out(self):
        stats = dict(profile="test", functions=0, insns=0, bytes=0, shards=0, c_lines=0)
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp, \
                patch.object(skeleton, "export_skeleton", return_value=stats) as export, patch("builtins.print"):
            for filename, label in (("52PLUSE113.dat", "52PLUSE113"), ("126/component1.bin", "126"),
                                    ("radio/CODE_HI.BIN", "radio"), ("custom.bin", "custom")):
                rom = Path(tmp) / filename
                rom.parent.mkdir(exist_ok=True)
                rom.touch()
                skeleton.main(["--rom", str(rom)])
                self.assertEqual(export.call_args.args[1], BUILD / "pseudoc" / label)
                skeleton.main(["--rom", str(rom), "--out", "manual"])
                self.assertEqual(export.call_args.args[1], Path("manual"))
