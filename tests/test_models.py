import json
import tempfile
import unittest
from pathlib import Path

from emu.core.storage import PARTS
from emu.runtime import monitor
from emu.runtime.images import open_directory
from emu.runtime.models import ID50_MODEL, ID52_MODEL, ID52_PLUS_MODEL, BoardModel, resolve_model
from emu.runtime.session import EmuSession
from emu.utils.icf import EEPROM_SIZE


class ModelAbstractionTests(unittest.TestCase):
    def test_resolve_model(self):
        self.assertIs(resolve_model(), ID52_MODEL)
        self.assertIs(resolve_model("id52"), ID52_MODEL)
        self.assertIs(resolve_model("id52plus"), ID52_PLUS_MODEL)
        self.assertIs(resolve_model("ID-52 PLUS"), ID52_PLUS_MODEL)
        self.assertIs(resolve_model("id-52+"), ID52_PLUS_MODEL)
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

    def test_adc_units_profile_and_telemetry(self):
        self.assertEqual([u.unit for u in ID52_MODEL.adc_units], [0])
        self.assertEqual([u.unit for u in ID50_MODEL.adc_units], [0, 1])
        rom = bytearray(b"\xff" * 0x200000)
        rom[0:4] = bytes((0x00, 0x00, 0x00, 0x2E))
        rom[-4:] = (0xFFE00000).to_bytes(4, "big")
        for model, expected_units in (("ID-52", [0]), ("ID-50", [0, 1])):
            with self.subTest(model=model):
                s = EmuSession(bytes(rom), b"", model=model)
                s.mem.write_u8(0x00089000, 0x80)  # S12AD0 ADST
                s.mem.write_u8(0x00089100, 0x80)  # S12AD1 ADST
                s.mem.write_u8(0x00089100, 0x80)  # S12AD1 ADST
                s.gpio.pmr[1] = 0x0C
                telem = monitor.telemetry(s)
                self.assertEqual([u["unit"] for u in telem["adc"]["units"]], expected_units)
                self.assertEqual(telem["adc"]["conversions"], 3)
                self.assertEqual(telem["adc"]["unit_conversions"], [1, 2])
                self.assertEqual(telem["gpio"][1]["pmr"], 0x0C)
                monitor.configure(s, {"type": "adc", "unit": 1, "channel": 7, "value": 640})
                self.assertEqual(monitor.telemetry(s)["adc"]["channels"][1][7], 640)
                snap = s.save_snapshot()
                s.adc.reset()
                self.assertEqual(s.adc.unit_conversions, [0, 0])
                s.load_snapshot(snap)
                self.assertEqual(s.adc.unit_conversions, [1, 2])
