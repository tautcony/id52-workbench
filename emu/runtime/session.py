"""Public emulator session with snapshot persistence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from emu.core.storage import Mounts
from emu.runtime.machine import (
    BOOT_STEPS,
    EmuMachine,
)
from emu.runtime.machine import FB_STRIDE as FB_STRIDE
from emu.runtime.machine import KEY_PRESS_TICKS as KEY_PRESS_TICKS
from emu.runtime.machine import KEY_RELEASE_TICKS as KEY_RELEASE_TICKS
from emu.runtime.machine import MAX_TICK_BATCH as MAX_TICK_BATCH
from emu.runtime.machine import STALL_TICKS as STALL_TICKS
from emu.runtime.models import BoardModel
from emu.runtime.snapshot import (
    load_snapshot_bytes,
    load_snapshot_file,
    save_snapshot_bytes,
    write_snapshot_file,
)


class EmuSession(EmuMachine):
    """Thread-safe emulator session with cold boot or snapshot restore."""

    def __init__(
        self,
        rom: bytes,
        ext_flash: bytes,
        *,
        eeprom: bytes = b"",
        dsp_rom: bytes | None = None,
        legacy_hle: bool = False,
        diagnostics: bool = False,
        snapshot: bytes | Path | str | None = None,
        verify_rom: bool = True,
        sd_image: bytearray | None = None,
        nor_path: Path | None = None,
        mounts: Mounts | None = None,
        model: str | BoardModel = "ID-52",
    ) -> None:
        self.legacy_hle = False
        self.snapshot_epoch = 0
        super().__init__(
            rom,
            ext_flash,
            eeprom=eeprom,
            dsp_rom=dsp_rom,
            diagnostics=diagnostics,
            sd_image=sd_image,
            nor_path=nor_path,
            mounts=mounts,
            model=model,
            boot_steps=BOOT_STEPS if snapshot is None else 0,
        )
        if snapshot is not None:
            self.load_snapshot(snapshot, verify_rom=verify_rom)

    def save_snapshot(self, path: Path | str | None = None) -> bytes:
        """Capture the full emulator runtime state as a compressed snapshot archive."""
        data = save_snapshot_bytes(self)
        if path is not None:
            write_snapshot_file(path, data)
        return data

    def load_snapshot(
        self,
        source: bytes | bytearray | Path | str,
        *,
        verify_rom: bool = True,
    ) -> dict[str, Any]:
        """Restore emulator runtime state from a snapshot archive."""
        with self.lock:
            if isinstance(source, (bytes, bytearray)):
                manifest = load_snapshot_bytes(self, bytes(source), verify_rom=verify_rom)
            else:
                manifest = load_snapshot_file(self, source, verify_rom=verify_rom)
            self.snapshot_epoch += 1
            return manifest
