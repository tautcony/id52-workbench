"""Hardware model profiles for selecting attached board devices and image layouts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from emu.hardware.board.dsp_id50 import DspProtocol, seed_id50_flash
from emu.hardware.board.dsp_id52 import DspSerial
from emu.hardware.board.keypad import KeypadDevice
from emu.hardware.board.keypad_id50 import KeypadId50
from emu.hardware.board.keypad_id52 import KeypadMatrix
from emu.hardware.board.lcd import LcdController
from emu.hardware.board.mono_lcd import MonoLcdController
from emu.hardware.onchip.gpio import PORT3, PORTB, PORTC, PORTG


@dataclass(frozen=True)
class BoardModel:
    """Declarative hardware profile for an emulated radio model."""

    name: str
    components: tuple[str, ...]
    component_sizes: dict[str, int]
    required_images: tuple[str, ...]
    has_subcpu: bool = True
    has_parallel_nor: bool = True
    has_gps: bool = True
    gpio_pulls: tuple[tuple[int, int, bool], ...] = ()
    lcd_kind: str = "st7796s"
    dsp_kind: str = "id52-sci1"
    keypad_kind: str = "none"
    dsp_flash_seed: Callable[[bytearray], None] | None = None
    has_psram: bool = True
    cpu_label: str = "IC1 · RX71M"

    def supports_image(self, key: str) -> bool:
        if key.startswith("sub-"):
            return self.has_subcpu
        if key == "parallel":
            return self.has_parallel_nor
        if key == "sram":
            return self.has_psram
        return True

    def create_lcd(self) -> Any:
        """Instantiate the LCD controller configured for this model."""
        if self.lcd_kind == "st7796s":
            return LcdController()
        if self.lcd_kind == "id50-mono":
            return MonoLcdController()
        raise ValueError(f"未知 LCD 类型：{self.lcd_kind!r}")

    def create_keypad(self) -> KeypadDevice | None:
        """Instantiate the keypad configured for this model."""
        if self.keypad_kind == "none":
            return None
        if self.keypad_kind == "id52":
            return KeypadMatrix()
        if self.keypad_kind == "id50":
            return KeypadId50()
        raise ValueError(f"未知键盘类型：{self.keypad_kind!r}")

    def create_dsp(self, rom: bytes = b"") -> Any:
        """Instantiate the DSP link configured for this model."""
        if self.dsp_kind == "id52-sci1":
            return DspSerial(rom)
        if self.dsp_kind == "id50-sci1":
            return DspProtocol(rom, expected_size=0x30000, backup_offset=0x2FFEE)
        raise ValueError(f"未知 DSP 类型：{self.dsp_kind!r}")

    def seed_dsp_flash(self, data: bytearray) -> None:
        """Apply factory DSP flash content that is not part of the update DAT."""
        if self.dsp_flash_seed is not None:
            self.dsp_flash_seed(data)


ID52_MODEL = BoardModel(
    name="ID-52",
    components=("rx-code", "sub-code", "spi", "parallel"),
    component_sizes={
        "rx-code": 0x200000,
        "sub-code": 0x8000,
        "spi": 0x40000,
        "parallel": 0x1000000,
    },
    required_images=("rx-code", "rx-data", "spi", "parallel", "sub-code", "sub-eeprom"),
    has_subcpu=True,
    has_parallel_nor=True,
    has_gps=True,
    gpio_pulls=((PORT3, 0xFF, True), (PORTC, 0x03, True), (PORTG, 0xEF, True)),
    lcd_kind="st7796s",
    dsp_kind="id52-sci1",
    keypad_kind="id52",
)

ID50_MODEL = BoardModel(
    name="ID-50",
    components=("rx-code", "spi"),
    component_sizes={
        "rx-code": 0x200000,
        "spi": 0x30000,
    },
    required_images=("rx-code", "rx-data", "spi"),
    has_subcpu=False,
    has_parallel_nor=False,
    has_psram=False,
    cpu_label="IC44 · RX64M",
    has_gps=True,
    gpio_pulls=((PORTB, 0x10, True), (PORTC, 0x03, True)),  # MIC_PTT, ANOISE/BNOISE
    lcd_kind="id50-mono",
    dsp_kind="id50-sci1",
    keypad_kind="id50",
    dsp_flash_seed=seed_id50_flash,
)

MODELS: dict[str, BoardModel] = {
    "ID-52": ID52_MODEL,
    "ID-50": ID50_MODEL,
}

_ALIASES: dict[str, str] = {
    "id52": "ID-52",
    "id-52": "ID-52",
    "id50": "ID-50",
    "id-50": "ID-50",
}


def resolve_model(model: str | BoardModel | None = None) -> BoardModel:
    """Resolve a model name, alias, or BoardModel instance (defaults to ID-52)."""
    if model is None:
        return ID52_MODEL
    if isinstance(model, BoardModel):
        return model
    key = _ALIASES.get(model.strip().lower(), model.strip())
    if key not in MODELS:
        raise ValueError(f"未知机型：{model!r}")
    return MODELS[key]
