"""Monochrome 128x104 4-wire SPI LCD controller model (PORT9 bit-bang) for ID-50."""

from __future__ import annotations

from typing import Any

from emu.core.memory import MemoryBus
from emu.hardware.onchip.gpio import GpioController

MONO_WIDTH = 128
MONO_HEIGHT = 104
MONO_PAGES = MONO_HEIGHT // 8  # 13 pages (128 * 13 = 1664 bytes)
MONO_GRAM_SIZE = MONO_WIDTH * MONO_PAGES
FB_WIDTH = 320
FB_HEIGHT = 280
MONO_FB_SIZE = FB_WIDTH * FB_HEIGHT * 2  # 320x280 big-endian RGB565 for UI/PNG
_SCALE = 2
_OX = (FB_WIDTH - MONO_WIDTH * _SCALE) // 2   # 32
_OY = (FB_HEIGHT - MONO_HEIGHT * _SCALE) // 2  # 36

_PORT9 = 9
_PIN_SI = 2
_PIN_CS = 3
_PIN_SCLK = 4
_PIN_A0 = 5
_PIN_RESET = 6

_TWO_BYTE_CMDS = frozenset({0x40, 0x44, 0x48, 0x81, 0xAB})
_ON_RGB565 = b"\x00\x00"   # dark pixel on reflective monochrome LCD
_OFF_RGB565 = b"\xdf\xba"  # pale green-gray reflective background
_BORDER_RGB565 = b"\x18\xe3"  # dark bezel around 128x104*2 area


class MonoLcdController:
    """Page-addressed 128x104 monochrome LCD driven via PORT9 4-wire SPI."""

    width = FB_WIDTH
    height = FB_HEIGHT

    def __init__(self) -> None:
        self._gram = bytearray(MONO_GRAM_SIZE)
        self._cached_frame: bytes = bytes(MONO_FB_SIZE)
        self._committed_frame: bytes = self._cached_frame
        self._dirty: bool = True
        self._committed_dirty: bool = False
        self.generation: int = 0
        self.committed_generation: int = 0

        self.display_on: bool = False
        self.sleep_out: bool = True
        self.contrast: int = 0x2E
        self.madctl: int = 0
        self.colmod: int = 0x01

        self._page: int = 0
        self._col: int = 0
        self._pending_cmd: int | None = None
        self._shift: int = 0
        self._bits: int = 0

        self.total_frames: int = 0
        self.total_pixels: int = 0
        self.command_count: int = 0
        self.invalid_writes: int = 0
        self._gpio: GpioController | None = None

    def install(self, mem: MemoryBus, gpio: GpioController | None = None) -> None:
        """Watch PORT9 pins (SI=2, CS#=3, SCLK=4, A0=5, RESET#=6)."""
        self._gpio = gpio
        if gpio is None:
            return
        gpio.watch_pin(_PORT9, _PIN_CS, self._on_cs)
        gpio.watch_pin(_PORT9, _PIN_SCLK, self._on_sclk)
        gpio.watch_pin(_PORT9, _PIN_RESET, self._on_reset)

    def _on_reset(self, _port: int, _pin: int, old: int, level: int) -> None:
        if old and not level:
            self.display_on = False
            self._page = 0
            self._col = 0
            self._pending_cmd = None
            self._shift = 0
            self._bits = 0

    def _on_cs(self, _port: int, _pin: int, old: int, level: int) -> None:
        if old and not level:
            self._shift = 0
            self._bits = 0

    def _on_sclk(self, _port: int, _pin: int, old: int, level: int) -> None:
        if self._gpio is None or not (not old and level):
            return
        podr = self._gpio.podr[_PORT9]
        if (podr >> _PIN_CS) & 1:
            return
        si = (podr >> _PIN_SI) & 1
        self._shift = ((self._shift << 1) | si) & 0xFF
        self._bits += 1
        if self._bits < 8:
            return
        byte = self._shift
        self._shift = 0
        self._bits = 0
        if (podr >> _PIN_A0) & 1:
            self._write_data(byte)
        else:
            self._write_cmd(byte)

    def _write_cmd(self, byte: int) -> None:
        if self._pending_cmd is not None:
            if self._pending_cmd == 0x81:
                self.contrast = byte
            self._pending_cmd = None
            return
        self.command_count += 1
        if byte in _TWO_BYTE_CMDS:
            self._pending_cmd = byte
        elif byte == 0xAE:
            self.display_on = False
        elif byte == 0xAF:
            self.display_on = True
            self.sleep_out = True
            self._commit_frame()
        elif 0xB0 <= byte <= 0xBF:
            self._page = byte & 0x0F
        elif 0x10 <= byte <= 0x1F:
            self._col = (self._col & 0x0F) | ((byte & 0x0F) << 4)
        elif byte <= 0x0F:
            self._col = (self._col & 0xF0) | (byte & 0x0F)

    def _write_data(self, byte: int) -> None:
        if 0 <= self._page < MONO_PAGES and 0 <= self._col < MONO_WIDTH:
            self._gram[self._page * MONO_WIDTH + self._col] = byte
            self._dirty = True
            self._committed_dirty = True
            self.generation += 1
            self.total_pixels += 8
        self._col = (self._col + 1) & 0xFF
        if self._page == MONO_PAGES - 1 and self._col == MONO_WIDTH:
            self.total_frames += 1
            self._commit_frame()

    def _render_rgb565(self) -> bytes:
        out = bytearray(_BORDER_RGB565 * (FB_WIDTH * FB_HEIGHT))
        gram = self._gram
        for page in range(MONO_PAGES):
            page_off = page * MONO_WIDTH
            for col in range(MONO_WIDTH):
                bits = gram[page_off + col]
                for bit in range(8):
                    px = _ON_RGB565 if (bits >> bit) & 1 else _OFF_RGB565
                    y0 = _OY + (page * 8 + bit) * _SCALE
                    x0 = _OX + col * _SCALE
                    row0 = (y0 * FB_WIDTH + x0) * 2
                    row1 = ((y0 + 1) * FB_WIDTH + x0) * 2
                    pair = px + px
                    out[row0:row0 + 4] = pair
                    out[row1:row1 + 4] = pair
        return bytes(out)

    def _commit_frame(self) -> None:
        if self._dirty:
            self._cached_frame = self._render_rgb565()
            self._dirty = False
        if self._committed_dirty:
            self._committed_frame = self._cached_frame
            self.committed_generation += 1
            self._committed_dirty = False

    def frame_bytes(self) -> bytes:
        """Return big-endian RGB565 framebuffer (128 * 104 * 2 bytes)."""
        if self._dirty:
            self._cached_frame = self._render_rgb565()
            self._dirty = False
        return self._cached_frame

    def reset(self) -> None:
        self._gram[:] = b"\x00" * MONO_GRAM_SIZE
        self._cached_frame = bytes(MONO_FB_SIZE)
        self._committed_frame = self._cached_frame
        self._dirty = True
        self._committed_dirty = False
        self.display_on = False
        self._page = 0
        self._col = 0
        self._pending_cmd = None
        self._shift = 0
        self._bits = 0

    def committed_snapshot(self) -> tuple[int, bytes]:
        """Return (committed_generation, frame_bytes) for stream.py."""
        if self._committed_dirty:
            self._commit_frame()
        return self.committed_generation, self._committed_frame

    def snapshot(self) -> tuple[int, bytes]:
        return self.generation, self.frame_bytes()

    def diagnostics(self) -> dict[str, Any]:
        return {
            "controller": "ID-50 Mono (PORT9 4-wire SPI)",
            "width": MONO_WIDTH,
            "height": MONO_HEIGHT,
            "display_on": self.display_on,
            "contrast": self.contrast,
            "page": self._page,
            "col": self._col,
            "generation": self.generation,
            "total_frames": self.total_frames,
            "total_pixels": self.total_pixels,
            "command_count": self.command_count,
            "invalid_writes": self.invalid_writes,
        }
