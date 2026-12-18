"""ID-52 DSP endpoint: clock the boot frame over SCI1 when P25 selects it."""

from __future__ import annotations

from emu.hardware.board.dsp import DspDevice, _CS_PIN, _REQ_PIN, _RDRF, _SSR, _RDR, _ORER
from emu.hardware.board.spiflash import SPI_FLASH_SIZE
from emu.hardware.onchip.gpio import PORT2, PORT3


class DspSerial(DspDevice):
    """Model the ID-52 DSP boot-info exchange on SCI1."""

    def __init__(
        self,
        rom: bytes = b"",
        *,
        expected_size: int = SPI_FLASH_SIZE,
        backup_offset: int = 0x3FFEE,
    ) -> None:
        super().__init__(
            rom, expected_size=expected_size, backup_offset=backup_offset
        )

    def _on_reset(self) -> None:
        self._position = 0
        if self._gpio is not None:
            self._gpio.set_external_input(PORT3, _REQ_PIN, 1)

    def _on_install(self) -> None:
        assert self._gpio is not None
        self._gpio.set_external_input(
            PORT3, _REQ_PIN, int(self._position < len(self._boot_frame))
        )

    def _on_tdr_write(self, byte: int) -> None:
        self._transfer()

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
