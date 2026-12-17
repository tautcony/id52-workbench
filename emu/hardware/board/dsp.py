"""SCI1 link between the RX main CPU (IC1: R5F571MLDDBG) and the DSP (IC18: TMS320C5517AZCHA20) boot endpoint."""

from __future__ import annotations

from emu.core.memory import MemoryBus
from emu.hardware.board.spiflash import extract_dsp_version
from emu.hardware.onchip.gpio import PORT2, PORT3, GpioController
from emu.hardware.onchip.icu import Icu

SCI1_BASE = 0x0008A020
SCI1_RXI = 60
_CS_PIN = 5
_REQ_PIN = 4
_SCR = 2
_TDR = 3
_SSR = 4
_RDR = 5
_RIE = 0x40
_TE_RE = 0x30
_RDRF = 0x40
_ORER = 0x20


class DspSerial:
    """Clock the DSP boot frame over SCI1 when P25 selects the endpoint."""

    def __init__(self, rom: bytes = b"") -> None:
        version = extract_dsp_version(rom)["version"]
        # The main CPU expects twenty boot-info bytes. Use the flash version
        # and zero-fill the rest of the modeled payload.
        info = (version or "").encode("ascii").ljust(20, b"\0")
        body = b"\x00" + info + b"\xff"
        self._boot_frame = bytes((len(body),)) + body
        self._gpio: GpioController | None = None
        self._icu: Icu | None = None
        self.reset()

    def reset(self) -> None:
        self._registers = bytearray(8)
        self._registers[_TDR] = 0xFF
        self._registers[_SSR] = 0x84
        self._position = 0
        if self._icu is not None:
            self._icu.clear_irq(SCI1_RXI)
        if self._gpio is not None:
            self._gpio.set_external_input(PORT3, _REQ_PIN, 1)

    def install(self, mem: MemoryBus, gpio: GpioController, icu: Icu) -> None:
        self._gpio = gpio
        self._icu = icu
        gpio.set_external_input(PORT3, _REQ_PIN, int(self._position < len(self._boot_frame)))
        mem.bind_region(SCI1_BASE, len(self._registers),
                        read=self._read, write=self._write, name="SCI1")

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
                self._transfer()
            if offset in (_SCR, _SSR):
                self._update_irq()

    def _transfer(self) -> None:
        assert self._gpio is not None
        response = 0xFF
        if not self._gpio.read_pin(PORT2, _CS_PIN) and self._position < len(self._boot_frame):
            response = self._boot_frame[self._position]
            self._position += 1
            if self._position == len(self._boot_frame):
                self._gpio.set_external_input(PORT3, _REQ_PIN, 0)
        if self._registers[_SSR] & _RDRF:
            self._registers[_SSR] |= _ORER
        else:
            self._registers[_RDR] = response
            self._registers[_SSR] |= _RDRF
        self._update_irq()

    def _update_irq(self) -> None:
        assert self._icu is not None
        if self._registers[_SCR] & _RIE and self._registers[_SSR] & _RDRF:
            self._icu.raise_irq(SCI1_RXI)
        else:
            self._icu.clear_irq(SCI1_RXI)
