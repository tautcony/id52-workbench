"""Multi-version firmware hardware boot and Sub-CPU handshake end-to-end tests."""

from __future__ import annotations

import unittest
from hashlib import sha256
from unittest.mock import patch

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from emu.hardware.onchip.gpio import PORT6, PORTG
from emu.runtime.session import FB_STRIDE, MAX_TICK_BATCH, EmuSession
from tests.support.firmware_cache import (
    FIXED_BOOT_TIME,
    load_firmware_components,
    restore_id52_122_subcpu_handshake,
)

BOOT_SAMPLE_TICKS = (6900, 7000)
STANDBY_REGION = (37, 215, 201, 252)
# RGB565 of the lower band's 440.000 MHz readout after factory initialization of blank EEPROM.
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


def _region(frame: bytes, bounds: tuple[int, int, int, int]) -> bytes:
    left, top, right, bottom = bounds
    return b"".join(
        frame[y * FB_STRIDE + left * 2 : y * FB_STRIDE + right * 2]
        for y in range(top, bottom)
    )


def _run_version_probe(version: int | str, rom_name: str, ext_name: str) -> tuple[str, str]:
    comps = load_firmware_components(version, rom_name=rom_name, ext_name=ext_name)
    if comps is None or comps[2] is None:
        return ("skip", f"Missing images for version={version}")

    expected_digest = STANDBY_SHA256_BY_VERSION[version]
    rom, flash, dsp = comps
    with patch("emu.runtime.machine.datetime") as clock:
        clock.now.return_value = FIXED_BOOT_TIME
        session = EmuSession(rom, flash, dsp_rom=dsp, legacy_hle=False, diagnostics=True)

    def tick(count: int) -> None:
        for start in range(0, count, MAX_TICK_BATCH):
            session.handle_action({"type": "tick", "count": min(MAX_TICK_BATCH, count - start)})
        if session.status.startswith("trap") or session.status == "breakpoint":
            raise AssertionError(
                f"tick={session.ticks} steps={session.cpu.steps} "
                f"pc=0x{session.cpu.pc:08X} status={session.status}"
            )

    def tick_until(max_ticks: int, predicate, step: int = 50) -> bool:
        elapsed = 0
        while elapsed < max_ticks:
            chunk = min(step, max_ticks - elapsed)
            tick(chunk)
            elapsed += chunk
            if predicate():
                return True
        return False

    def standby_digest() -> str:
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

    menu_before = _region(session.frame_raw(), SCREEN_BODY)
    session.handle_action({"type": "key", "key": "MENU", "ticks": 120})
    tick_until(800, lambda: _region(session.frame_raw(), SCREEN_BODY) != menu_before, step=100)
    session.handle_action({"type": "key", "key": "V_MHZ", "ticks": 120})
    if not tick_until(800, lambda: standby_digest() == expected_digest, step=100):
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
        if not tick_until(400, lambda b=before: _region(session.frame_raw(), SCREEN_BODY) != b, step=50):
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


class HardwareBootTests(unittest.TestCase):
    """Per-version full hardware boot & interactive UI verification (runs on demand)."""

    def _check_version(
        self,
        version: int | str,
        rom_name: str = "component1.bin",
        ext_name: str = "component4.bin",
    ) -> None:
        status, detail = _run_version_probe(version, rom_name, ext_name)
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


class SubCpuHandshakeFixture:
    """Test-only fixture for the 3-wire Sub-CPU handshake on PORT6/PORTG."""

    def __init__(self, session: EmuSession, *, ack_on_req: bool) -> None:
        self.session = session
        self.ack_on_req = ack_on_req
        self.req_edges: list[tuple[int, int, int]] = []
        self.clk_edges: list[tuple[int, int, int]] = []
        self.data_edges: list[tuple[int, int, int]] = []

        session.gpio.watch_pin(PORT6, 7, self._on_req)
        session.gpio.watch_pin(PORT6, 4, self._on_clk)
        session.gpio.watch_pin(PORT6, 6, self._on_data)

    def _on_req(self, _port: int, _pin: int, old: int, new: int) -> None:
        self.req_edges.append((self.session.cpu.steps, old, new))
        if self.ack_on_req:
            if old == 1 and new == 0:
                self.session.gpio.set_external_input(PORTG, 1, 0)
            elif old == 0 and new == 1:
                self.session.gpio.set_external_input(PORTG, 1, 1)

    def _on_clk(self, _port: int, _pin: int, old: int, new: int) -> None:
        self.clk_edges.append((self.session.cpu.steps, old, new))

    def _on_data(self, _port: int, _pin: int, old: int, new: int) -> None:
        self.data_edges.append((self.session.cpu.steps, old, new))


class SubCpuHandshakeExitTests(unittest.TestCase):
    """Verify 3-wire Sub-CPU handshake timeout and bit-bang TX from shared pre-handshake snapshot."""

    def _run_until_handshake_returns(
        self,
        *,
        ack_on_req: bool,
        max_chunks: int = 20,
    ) -> tuple[EmuSession, SubCpuHandshakeFixture, dict[str, int]]:
        session = restore_id52_122_subcpu_handshake()
        if session is None:
            self.skipTest("build/tests/fixtures/122/component1.bin not available")
        fixture = SubCpuHandshakeFixture(session, ack_on_req=ack_on_req)
        ret_addr = session.mem.read_u32(session.cpu.r[0])
        result: dict[str, int] = {"entered_steps": session.cpu.steps}

        def _on_return(c2: RxCpu, _m2: MemoryBus) -> bool:
            result["returned_steps"] = c2.steps
            result["r1"] = c2.r[1]
            result["ir138"] = session.icu.ir[138]
            result["req_pin"] = session.gpio.read_pin(PORT6, 7)
            c2.breakpoints.add(ret_addr)
            return False

        session.hooks.register(ret_addr, _on_return)
        for _ in range(max_chunks):
            session._run_steps(100_000)
            if "returned_steps" in result:
                break
        return session, fixture, result

    def test_a_no_ack_timeout(self) -> None:
        _session, _fixture, result = self._run_until_handshake_returns(ack_on_req=False)
        self.assertIn("returned_steps", result, "0xFFE96DFF did not return within budget")
        self.assertEqual(result["ir138"], 1, "TPU2 timeout should latch ICU.IR[138]")
        self.assertEqual(result["r1"], 1, "0xFFE96DFF should return timeout status R1=1")
        self.assertEqual(result["req_pin"], 1, "REQ (PORT6.bit7) should be deasserted high")

    def test_b_timely_ack_enters_bitbang_tx(self) -> None:
        _session, fixture, result = self._run_until_handshake_returns(ack_on_req=True)
        self.assertIn("returned_steps", result, "0xFFE96DFF did not return within budget")
        self.assertEqual(result["ir138"], 0, "Timely ACK must leave no residual TPU2 timeout")
        self.assertGreater(len(fixture.clk_edges), 0, "Expected PORT6.bit4 CLK toggles")
        self.assertGreater(len(fixture.data_edges), 0, "Expected PORT6.bit6 DATA toggles")


class MultiVersionHardwareBootTests(unittest.TestCase):
    def test_cold_boot_passes_oscovfsr_all_available_versions(self) -> None:
        tested = 0
        for ver in (122, 123, 125, 126, 127):
            comps = load_firmware_components(ver)
            if comps is None:
                continue
            rom, ext, _ = comps
            with self.subTest(version=ver):
                session = EmuSession(rom, ext, legacy_hle=False)
                self.assertNotIn(0x0008003C, session.mem.unimplemented_mmio)
                self.assertNotIn(0x0008C050, session.mem.unimplemented_mmio)
                self.assertGreater(session.cpu.steps, 0)
            tested += 1
        if tested == 0:
            self.skipTest("No firmware build images available under build/tests/fixtures/")


if __name__ == "__main__":
    unittest.main()
