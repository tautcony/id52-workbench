"""Physical keypad and side-key matrix emulation for ID-52."""

from __future__ import annotations

from typing import TYPE_CHECKING

from emu.hardware.onchip.gpio import PORT3, PORTC, PORTJ, GpioController

if TYPE_CHECKING:
    from emu.hardware.board.subcpu import SubCpuDevice

# Side keys on PORT3 (active-LOW external inputs, idle HIGH = 1).
PIN_PWR_SW = 1  # PORT3.bit1 (0x02), S13 [PWR]
PIN_SQL = 5     # PORT3.bit5 (0x20), S14 [SQL]

# 16-bit serial shift register pins (IC37/IC38 SN74HC595BRWN) for front-panel row scan (KS0..KS3).
PIN_CK = 5      # PORTC.bit5 (0x20)
PIN_DATA = 6    # PORTC.bit6 (0x40)
PIN_LIOSTB = 3  # PORTJ.bit3 (0x08)

# Active-LOW column bits in SubCpuDevice status payload[50].
SUBTXD_BIT = 0x04     # payload[50] bit 2
SUBRXD_BIT = 0x08     # payload[50] bit 3
SUB_YOBI2_BIT = 0x10  # payload[50] bit 4

# Side-key IDs (Service Manual) -> PORT3 pin number.
SIDE_KEYS: dict[str, int] = {
    "SQL": PIN_SQL,  # S14 [SQL]
    "PWR": PIN_PWR_SW,  # S13 [PWR]
}

# Active-LOW latch bits 4..1 select rows KS0..KS3, respectively.
KS0_BIT = 1 << 4
KS1_BIT = 1 << 3
KS2_BIT = 1 << 2
KS3_BIT = 1 << 1

# Front-panel matrix keys (S1..S11, SKRBAAE010) -> (row bit, column bit).
MATRIX_KEYS: dict[str, tuple[int, int]] = {
    # KS0
    "MODE": (KS0_BIT, SUBTXD_BIT),     # S4 [MODE]
    "LEFT": (KS0_BIT, SUBRXD_BIT),     # S7 [←]
    "MENU": (KS0_BIT, SUB_YOBI2_BIT),  # S11 [MENU]
    # KS1
    "DOWN": (KS1_BIT, SUBTXD_BIT),     # S3 [↓]
    "ENT": (KS1_BIT, SUBRXD_BIT),      # S6 [ENT]
    "UP": (KS1_BIT, SUB_YOBI2_BIT),    # S10 [↑]
    # KS2
    "M_CALL": (KS2_BIT, SUBTXD_BIT),   # S2 [M/CALL]
    "RIGHT": (KS2_BIT, SUBRXD_BIT),    # S5 [→]
    "V_MHZ": (KS2_BIT, SUB_YOBI2_BIT), # S9 [V/MHz]
    # KS3
    "QUICK": (KS3_BIT, SUBTXD_BIT),    # S1 [QUICK]
    "MAIN": (KS3_BIT, SUB_YOBI2_BIT),  # S8 [MAIN]
}

ALL_KEY_NAMES: frozenset[str] = frozenset(SIDE_KEYS) | frozenset(MATRIX_KEYS) | {"PTT"}


class KeypadMatrix:
    """Models ID-52 side keys (PORT3) and front-panel key matrix (PORTC/PORTJ -> Sub-CPU)."""

    def __init__(self) -> None:
        self.pressed_keys: set[str] = set()
        self._gpio: GpioController | None = None
        self._subcpu: SubCpuDevice | None = None
        self._shift_reg: int = 0xFFFF
        self._latched_rows: int = 0xFFFF

    def install(self, gpio: GpioController, subcpu: SubCpuDevice | None = None) -> None:
        """Attach GPIO pin watchers and optional SubCpuDevice reference."""
        self._gpio = gpio
        self._subcpu = subcpu

        gpio.set_default_pull(PORT3, (1 << PIN_PWR_SW) | (1 << PIN_SQL), high=True)
        gpio.watch_pin(PORTC, PIN_CK, self._on_sr_clk)
        gpio.watch_pin(PORTJ, PIN_LIOSTB, self._on_sr_latch)

        self._sync_outputs()

    def press(self, key_name: str) -> None:
        """Press a side key or front-panel matrix key."""
        name = self._normalize_key(key_name)
        self.pressed_keys.add(name)
        self._sync_outputs()

    def release(self, key_name: str | None = None) -> None:
        """Release a single key, or all keys when key_name is None."""
        if key_name is None:
            self.pressed_keys.clear()
        else:
            name = self._normalize_key(key_name)
            self.pressed_keys.discard(name)
        self._sync_outputs()

    def active_columns(self, row_mask: int | None = None) -> int:
        """Return 8-bit active-LOW column byte for Sub-CPU status payload[50]."""
        mask = self._latched_rows if row_mask is None else row_mask
        cols = 0xFF
        for key in self.pressed_keys:
            entry = MATRIX_KEYS.get(key)
            if entry is None:
                continue
            row_bit, col_bit = entry
            if (mask & row_bit) == 0:
                cols &= ~col_bit
        return cols & 0xFF

    def reset(self) -> None:
        """Release all keys and restore idle HIGH levels on PORT3 and key_columns."""
        self.pressed_keys.clear()
        self._shift_reg = 0xFFFF
        self._latched_rows = 0xFFFF
        self._sync_outputs()

    @staticmethod
    def _normalize_key(key_name: str) -> str:
        name = key_name.strip().upper()
        if name not in ALL_KEY_NAMES:
            raise ValueError(f"Unknown key name: {key_name!r}")
        return name

    def _on_sr_clk(self, _port: int, _pin: int, old_lvl: int, new_lvl: int) -> None:
        if self._gpio is None:
            return
        if old_lvl == 0 and new_lvl == 1:
            data_bit = self._gpio.read_pin(PORTC, PIN_DATA)
            self._shift_reg = ((self._shift_reg << 1) | data_bit) & 0xFFFF

    def _on_sr_latch(self, _port: int, _pin: int, old_lvl: int, new_lvl: int) -> None:
        if old_lvl == 0 and new_lvl == 1:
            self._latched_rows = self._shift_reg
            self._sync_subcpu()

    def _sync_outputs(self) -> None:
        if self._gpio is not None:
            sql_pressed = any(SIDE_KEYS.get(k) == PIN_SQL for k in self.pressed_keys)
            pwr_pressed = any(SIDE_KEYS.get(k) == PIN_PWR_SW for k in self.pressed_keys)
            self._gpio.set_external_input(PORT3, PIN_SQL, 0 if sql_pressed else 1)
            self._gpio.set_external_input(PORT3, PIN_PWR_SW, 0 if pwr_pressed else 1)
        self._sync_subcpu()

    def _sync_subcpu(self) -> None:
        if self._subcpu is not None:
            self._subcpu.key_columns = self.active_columns()
            self._subcpu.ptt_pressed = "PTT" in self.pressed_keys
