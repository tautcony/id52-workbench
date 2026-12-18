"""ID-52 DSP endpoint: clock the boot frame over SCI1 when P25 selects it."""

from __future__ import annotations

from emu.hardware.board.dsp import DspDevice
from emu.hardware.board.spiflash import SPI_FLASH_SIZE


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
