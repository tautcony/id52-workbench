"""ID-52 physical keypad: PORT3 side keys and Sub-CPU shift-register matrix."""

from __future__ import annotations

from emu.hardware.board.keypad import KeypadDevice
from emu.hardware.onchip.gpio import PORT3, PORTC, PORTJ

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
TXLED_BIT = 1 << 6  # IC38 QG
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


class KeypadMatrix(KeypadDevice):
    """Models ID-52 side keys (PORT3) and front-panel key matrix (PORTC/PORTJ -> Sub-CPU)."""

    kind = "id52"

    def __init__(self) -> None:
        super().__init__()
        self._shift_reg: int = 0xFFFF
        self._latched_rows: int = 0xFFFF & ~TXLED_BIT

    def _install(self) -> None:
        assert self._gpio is not None
        gpio = self._gpio
        gpio.set_default_pull(PORT3, (1 << PIN_PWR_SW) | (1 << PIN_SQL), high=True)
        gpio.watch_pin(PORTC, PIN_CK, self._on_sr_clk)
        gpio.watch_pin(PORTJ, PIN_LIOSTB, self._on_sr_latch)

    def tx_led_on(self) -> bool:
        return bool(self._latched_rows & TXLED_BIT)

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

    def _reset_state(self) -> None:
        self._shift_reg = 0xFFFF
        self._latched_rows = 0xFFFF & ~TXLED_BIT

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
            sql_pressed = "SQL" in self.pressed_keys
            pwr_pressed = "PWR" in self.pressed_keys
            self._gpio.set_external_input(PORT3, PIN_SQL, 0 if sql_pressed else 1)
            self._gpio.set_external_input(PORT3, PIN_PWR_SW, 0 if pwr_pressed else 1)
        self._sync_subcpu()

    def _sync_subcpu(self) -> None:
        if self._subcpu is not None:
            self._subcpu.key_columns = self.active_columns()
            self._subcpu.ptt_pressed = "PTT" in self.pressed_keys

    def snapshot(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "pressed_keys": sorted(self.pressed_keys),
            "shift_reg": int(self._shift_reg),
            "latched_rows": int(self._latched_rows),
        }

    def restore(self, data: dict[str, object]) -> None:
        raw_keys = data.get("pressed_keys", [])
        self.pressed_keys = {str(key) for key in raw_keys} if isinstance(raw_keys, (list, tuple, set)) else set()
        if "shift_reg" in data:
            self._shift_reg = int(data["shift_reg"])  # type: ignore[arg-type]
        if "latched_rows" in data:
            self._latched_rows = int(data["latched_rows"])  # type: ignore[arg-type]
        self._sync_outputs()
