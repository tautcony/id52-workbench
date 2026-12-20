"""Cached firmware loaders and booted EmuSession snapshots for fast E2E tests.

Instead of repeating 6500-7000 tick cold boots (~100M CPU steps each) in every
end-to-end test, each distinct firmware configuration is booted once per test
process, snapshotted in memory, and restored per test in ~15 ms with full state
isolation.
"""

from __future__ import annotations

import atexit
import functools
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from emu.runtime.session import EmuSession
from emu.utils.icf import parse_icf
from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[2]
FIXED_BOOT_TIME = datetime(2025, 9, 9, 12)
ID50_UTC_EPOCH = datetime(2026, 12, 18, 3, 34, 50, tzinfo=timezone.utc)
ID50_RTC_START = datetime(2026, 12, 18, 12, 34, 50)
_ID50_TMP_ROOT: Path | None = None


@functools.cache
def load_firmware_components(
    version: str | int,
    rom_name: str = "component1.bin",
    ext_name: str = "component4.bin",
    dsp_name: str = "component3.bin",
) -> tuple[bytes, bytes, bytes | None] | None:
    """Read and cache (rom, ext_flash, dsp_rom) for a fixture version."""
    base = FIXTURES / str(version)
    rom_path = base / rom_name
    ext_path = base / ext_name
    if not (rom_path.is_file() and ext_path.is_file()):
        return None
    dsp_path = base / dsp_name
    dsp = dsp_path.read_bytes() if dsp_path.is_file() else None
    return rom_path.read_bytes(), ext_path.read_bytes(), dsp


@functools.cache
def load_rom_only(version: str | int, rom_name: str = "component1.bin") -> bytes | None:
    """Read and cache a single component1.bin ROM image."""
    path = FIXTURES / str(version) / rom_name
    return path.read_bytes() if path.is_file() else None


@functools.cache
def load_dsp_only(version: str | int, dsp_name: str = "component3.bin") -> bytes | None:
    """Read and cache a single component3.bin DSP image."""
    path = FIXTURES / str(version) / dsp_name
    return path.read_bytes() if path.is_file() else None


@functools.cache
def load_zh_patched_ext() -> bytes | None:
    """Read and cache zh/component4.patched.bin."""
    path = FIXTURES / "zh" / "component4.patched.bin"
    return path.read_bytes() if path.is_file() else None


@functools.cache
def load_icf_eeprom(name: str = "52_JPN_250909.icf") -> bytes | None:
    """Parse and cache an ICF EEPROM image from FIXTURES."""
    path = FIXTURES / name
    if not path.is_file():
        return None
    return parse_icf(path.read_text(encoding="ascii"))


@functools.lru_cache(maxsize=1)
def id50_runtime_dir() -> Path | None:
    """Unpack 50J105.dat once into a process-lifetime temp directory."""
    global _ID50_TMP_ROOT
    source = ROOT / "50J105.dat"
    if not source.is_file():
        return None
    from tools._id52.runtime import create_directory

    tmp = Path(tempfile.mkdtemp(prefix="id52-test-id50-"))
    _ID50_TMP_ROOT = tmp
    atexit.register(shutil.rmtree, tmp, True)
    out = tmp / "radio"
    create_directory(source, out)
    return out


@functools.lru_cache(maxsize=4)
def id52_127_icf_snapshot(ticks: int = 6500) -> bytes | None:
    """Boot ID-52 1.27 with 52_JPN_250909.icf once and return snapshot bytes."""
    comps = load_firmware_components(127)
    eeprom = load_icf_eeprom("52_JPN_250909.icf")
    if comps is None or eeprom is None or comps[2] is None:
        return None
    rom, ext, dsp = comps
    session = EmuSession(rom, ext, dsp_rom=dsp, eeprom=eeprom)
    session._advance_ticks(ticks)
    return session.save_snapshot()


def restore_id52_127_icf(ticks: int = 6500, *, diagnostics: bool = False) -> EmuSession | None:
    """Create a fresh isolated ID-52 1.27 + ICF session from the cached booted snapshot."""
    comps = load_firmware_components(127)
    eeprom = load_icf_eeprom("52_JPN_250909.icf")
    snap = id52_127_icf_snapshot(ticks)
    if comps is None or eeprom is None or snap is None:
        return None
    rom, ext, dsp = comps
    return EmuSession(rom, ext, dsp_rom=dsp, eeprom=eeprom, diagnostics=diagnostics, snapshot=snap)


@functools.lru_cache(maxsize=4)
def id52_127_standby_snapshot(ticks: int = 7000) -> bytes | None:
    """Boot ID-52 1.27 with blank EEPROM and fixed clock once and return snapshot bytes."""
    comps = load_firmware_components(127)
    if comps is None or comps[2] is None:
        return None
    rom, ext, dsp = comps
    with patch("emu.runtime.machine.datetime") as clock:
        clock.now.return_value = FIXED_BOOT_TIME
        session = EmuSession(rom, ext, dsp_rom=dsp)
    session._advance_ticks(ticks)
    return session.save_snapshot()


def restore_id52_127_standby(ticks: int = 7000, *, diagnostics: bool = False) -> EmuSession | None:
    """Create a fresh isolated ID-52 1.27 standby session from the cached booted snapshot."""
    comps = load_firmware_components(127)
    snap = id52_127_standby_snapshot(ticks)
    if comps is None or snap is None:
        return None
    rom, ext, dsp = comps
    return EmuSession(rom, ext, dsp_rom=dsp, diagnostics=diagnostics, snapshot=snap)


@functools.lru_cache(maxsize=4)
def id50_j105_snapshot(ticks: int = 6500) -> bytes | None:
    """Boot ID-50 50J105 once with deterministic UTC/RTC and return snapshot bytes."""
    root = id50_runtime_dir()
    if root is None:
        return None
    from tools.analysis.probe_hw import create_runtime_session

    session = create_runtime_session(root, 0)
    session.utc_epoch = ID50_UTC_EPOCH
    session.rtc.start = ID50_RTC_START
    session._advance_ticks(ticks)
    return session.save_snapshot()


def restore_id50_j105(ticks: int = 6500, *, diagnostics: bool = False) -> EmuSession | None:
    """Create a fresh isolated ID-50 50J105 session from the cached booted snapshot."""
    root = id50_runtime_dir()
    snap = id50_j105_snapshot(ticks)
    if root is None or snap is None:
        return None
    from emu.runtime.images import open_directory

    device = open_directory(root, read_only=True)
    model = getattr(device, "model", "ID-50")
    return EmuSession(
        b"",
        b"",
        eeprom=device.eeprom,
        sd_image=device.sd_image,
        mounts=device.mounts,
        diagnostics=diagnostics,
        model=model,
        snapshot=snap,
    )


@functools.lru_cache(maxsize=1)
def id52_122_subcpu_handshake_snapshot() -> bytes | None:
    """Boot ID-52 1.22 until entry into the 3-wire Sub-CPU handshake at 0xFFE96DFF."""
    comps = load_firmware_components(122)
    if comps is None:
        return None
    rom, ext, _ = comps
    session = EmuSession(rom, ext)
    assert session.subcpu is not None
    session.subcpu.connected = False
    session.cpu.breakpoints.add(0xFFE96DFF)
    for _ in range(50):
        session._run_steps(100_000)
        if session.cpu.pc == 0xFFE96DFF:
            break
    session.cpu.breakpoints.discard(0xFFE96DFF)
    if session.cpu.pc != 0xFFE96DFF:
        return None
    return session.save_snapshot()


def restore_id52_122_subcpu_handshake() -> EmuSession | None:
    """Restore ID-52 1.22 poised at the entry of 0xFFE96DFF with subcpu disconnected."""
    comps = load_firmware_components(122)
    snap = id52_122_subcpu_handshake_snapshot()
    if comps is None or snap is None:
        return None
    rom, ext, _ = comps
    session = EmuSession(rom, ext, snapshot=snap)
    assert session.subcpu is not None
    session.subcpu.connected = False
    return session
