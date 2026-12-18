import json
import tempfile
import unittest
from pathlib import Path

from emu.core.storage import PARTS
from emu.runtime import monitor
from emu.runtime.images import open_directory
from emu.runtime.models import ID50_MODEL, ID52_MODEL, BoardModel, resolve_model
from emu.runtime.session import EmuSession
from emu.utils.icf import EEPROM_SIZE


class ModelAbstractionTests(unittest.TestCase):
    def test_resolve_model(self):
        self.assertIs(resolve_model(), ID52_MODEL)
        self.assertIs(resolve_model("id52"), ID52_MODEL)
        self.assertIs(resolve_model("id50"), ID50_MODEL)
        self.assertIs(resolve_model("ID-50"), ID50_MODEL)
        custom = BoardModel(
            name="CUSTOM",
            components=("rx-code",),
            component_sizes={"rx-code": 0x200000},
            required_images=("rx-code", "rx-data", "spi"),
            has_subcpu=False,
            has_parallel_nor=False,
            has_gps=False,
        )
        self.assertIs(resolve_model(custom), custom)
        with self.assertRaises(ValueError):
            resolve_model("ID-99")

    def test_session_without_optional_board_devices(self):
        rom = bytearray(b"\xff" * 0x200000)
        # Put a simple BRA.S $ (0x2E 0x00) at 0xFFE00000 and point reset vector there.
        rom[0:4] = b"\x00\x00\x00\x2e"[::-1]
        # In MDE=0 word-swapped layout, 0x2E 0x00 at offset 0 is stored at bytes [3, 2].
        rom[0:4] = bytes((0x00, 0x00, 0x00, 0x2E))
        rom[-4:] = (0xFFE00000).to_bytes(4, "big")

        minimal = BoardModel(
            name="MINIMAL",
            components=("rx-code", "spi"),
            component_sizes={"rx-code": 0x200000, "spi": 0x40000},
            required_images=("rx-code", "rx-data", "spi"),
            has_subcpu=False,
            has_parallel_nor=False,
            has_gps=False,
            gpio_pulls=(),
            lcd_kind="st7796s",
            dsp_kind="id52-sci1",
        )
        session = EmuSession(bytes(rom), b"", model=minimal)
        self.assertIsNone(session.subcpu)
        self.assertIsNone(session.keypad)
        self.assertIsNone(session.gps)
        self.assertIsNone(session.mem.nor)
        self.assertEqual(session.model.name, "MINIMAL")

        diag = session.device_diagnostics()
        self.assertIsNone(diag["subcpu"])
        self.assertIsNone(diag["gps"])
        state = session.state_dict()
        self.assertIsNone(state["power_source"])
        telem = monitor.telemetry(session)
        self.assertFalse(telem["subcpu"]["connected"])
        self.assertEqual(telem["subcpu"]["keys"], [])
        self.assertIsNone(telem["gps"])
        self.assertIsNone(telem["nor"])

        with self.assertRaises(ValueError):
            monitor.configure(session, {"type": "power", "source": "external"})
        with self.assertRaises(ValueError):
            monitor.configure(session, {"type": "gps", "enabled": True})

        snap = session.save_snapshot()
        restored = EmuSession(bytes(rom), b"", snapshot=snap, model=minimal)
        self.assertEqual(restored.model.name, "MINIMAL")
        self.assertIsNone(restored.subcpu)

    def test_open_directory_uses_manifest_model(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp)
            for key in ID50_MODEL.required_images:
                (root / f"{key}.bin").write_bytes(b"\xff" * PARTS[key].size)
            (root / "eeprom.bin").write_bytes(b"\xff" * EEPROM_SIZE)
            (root / "runtime.json").write_text(json.dumps({"model": "ID-50"}), encoding="utf-8")

            device = open_directory(root, read_only=True)
            self.assertEqual(device.model, "ID-50")
            self.assertNotIn("parallel", device.mounts.inputs)
            self.assertNotIn("sub-code", device.mounts.inputs)
