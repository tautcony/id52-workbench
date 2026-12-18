"""Common SCI1 DSP device abstraction.

Both radio models attach a TI TMS320C5517 DSP to SCI1. This module owns the
parts shared by both implementations: firmware version decoding, SCI1 register
state, RDRF interrupt handling, and the small DspDevice lifecycle contract.
Model-specific protocol behavior lives in ``dsp_id52.py`` and ``dsp_id50.py``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from emu.core.memory import MemoryBus
from emu.hardware.board.spiflash import SPI_FLASH_SIZE
from emu.hardware.onchip.gpio import PORT3, GpioController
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


class DspDevice(ABC):
    """Shared SCI1 register and boot-frame plumbing for a connected DSP."""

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
        self.reset()

    def diagnostics(self) -> dict:
        """DSP 固件镜像的版本与校验结果。"""
        return dict(self.version_info)

    def tick(self, ms: int = 1) -> None:
        """Advance time-driven DSP behavior (no-op by default)."""

    def reset(self) -> None:
        self._registers = bytearray(8)
        self._registers[_TDR] = 0xFF
        self._registers[_SSR] = 0x84
        if self._icu is not None:
            self._icu.clear_irq(SCI1_RXI)
        self._on_reset()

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

    @abstractmethod
    def _on_reset(self) -> None:
        """Initialize model-specific state and pins after SCI registers reset."""

    @abstractmethod
    def _on_install(self) -> None:
        """Drive model-specific pins after SCI1 has been bound."""

    @abstractmethod
    def _on_tdr_write(self, byte: int) -> None:
        """React to one byte written to TDR while TE and RE are enabled."""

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
