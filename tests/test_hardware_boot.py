"""Exercise the original firmware through the hardware-mode session."""

import ast
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from emu.runtime.session import EmuSession, FB_STRIDE, MAX_TICK_BATCH


ROOT = Path(__file__).resolve().parents[1]
BOOT_SAMPLE_TICKS = (6900, 7000)
STANDBY_REGION = (37, 215, 201, 252)
# RGB565 of the lower band's 440.000 MHz readout with 52_eeprom.bin.
STANDBY_SHA256_BY_VERSION = {
    122: "e4978b985b3f5f7be2bb2123e539c81437d0fa9d9c7e2ada26a54a7c1da2c2e5",
    123: "e4978b985b3f5f7be2bb2123e539c81437d0fa9d9c7e2ada26a54a7c1da2c2e5",
    125: "e4978b985b3f5f7be2bb2123e539c81437d0fa9d9c7e2ada26a54a7c1da2c2e5",
    126: "e4978b985b3f5f7be2bb2123e539c81437d0fa9d9c7e2ada26a54a7c1da2c2e5",
    127: "e4978b985b3f5f7be2bb2123e539c81437d0fa9d9c7e2ada26a54a7c1da2c2e5",
    "zh": "e4978b985b3f5f7be2bb2123e539c81437d0fa9d9c7e2ada26a54a7c1da2c2e5",
}
# Exclude the status bar, including the RTC clock.
SCREEN_BODY = (0, 24, 320, 280)
SWRR = 0x000800C2


def _region(frame, bounds):
    left, top, right, bottom = bounds
    return b"".join(
        frame[y * FB_STRIDE + left * 2 : y * FB_STRIDE + right * 2]
        for y in range(top, bottom)
    )


def _probe_version(spec):
    try:
        return _run_version_probe(spec)
    except AssertionError as exc:
        return ("fail", str(exc))


def _run_version_probe(spec):
    version, rom_name, ext_name = spec
    components = [
        ROOT / "build" / str(version) / rom_name,
        ROOT / "build" / str(version) / "component3.bin",
        ROOT / "build" / str(version) / ext_name,
    ]
    eeprom = ROOT / "52_eeprom.bin"
    missing = [str(p.relative_to(ROOT)) for p in [*components, eeprom] if not p.is_file()]
    if missing:
        return ("skip", f"Missing images: {', '.join(missing)}")

    expected_digest = STANDBY_SHA256_BY_VERSION[version]
    rom, dsp, flash = (path.read_bytes() for path in components)
    with patch("emu.runtime.session.datetime") as clock:
        clock.now.return_value = datetime(2025, 9, 9, 12)
        session = EmuSession(rom, flash, dsp_rom=dsp, eeprom=eeprom.read_bytes(), legacy_hle=False, diagnostics=True)

    def tick(count):
        for start in range(0, count, MAX_TICK_BATCH):
            session.handle_action({"type": "tick", "count": min(MAX_TICK_BATCH, count - start)})
        if session.status.startswith("trap") or session.status == "breakpoint":
            raise AssertionError(
                f"tick={session.ticks} steps={session.cpu.steps} "
                f"pc=0x{session.cpu.pc:08X} status={session.status}"
            )

    def standby_digest():
        return sha256(_region(session.frame_raw(), STANDBY_REGION)).hexdigest()

    for target in BOOT_SAMPLE_TICKS:
        tick(target - session.ticks)
        if not session.lcd.display_on:
            raise AssertionError(f"LCD off at version={version} tick={session.ticks}")
        actual = standby_digest()
        if actual != expected_digest:
            raise AssertionError(f"version={version} tick={session.ticks}: {actual} != {expected_digest}")

    context = (
        f"version={version} tick={session.ticks} steps={session.cpu.steps} "
        f"pc=0x{session.cpu.pc:08X} standby_sha256={standby_digest()} "
        f"rom_sha256={sha256(rom).hexdigest()}"
    )
    session.take_audio()
    session.handle_action({"type": "key_hold", "key": "QUICK"})
    tick(1200)
    session.handle_action({"type": "key_release"})
    tick(300)
    pcm = session.take_audio()

    session.handle_action({"type": "key", "key": "MENU", "ticks": 120})
    tick(800)
    session.handle_action({"type": "key", "key": "V_MHZ", "ticks": 120})
    tick(800)
    if standby_digest() != expected_digest:
        raise AssertionError(f"Standby mismatch after MENU/V_MHZ: {context}")

    inputs = [
        {"type": "encoder", "encoder": "DIAL", "delta": 2},
        {"type": "encoder", "encoder": "VOL", "delta": 1},
        *(
            {"type": "key", "key": key, "ticks": 120}
            for key in ("MENU", "DOWN", "UP", "ENT", "V_MHZ")
        ),
    ]
    for action in inputs:
        before = _region(session.frame_raw(), SCREEN_BODY)
        session.handle_action(action)
        tick(400)
        if _region(session.frame_raw(), SCREEN_BODY) == before:
            raise AssertionError(f"Screen body unchanged for {action} at tick {session.ticks} ({context})")
        if action.get("encoder") == "VOL":
            tick(1300)

    diagnostics = session.device_diagnostics()
    if diagnostics["mode"] != "hardware":
        raise AssertionError(f"Expected hardware mode: {diagnostics['mode']}")
    if diagnostics["firmware_warning"] is not None:
        raise AssertionError(f"Unexpected firmware_warning: {diagnostics['firmware_warning']}")
    if session.hooks._hooks != {}:
        raise AssertionError(f"Unexpected hooks: {session.hooks._hooks}")
    swrr = session.mem.mmio_stats.get(SWRR)
    if (swrr.writes if swrr else 0) != 0 or session.system.software_resets != 0:
        raise AssertionError(f"Unexpected software reset: {context}")
    unimpl_polls = [
        warning for warning in diagnostics["poll_warnings"]
        if warning["address"] in diagnostics["unimplemented_mmio"]
    ]
    if unimpl_polls:
        raise AssertionError(f"Unimplemented MMIO polls: {unimpl_polls} ({context})")
    if len(pcm) % 4 != 0 or not any(pcm):
        raise AssertionError(f"No non-silent stereo PCM in {len(pcm) // 4} samples. {context}")
    return ("ok", context)


_VERSION_SPECS = [
    (122, "component1.bin", "component4.bin"),
    (123, "component1.bin", "component4.bin"),
    (125, "component1.bin", "component4.bin"),
    (126, "component1.bin", "component4.bin"),
    (127, "component1.bin", "component4.bin"),
    ("zh", "component1.patched.bin", "component4.patched.bin"),
]


class HardwareBootTests(unittest.TestCase):
    _results: dict = {}

    @classmethod
    def setUpClass(cls) -> None:
        workers = min(len(_VERSION_SPECS), os.cpu_count() or 1)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            cls._results = {
                spec[0]: result
                for spec, result in zip(_VERSION_SPECS, pool.map(_probe_version, _VERSION_SPECS))
            }

    def _check_version(self, version, rom_name="component1.bin", ext_name="component4.bin"):
        status, detail = self._results[version]
        if status == "skip":
            self.skipTest(detail)
        self.assertEqual(status, "ok", detail)

    def test_version_122(self):
        self._check_version(122)

    def test_version_123(self):
        self._check_version(123)

    def test_version_125(self):
        self._check_version(125)

    def test_version_126(self):
        self._check_version(126)

    def test_version_127(self):
        self._check_version(127)

    def test_version_zh(self):
        self._check_version("zh", rom_name="component1.patched.bin", ext_name="component4.patched.bin")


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


if __name__ == "__main__":
    unittest.main()
