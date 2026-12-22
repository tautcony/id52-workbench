"""Static source audits, peripheral MMIO auditing, and ROM interrupt vector checks."""

from __future__ import annotations

import ast
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from emu.core.memory import MemoryBus
from tests.support.firmware_cache import load_rom_only
from tools.analysis.peripheral_audit import report, start_window
from tools.analysis.probe_hw import main

ROOT = Path(__file__).resolve().parents[3]


class HardwareSourceTests(unittest.TestCase):
    def test_production_sources_do_not_reference_firmware_hooks_or_addresses(self):
        retired_ram = {
            0xB8D8, 0xB8DC, 0x3F4BC, 0x442F6, 0x44E82, 0x44E83, 0x44E84,
            0x44E85, 0x44FB8, 0x44FD8, 0x45B1C, 0x4B21A, 0x4B24A, 0x4BA68,
            0x4BE0C, 0x4BE1E, 0x4D8E8, 0x4F13C, 0x4F1DA, 0x7D348,
        }
        hardware_flash_addresses = {0xFFC00000, 0xFFE00000, 0xFFFFFFFC}
        bus_accesses = {
            "read_u8", "read_u16", "read_u32", "read_bytes", "fetch_u8",
            "write_u8", "write_u16", "write_u32", "write_bytes",
        }
        violations = []
        for path in sorted((ROOT / "emu").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            masks = {
                term
                for operation in ast.walk(tree)
                if isinstance(operation, ast.BinOp) and isinstance(operation.op, ast.BitAnd)
                for term in (operation.left, operation.right)
            }
            for node in ast.walk(tree):
                location = f"{path.relative_to(ROOT)}:{getattr(node, 'lineno', 0)}"
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr == "register":
                        violations.append(f"{location} register() call")
                    if node.func.attr in bus_accesses and node.args:
                        address = node.args[0]
                        if isinstance(address, ast.Constant) and type(address.value) is int:
                            addr = address.value
                            if 0 <= addr < 0x80000 or 0xFF0000 <= addr < 0x1000000:
                                violations.append(f"{location} direct RAM access at 0x{addr:08X}")
                if not isinstance(node, ast.Constant) or type(node.value) is not int:
                    continue
                addr = node.value
                if addr in retired_ram or (
                    0xFFC00000 <= addr <= 0xFFFFFFFF
                    and addr not in hardware_flash_addresses
                    and node not in masks
                    and addr != 0xFFFFFFFF
                ):
                    violations.append(f"{location} 0x{addr:08X}")
        self.assertEqual(violations, [])


class PeripheralAuditTests(unittest.TestCase):
    def test_reporting_does_not_read_devices(self):
        mem = MemoryBus(b"")
        read = Mock(return_value=42)
        mem.bind_register(0x80000, 1, read, name="test")
        start_window(mem)
        mem.current_pc = 0xFFE00000
        mem.read_u8(0x80000)
        mem.write_u8(0x80001, 7)
        result = report(mem, "idle")
        self.assertEqual(result["unhandled_addresses"], 1)
        unknown, known = result["rows"]
        self.assertFalse(unknown["bound"])
        self.assertEqual(known["peripheral"], "test")
        self.assertEqual(known["first_pc"], "0xFFE00000")
        self.assertEqual(known["last_value"], 42)
        read.assert_called_once_with()

    def test_one_way_callback_can_still_have_unhandled_writes(self):
        mem = MemoryBus(b"")
        mem.mmio_reads[0x80000] = lambda addr, size: 1
        start_window(mem)
        mem.read_u8(0x80000)
        mem.write_u8(0x80000, 2)
        row, = report(mem, "idle")["rows"]
        self.assertTrue(row["bound"])
        self.assertTrue(row["unhandled"])
        start_window(mem)
        mem.read_u8(0x80000)
        self.assertFalse(report(mem, "idle")["rows"][0]["unhandled"])

    @patch("tools.analysis.probe_hw.create_session")
    def test_snapshot_windows(self, create):
        session = create.return_value
        mem = session.mem = MemoryBus(b"", diagnostics=True)
        mem.read_u8(0x80003)
        session.save_snapshot.return_value = b"snapshot"
        addresses = iter([0x80001, 0x80002, 0x80002])

        def advance(ticks):
            self.assertEqual(ticks, 10)
            mem.read_u8(next(addresses))
            mem.write_u8(0x80000, session.load_snapshot.call_count)

        session._advance_ticks.side_effect = advance
        output = io.StringIO()
        with redirect_stdout(output):
            main(["peripheral-audit", "--include-boot", "--ticks", "10",
                  "--key", "PTT", "--key", "SQL", "--json"])
        boot, idle, ptt, sql = json.loads(output.getvalue())["windows"]
        self.assertEqual(boot["addresses"], 1)
        self.assertEqual(idle["addresses"], 2)
        self.assertEqual(session.load_snapshot.call_count, 3)
        for window in (ptt, sql):
            self.assertEqual(window["idle_only"], ["0x00080001"])
            common, new = window["rows"]
            self.assertEqual(common["delta_writes"], 0)
            self.assertTrue(common["last_value_changed"])
            self.assertTrue(new["new"])
            self.assertEqual(new["delta_reads"], 1)


class InterruptVectorTests(unittest.TestCase):
    EXPECTED = {
        122: (0xFFECA49D, 0xFFE9EE4F, 0xFFE9EE4F, 0xFFEA49E3, 0xFFE01C14),
        123: (0xFFECA606, 0xFFE9EFAA, 0xFFE9EFAA, 0xFFEA4B3E, 0xFFE01C14),
        125: (0xFFECAB73, 0xFFE9F370, 0xFFE9F370, 0xFFEA4F35, 0xFFE01C14),
        126: (0xFFECABDB, 0xFFE9F3A3, 0xFFE9F3A3, 0xFFEA4F70, 0xFFE01C14),
        127: (0xFFECABDB, 0xFFE9F3A3, 0xFFE9F3A3, 0xFFEA4F70, 0xFFE01C14),
    }

    def test_vector_entries_for_available_builds(self):
        checked = 0
        for version, expected in self.EXPECTED.items():
            rom = load_rom_only(version)
            if rom is None:
                continue
            vectors = tuple(
                int.from_bytes(rom[0x30 + 4 * n : 0x34 + 4 * n], "big")
                for n in (64, 138, 139, 144, 164)
            )
            self.assertEqual(vectors, expected, f"build/tests/fixtures/{version}")
            checked += 1
        if not checked:
            self.skipTest("Firmware build artifacts not present")


class ArtifactIsolationTests(unittest.TestCase):
    """Guardrail ensuring automated tests never overlap with manual/agent build artifacts."""

    # Mutable manual-testing or agent scratch paths that tests must never read or write.
    _FORBIDDEN_SUBSTRINGS = (
        "52_eeprom.bin",
        "50_eeprom.bin",
        "build/radio",
        "build/122",
        "build/123",
        "build/125",
        "build/126",
        "build/127",
        "build/zh",
        "build/scratch",
        "build/assets",
        "build/bundles",
        "build/catalog",
        "build/fonts",
        "build/preview",
        "build/pseudoc",
        "build/sd_apps",
        "build/translations",
        "build/probes",
        "build/storage",
        "build/inventory",
    )
    # Mocked CLI parser tests that never touch the filesystem.
    _ALLOWLIST = {
        ("tests/tools/analysis/test_probe_runtime.py", "build/probes/127/radio"),
    }

    def test_fixture_paths_live_exclusively_under_build_tests_fixtures(self):
        from tools.analysis.paths import DEFAULT_EEPROM, FIXTURES

        expected_root = (ROOT / "build" / "tests" / "fixtures").resolve()
        self.assertEqual(FIXTURES.resolve(), expected_root)
        self.assertEqual(DEFAULT_EEPROM.resolve().parent, expected_root)

    def test_tests_do_not_reference_manual_or_agent_artifacts(self):
        self_rel = Path(__file__).resolve().relative_to(ROOT).as_posix()
        violations: list[str] = []
        for path in sorted((ROOT / "tests").rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel == self_rel:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                    continue
                text = node.value
                if "build/tests/fixtures" in text:
                    continue
                if (rel, text) in self._ALLOWLIST:
                    continue
                for forbidden in self._FORBIDDEN_SUBSTRINGS:
                    if forbidden in text:
                        violations.append(
                            f"{rel}:{getattr(node, 'lineno', 0)} references {forbidden!r} in {text!r}"
                        )
        self.assertEqual(violations, [])

    def test_open_directory_read_only_detaches_disk_writeback(self):
        import tempfile

        from emu.runtime.images import open_directory
        from tools._id52.runtime import create_directory

        src = ROOT / "52E127.dat"
        if not src.is_file():
            self.skipTest("52E127.dat not present")
        with tempfile.TemporaryDirectory(prefix="id52-test-") as td:
            root = Path(td) / "radio"
            create_directory(src, root)
            device = open_directory(root, read_only=True)
            self.assertEqual(device.mounts.outputs, {})
            self.assertIsNone(device.eeprom_path)
            self.assertIsNone(device.sd_path)


if __name__ == "__main__":
    unittest.main()
