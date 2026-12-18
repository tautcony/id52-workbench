"""SCIFA10 clock-synchronous SPI controller + SPI NOR Flash (IC20: Eon EN25Q40B, DSP firmware).

Models Renesas RX71M (IC1: R5F571MLDDBG) SCIFA10 (``0x000D0040..0x000D0054``) connected to
the external SPI NOR Flash (``IC20: EN25Q40B``, loaded with 256 KiB ``component3.bin``) with
active-low ``CS#`` on ``PORT1.bit6``.
"""

from __future__ import annotations

from collections import deque

from emu.core.memory import MemoryBus
from emu.core.storage import Chip
from emu.hardware.onchip.gpio import PORT1, GpioController

SPI_FLASH_SIZE = 0x40000  # 256 KiB

DSP_VERSION_OFFSET_PRIMARY = 0x10020
DSP_VERSION_OFFSET_BACKUP = 0x3FFEE
DSP_VERSION_BYTES = 16  # 8 x 16-bit big-endian UTF-16BE / ASCII characters

# SCIFA10 register addresses (0x000D0040..0x000D0054)
SCIFA10_BASE = 0x000D0040
SCIFA10_SMR = 0x000D0040   # 2B Serial Mode Register
SCIFA10_BRR = 0x000D0042   # 1B Bit Rate Register
SCIFA10_SCR = 0x000D0044   # 2B Serial Control Register
SCIFA10_FTDR = 0x000D0046  # 1B Transmit FIFO Data Register
SCIFA10_FSR = 0x000D0048   # 2B Serial Status Register
SCIFA10_FRDR = 0x000D004A  # 1B Receive FIFO Data Register
SCIFA10_FCR = 0x000D004C   # 2B FIFO Control Register
SCIFA10_FDR = 0x000D004E   # 2B FIFO Data Count Register
SCIFA10_SPTR = 0x000D0050  # 2B Serial Port Register
SCIFA10_LSR = 0x000D0052   # 2B Line Status Register
SCIFA10_SPMR = 0x000D0054  # 1B Serial Extended Mode Register

# SCR bit masks
_SCR_TE = 0x0020  # Transmit Enable
_SCR_RE = 0x0010  # Receive Enable

# FSR bit masks (big-endian 16-bit: low byte is at 0x0D0049)
_FSR_TEND = 0x0040  # Transmit End
_FSR_TDFE = 0x0020  # Transmit FIFO Data Empty
_FSR_RDF = 0x0002   # Receive FIFO Data Full

# Standard 2Mbit/4Mbit JEDEC SPI NOR Flash ID (e.g., W25Q40 / W25Q20)
_JEDEC_ID = (0xEF, 0x40, 0x13)

# SPI NOR Flash opcodes
_CMD_WRDI = 0x04
_CMD_RDSR = 0x05
_CMD_WREN = 0x06
_CMD_READ = 0x03
_CMD_EN_RESET = 0x66
_CMD_RESET = 0x99
_CMD_RDID = 0x9F

# Status Register bits
_SR_WEL = 0x02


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


def extract_dsp_version(data: bytes | bytearray) -> dict:
    """Extract and validate the DSP firmware version from a 256 KiB SPI flash image.

    Checks both ``0x10020`` and ``0x3FFEE`` (16-byte UTF-16BE / 16-bit BE ASCII,
    e.g. ``"3.61-000"``) and verifies image size and cross-offset consistency.
    """
    size = len(data)
    warnings: list[str] = []

    if size == 0:
        warnings.append("SPI flash image is empty (expected 262144 bytes / 0x40000)")
    elif size != SPI_FLASH_SIZE:
        warnings.append(
            f"SPI flash image size mismatch: got 0x{size:X} ({size} bytes), "
            f"expected 0x{SPI_FLASH_SIZE:X} ({SPI_FLASH_SIZE} bytes)"
        )

    v1 = _decode_dsp_version_field(data, DSP_VERSION_OFFSET_PRIMARY)
    v2 = _decode_dsp_version_field(data, DSP_VERSION_OFFSET_BACKUP)

    if v1 is None:
        warnings.append(f"Failed to decode DSP version at 0x{DSP_VERSION_OFFSET_PRIMARY:05X}")
    if v2 is None:
        warnings.append(f"Failed to decode DSP version at 0x{DSP_VERSION_OFFSET_BACKUP:05X}")

    consistent = v1 is not None and v1 == v2
    if v1 is not None and v2 is not None and v1 != v2:
        warnings.append(
            f"DSP version mismatch: 0x{DSP_VERSION_OFFSET_PRIMARY:05X}={v1!r} "
            f"!= 0x{DSP_VERSION_OFFSET_BACKUP:05X}={v2!r}"
        )

    valid = size == SPI_FLASH_SIZE and consistent
    return {
        "version": v1 if v1 is not None else v2,
        "at_10020": v1,
        "at_3ffee": v2,
        "consistent": consistent,
        "size": size,
        "valid": valid,
        "warnings": warnings,
    }


class ScifaSpiFlash:
    """SCIFA10 clock-synchronous SPI peripheral + 256 KiB JEDEC SPI NOR Flash."""

    def __init__(
        self,
        data: bytes | bytearray = b"",
        *,
        gpio: GpioController | None = None,
    ) -> None:
        self.chip = Chip(bytearray(b"\xff") * 0x80000)
        self.data = self.chip.data
        self.page = bytearray()
        self.page_index = 0
        if data:
            n = min(len(data), len(self.data))
            self.data[:n] = data[:n]

        self._gpio: GpioController | None = gpio

        # SCIFA10 register state
        self._smr = 0x0000
        self._brr = 0xFF
        self._scr = 0x0000
        self._fcr = 0x0000
        self._sptr = 0x0003
        self._lsr = 0x0000
        self._spmr = 0x00
        self._rdf = False
        self._rx_queue: deque[int] = deque()

        # SPI NOR Flash state
        self._cs_active = False
        self._status_reg = 0x00
        self._reset_enable = False
        self._cmd: int | None = None
        self._addr_bytes: list[int] = []
        self._read_addr = 0
        self._rdid_index = 0

    def install(self, mem: MemoryBus, gpio: GpioController | None = None) -> None:
        """Bind SCIFA10 registers to *mem* and watch ``PORT1.bit6`` (CS#) on *gpio*."""
        if gpio is not None:
            self._gpio = gpio

        mem.bind_register(
            SCIFA10_SMR, 2,
            lambda: self._smr,
            self._write_smr,
            name="SCIFA10.SMR",
        )
        mem.bind_register(
            SCIFA10_BRR, 1,
            lambda: self._brr,
            self._write_brr,
            name="SCIFA10.BRR",
        )
        mem.bind_register(
            SCIFA10_SCR, 2,
            lambda: self._scr,
            self._write_scr,
            name="SCIFA10.SCR",
        )
        mem.bind_register(
            SCIFA10_FTDR, 1,
            lambda: 0xFF,
            self._write_ftdr,
            name="SCIFA10.FTDR",
        )
        mem.bind_register(
            SCIFA10_FSR, 2,
            self._read_fsr,
            self._write_fsr,
            name="SCIFA10.FSR",
        )
        mem.bind_register(
            SCIFA10_FRDR, 1,
            self._read_frdr,
            None,
            name="SCIFA10.FRDR",
        )
        mem.bind_register(
            SCIFA10_FCR, 2,
            lambda: self._fcr,
            self._write_fcr,
            name="SCIFA10.FCR",
        )
        mem.bind_register(
            SCIFA10_FDR, 2,
            self._read_fdr,
            None,
            name="SCIFA10.FDR",
        )
        mem.bind_register(
            SCIFA10_SPTR, 2,
            lambda: self._sptr,
            self._write_sptr,
            name="SCIFA10.SPTR",
        )
        mem.bind_register(
            SCIFA10_LSR, 2,
            lambda: self._lsr,
            self._write_lsr,
            name="SCIFA10.LSR",
        )
        mem.bind_register(
            SCIFA10_SPMR, 1,
            lambda: self._spmr,
            self._write_spmr,
            name="SCIFA10.SPMR",
        )

        if self._gpio is not None:
            self._cs_active = self._gpio.read_pin(PORT1, 6) == 0
            self._gpio.watch_pin(PORT1, 6, self._on_cs_change)

    def reset(self) -> None:
        """Reset SCIFA10 registers and flash command state (preserves flash data)."""
        self._smr = 0x0000
        self._brr = 0xFF
        self._scr = 0x0000
        self._fcr = 0x0000
        self._sptr = 0x0003
        self._lsr = 0x0000
        self._spmr = 0x00
        self._rdf = False
        self._rx_queue.clear()

        self._cs_active = False
        self._status_reg = 0x00
        self._reset_enable = False
        self._cmd = None
        self._addr_bytes.clear()
        self._read_addr = 0
        self._rdid_index = 0

    # --- GPIO CS# callback ---

    def _on_cs_change(self, port: int, pin: int, old_lvl: int, new_lvl: int) -> None:
        if old_lvl == 1 and new_lvl == 0:
            self._start_command()
        elif old_lvl == 0 and new_lvl == 1:
            self._end_command()

    def _start_command(self) -> None:
        self.page.clear()
        self.page_index = 0
        self._cs_active = True
        self._cmd = None
        self._addr_bytes.clear()
        self._read_addr = 0
        self._rdid_index = 0

    def _end_command(self) -> None:
        if self._status_reg & _SR_WEL and len(self._addr_bytes) == 3 and self._cmd in (2, 0x20, 0xD8):
            addr = self._read_addr
            if self._cmd == 2 and self.page:
                start = addr & ~255
                data = self.data[start:start+256]
                for i, value in enumerate(self.page):
                    data[(addr+i) & 255] &= value
                self.chip.commit(start, bytes(data), programmed=len(self.page))
            elif self._cmd != 2:
                size = 4096 if self._cmd == 0x20 else 65536
                self.chip.commit(addr & -size, b"\xff"*size)
            self._status_reg &= ~_SR_WEL
        self.page.clear()
        self._cs_active = False
        self._cmd = None
        self._addr_bytes.clear()
        self._rdid_index = 0

    # --- SPI NOR Flash protocol ---

    def _spi_tx_byte(self, byte: int) -> int:
        """Process one MOSI byte while CS# is active and return the MISO byte."""
        byte &= 0xFF
        if not self._cs_active:
            return 0xFF

        if self._cmd is None:
            self._cmd = byte
            if byte == _CMD_EN_RESET:
                self._reset_enable = True
            elif byte == _CMD_RESET:
                if self._reset_enable:
                    self._status_reg = 0x00
                    self._reset_enable = False
            elif byte == _CMD_WREN:
                self._status_reg |= _SR_WEL
                self._reset_enable = False
            elif byte == _CMD_WRDI:
                self._status_reg &= ~_SR_WEL
                self._reset_enable = False
            else:
                self._reset_enable = False
                if byte == _CMD_READ:
                    self._addr_bytes.clear()
                elif byte == _CMD_RDID:
                    self._rdid_index = 0
            return 0xFF

        if self._cmd in (_CMD_READ, 2, 0x20, 0xD8):
            if len(self._addr_bytes) < 3:
                self._addr_bytes.append(byte)
                if len(self._addr_bytes) == 3:
                    self._read_addr = (
                        (self._addr_bytes[0] << 16)
                        | (self._addr_bytes[1] << 8)
                        | self._addr_bytes[2]
                    ) % len(self.data)
                return 0xFF
            if self._cmd == 2:
                if len(self.page) < 256:
                    self.page.append(byte)
                else:
                    self.page[self.page_index] = byte
                    self.page_index = (self.page_index + 1) & 255
                return 0xFF
            return self._clock_rx_byte()

        if self._cmd == _CMD_RDSR:
            return self._status_reg & 0xFE  # WIP=0

        if self._cmd == _CMD_RDID:
            return self._clock_rx_byte()

        return 0xFF

    def _clock_rx_byte(self) -> int:
        """Clock out the next MISO byte from the flash for the active command."""
        if not self._cs_active:
            return 0xFF

        if self._cmd == _CMD_RDSR:
            return self._status_reg & 0xFE  # WIP=0

        if self._cmd == _CMD_READ and len(self._addr_bytes) == 3:
            val = self.data[self._read_addr]
            self.chip.record_read(1)
            self._read_addr = (self._read_addr + 1) % len(self.data)
            return val

        if self._cmd == _CMD_RDID:
            if self._rdid_index < len(_JEDEC_ID):
                val = _JEDEC_ID[self._rdid_index]
                self._rdid_index += 1
                return val
            return 0xFF

        return 0xFF

    # --- SCIFA10 register handlers ---

    def _write_smr(self, val: int) -> None:
        self._smr = val & 0xFFFF

    def _write_brr(self, val: int) -> None:
        self._brr = val & 0xFF

    def _write_scr(self, val: int) -> None:
        self._scr = val & 0xFFFF
        if self._scr & _SCR_RE:
            self._rdf = True
        else:
            self._rdf = False
            self._rx_queue.clear()

    def _write_ftdr(self, val: int) -> None:
        miso = self._spi_tx_byte(val & 0xFF)
        if self._scr & _SCR_RE:
            self._rx_queue.append(miso)
            self._rdf = True

    def _rx_ready(self) -> bool:
        return bool(self._rx_queue) or self._rdf or bool((self._scr & _SCR_RE) and self._cs_active)

    def _read_fsr(self) -> int:
        base = _FSR_TEND | _FSR_TDFE  # 0x0060
        if self._rx_ready():
            return base | _FSR_RDF  # 0x0062
        return base

    def _write_fsr(self, val: int) -> None:
        # Clear RDF when written as 0; TEND and TDFE remain ready.
        if (val & _FSR_RDF) == 0:
            self._rdf = False

    def _read_frdr(self) -> int:
        if self._rx_queue:
            val = self._rx_queue.popleft()
            if not self._rx_queue and not (self._scr & _SCR_RE):
                self._rdf = False
            return val
        return self._clock_rx_byte()

    def _write_fcr(self, val: int) -> None:
        self._fcr = val & 0xFFFF
        # RFRST (bit 1): reset receive FIFO
        if self._fcr & 0x0002:
            self._rx_queue.clear()

    def _read_fdr(self) -> int:
        return 1 if self._rx_ready() else 0

    def _write_sptr(self, val: int) -> None:
        self._sptr = val & 0xFFFF

    def _write_lsr(self, val: int) -> None:
        self._lsr = val & 0xFFFF

    def _write_spmr(self, val: int) -> None:
        self._spmr = val & 0xFF
