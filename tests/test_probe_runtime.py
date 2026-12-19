import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from emu.core.storage import PARTS
from emu.hardware.onchip.sdhi import SdCard
from emu.runtime.images import IMAGES, open_directory
from tools.analysis.paths import DEFAULT_EEPROM, FIXTURES
from tools.analysis.probe_hw import build_parser, create_runtime_session, probe_rom, session_for_args


class RuntimeProbeTests(unittest.TestCase):
    def test_runtime_mounts_are_read_only_and_boot_advances(self):
        with TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp)
            for key, filename in IMAGES.items():
                with (root / filename).open("wb") as stream:
                    stream.truncate(PARTS[key].size)
            (root / "eeprom.bin").write_bytes(bytes(0x40000))
            (root / "sd.img").write_bytes(bytes(0x80000))
            with (root / "rx-code.bin").open("r+b") as stream:
                stream.seek(PARTS["rx-code"].offset)
                stream.write(b"TEST")
            device = open_directory(root, read_only=True)
            self.assertEqual(device.mounts.outputs, {})
            self.assertEqual(device.mounts.inputs["rx-code"], root / "rx-code.bin")
            self.assertIsNone(device.eeprom_path)
            self.assertIsNone(device.sd_path)
            args = build_parser().parse_args(["find-ref", "--runtime-dir", tmp])
            self.assertEqual(probe_rom(args)[:4], b"TEST")
            with patch("tools.analysis.probe_hw.EmuSession") as session_type:
                create_runtime_session(root, 12, diagnostics=True)
            kwargs = session_type.call_args.kwargs
            self.assertEqual(kwargs["mounts"].outputs, {})
            self.assertEqual(kwargs["sd_image"], device.sd_image)
            chip = kwargs["mounts"].load("rx-data")
            chip.commit(0, b"changed")
            self.assertEqual(chip.data[:7], b"changed")
            self.assertEqual((root / "rx-data.bin").read_bytes()[:7], bytes(7))
            card = SdCard(kwargs["sd_image"], path=device.sd_path)
            card.write_sector(0, b"x" * 512)
            self.assertEqual(kwargs["sd_image"][:512], b"x" * 512)
            self.assertEqual((root / "sd.img").read_bytes()[:512], bytes(512))
            self.assertTrue(kwargs["diagnostics"])
            session_type.return_value._advance_ticks.assert_called_once_with(12)

    def test_missing_fixture_never_falls_back_to_manual_components(self):
        with TemporaryDirectory(prefix="id52-test-") as tmp:
            build = Path(tmp)
            manual = build / "127"
            manual.mkdir()
            (manual / "component1.bin").write_bytes(b"manual")
            args = build_parser().parse_args(["find-ref"])
            with patch("tools.analysis.probe_hw.FIXTURES", build / "tests/fixtures"):
                with self.assertRaises(FileNotFoundError) as error:
                    probe_rom(args)
                self.assertEqual(Path(error.exception.filename), build / "tests/fixtures/127/component1.bin")

    def test_fixture_default_and_runtime_dispatch(self):
        parser = build_parser()
        legacy = parser.parse_args(["trace-io"])
        self.assertEqual(Path(legacy.eeprom).parent, FIXTURES)
        runtime = parser.parse_args(["trace-io", "--runtime-dir", "build/probes/127/radio"])
        with patch("tools.analysis.probe_hw.create_session") as legacy_create, \
             patch("tools.analysis.probe_hw.create_runtime_session") as runtime_create:
            session_for_args(legacy)
            legacy_create.assert_called_once_with("127", str(DEFAULT_EEPROM), 6500, diagnostics=False)
            session_for_args(runtime, diagnostics=True)
            runtime_create.assert_called_once_with(Path("build/probes/127/radio"), 6500, diagnostics=True)
