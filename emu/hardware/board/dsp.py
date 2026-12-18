"""Common SCI1 DSP device abstraction.

Both radio models attach a TI TMS320C5517 DSP to SCI1 in clock-synchronous
mode with PORT2.5 (CS#, active low) and PORT3.4 (DSP_REQ, active high). This
module owns the shared transport, boot-info frame, SCI1 registers, RDRF/ORER
interrupt handling, and snapshot/restore plumbing. Model-specific protocol and
GPIO behavior lives in ``dsp_id52.py`` and ``dsp_id50.py``.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from emu.core.memory import MemoryBus
from emu.hardware.board.spiflash import SPI_FLASH_SIZE
from emu.hardware.onchip.gpio import PORT2, PORT3, GpioController
from emu.hardware.onchip.icu import Icu

# DSP 固件镜像（存放于 SPI Flash）内的版本字段位置。
DSP_VERSION_OFFSET_PRIMARY = 0x10020
DSP_VERSION_OFFSET_BACKUP = 0x3FFEE
DSP_VERSION_BYTES = 16  # 8 x 16-bit big-endian UTF-16BE / ASCII characters

SCI1_BASE = 0x0008A020
SCI1_RXI = 60
_REQ_PIN = 4
_CS_PIN = 5
_SCR = 2
_TDR = 3
_SSR = 4
_RDR = 5
_RIE = 0x40
_TE_RE = 0x30
_RDRF = 0x40
_ORER = 0x20
_RE = 0x10


def _decode_dsp_version_field(data: bytes | bytearray, offset: int) -> str | None:
    """Decode a 16-byte UTF-16BE / 16-bit BE low-byte ASCII string at *offset*."""
    end = offset + DSP_VERSION_BYTES
    if len(data) < end:
        return None
    chunk = bytes(data[offset:end])
    if all(b == 0xFF for b in chunk) or all(b == 0x00 for b in chunk):
        return None
    chars: list[str] = []
    for i in range(0, DSP_VERSION_BYTES, 2):
        hi = chunk[i]
        lo = chunk[i + 1]
        if hi == 0x00 and 0x20 <= lo <= 0x7E:
            chars.append(chr(lo))
        else:
            return None
    return "".join(chars)


def extract_dsp_version(
    data: bytes | bytearray,
    *,
    expected_size: int = SPI_FLASH_SIZE,
    backup_offset: int = DSP_VERSION_OFFSET_BACKUP,
) -> dict:
    """Extract and validate the DSP firmware version from a SPI flash DSP image."""
    size = len(data)
    warnings: list[str] = []

    if size == 0:
        warnings.append(f"SPI flash image is empty (expected {expected_size} bytes / 0x{expected_size:X})")
    elif size != expected_size:
        warnings.append(
            f"SPI flash image size mismatch: got 0x{size:X} ({size} bytes), "
            f"expected 0x{expected_size:X} ({expected_size} bytes)"
        )

    v1 = _decode_dsp_version_field(data, DSP_VERSION_OFFSET_PRIMARY)
    v2 = _decode_dsp_version_field(data, backup_offset)

    if v1 is None:
        warnings.append(f"Failed to decode DSP version at 0x{DSP_VERSION_OFFSET_PRIMARY:05X}")
    if v2 is None:
        warnings.append(f"Failed to decode DSP version at 0x{backup_offset:05X}")

    consistent = v1 is not None and v1 == v2
    if v1 is not None and v2 is not None and v1 != v2:
        warnings.append(
            f"DSP version mismatch: 0x{DSP_VERSION_OFFSET_PRIMARY:05X}={v1!r} "
            f"!= 0x{backup_offset:05X}={v2!r}"
        )

    valid = size == expected_size and consistent
    return {
        "version": v1 if v1 is not None else v2,
        "at_10020": v1,
        "at_3ffee": v2,
        "consistent": consistent,
        "size": size,
        "valid": valid,
        "warnings": warnings,
    }


class DspDevice:
    """Shared clock-synchronous SCI1 register and boot-frame transport for a DSP."""

    def __init__(
        self,
        rom: bytes = b"",
        *,
        expected_size: int = SPI_FLASH_SIZE,
        backup_offset: int = DSP_VERSION_OFFSET_BACKUP,
    ) -> None:
        self.version_info = extract_dsp_version(
            rom, expected_size=expected_size, backup_offset=backup_offset
        )
        version = self.version_info["version"]
        # The main CPU expects twenty boot-info bytes. Use the flash version
        # and zero-fill the rest of the modeled payload.
        info = (version or "").encode("ascii").ljust(20, b"\0")
        body = b"\x00" + info + b"\xff"
        self._boot_frame = bytes((len(body),)) + body
        self._gpio: GpioController | None = None
        self._icu: Icu | None = None
        self._registers = bytearray(8)
        self._rx_queue: deque[int] = deque()
        self._boot_remaining = 0
        self._ready_announced = False
        self.reset()

    @property
    def _position(self) -> int:
        return len(self._boot_frame) - self._boot_remaining

    @_position.setter
    def _position(self, value: int) -> None:
        pos = max(0, min(int(value), len(self._boot_frame)))
        self._rx_queue = deque(self._boot_frame[pos:])
        self._boot_remaining = len(self._boot_frame) - pos
        self._ready_announced = self._boot_remaining == 0
        if self._gpio is not None:
            self._drive_pins()

    def diagnostics(self) -> dict[str, Any]:
        """DSP 固件镜像的版本与校验结果。"""
        return dict(self.version_info)

    def tick(self, ms: int = 1) -> None:
        """Advance time-driven DSP behavior (no-op by default)."""

    def reset(self) -> None:
        self._registers = bytearray(8)
        self._registers[_TDR] = 0xFF
        self._registers[_SSR] = 0x84
        self._rx_queue = deque(self._boot_frame)
        self._boot_remaining = len(self._boot_frame)
        self._ready_announced = False
        if self._icu is not None:
            self._icu.clear_irq(SCI1_RXI)
        self._on_reset()
        if self._gpio is not None:
            self._drive_pins()

    def install(self, mem: MemoryBus, gpio: GpioController, icu: Icu) -> None:
        self._gpio = gpio
        self._icu = icu
        mem.bind_region(
            SCI1_BASE,
            len(self._registers),
            read=self._read,
            write=self._write,
            name="SCI1",
        )
        self._on_install()

    def _on_reset(self) -> None:
        """Initialize model-specific state after SCI registers and queue reset."""

    def _on_install(self) -> None:
        """Drive model-specific pins after SCI1 has been bound."""
        self._drive_pins()

    def _drive_pins(self) -> None:
        assert self._gpio is not None
        self._gpio.set_external_input(PORT3, _REQ_PIN, int(bool(self._rx_queue)))

    def _enqueue_rx(self, data: bytes) -> None:
        self._rx_queue.extend(data)
        if self._gpio is not None:
            self._drive_pins()

    def _on_cs_byte(self, byte: int) -> None:
        """Handle one MOSI byte clocked while PORT2.5 (CS#) is low."""

    def _on_tdr_write(self, byte: int) -> None:
        """Perform one clock-synchronous SCI1 byte exchange on TDR write."""
        assert self._gpio is not None
        response = 0xFF
        if not self._gpio.read_pin(PORT2, _CS_PIN):
            if self._rx_queue:
                response = self._rx_queue.popleft()
                if self._boot_remaining > 0:
                    self._boot_remaining -= 1
                    if self._boot_remaining == 0 and not self._ready_announced:
                        self._ready_announced = True
            self._on_cs_byte(byte)
            self._drive_pins()
        if self._registers[_SSR] & _RDRF:
            self._registers[_SSR] |= _ORER
        else:
            self._registers[_RDR] = response
            self._registers[_SSR] |= _RDRF
        self._update_irq()

    def snapshot(self) -> dict[str, Any]:
        return {
            "registers": bytes(self._registers).hex(),
            "position": self._position,
            "rx_queue": list(self._rx_queue),
            "boot_remaining": self._boot_remaining,
            "ready_announced": self._ready_announced,
        }

    def restore(self, data: dict[str, Any]) -> None:
        self._registers[:] = bytes.fromhex(data["registers"])
        if "rx_queue" in data:
            self._rx_queue = deque(int(x) for x in data["rx_queue"])
            self._boot_remaining = int(
                data.get("boot_remaining", len(self._boot_frame) - int(data.get("position", 0)))
            )
            self._ready_announced = bool(
                data.get("ready_announced", self._boot_remaining == 0)
            )
        else:
            self._position = int(data["position"])
            return
        if self._gpio is not None:
            self._drive_pins()

    def _read(self, addr: int, width: int) -> int:
        value = 0
        for offset in range(addr - SCI1_BASE, addr - SCI1_BASE + width):
            value = (value << 8) | self._registers[offset]
            if offset == _RDR:
                self._registers[_SSR] &= ~_RDRF
                assert self._icu is not None
                self._icu.clear_irq(SCI1_RXI)
        return value

    def _write(self, addr: int, width: int, value: int) -> None:
        for index in range(width):
            offset = addr - SCI1_BASE + index
            byte = (value >> (8 * (width - 1 - index))) & 0xFF
            if offset == _SSR:
                self._registers[_SSR] &= byte | 0x87
            elif offset != _RDR:
                self._registers[offset] = byte
            if offset == _TDR and self._registers[_SCR] & _TE_RE == _TE_RE:
                self._on_tdr_write(byte)
            if offset in (_SCR, _SSR):
                self._update_irq()

    def _update_irq(self) -> None:
        assert self._icu is not None
        if self._registers[_SCR] & _RIE and self._registers[_SSR] & _RDRF:
            self._icu.raise_irq(SCI1_RXI)
        else:
            self._icu.clear_irq(SCI1_RXI)
