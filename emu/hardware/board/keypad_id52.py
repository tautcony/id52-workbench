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

# Active-LOW column mask in SubCpuDevice status payload[50] (STM32L051 masks bits 0..4 with & 0x1F).
KEY_COLUMNS_IDLE = 0x1F
SUBTXD_BIT = 0x04     # payload[50] bit 2 (PA9)
SUBRXD_BIT = 0x08     # payload[50] bit 3 (PA10)
SUB_YOBI2_BIT = 0x10  # payload[50] bit 4 (PD2)

# Side-key IDs (Service Manual) -> PORT3 pin number.
SIDE_KEYS: dict[str, int] = {
    "SQL": PIN_SQL,  # S14 [SQL]
    "PWR": PIN_PWR_SW,  # S13 [PWR]
}

# 16-bit IC37 (bits 8..15) / IC38 (bits 0..7) SN74HC595BRWN latch outputs.
# Active-LOW latch bits 4..1 select rows KS0..KS3, respectively.
I2S_SEL_BIT = 1 << 0      # IC38 QA
KS3_BIT = 1 << 1          # IC38 QB
KS2_BIT = 1 << 2          # IC38 QC
KS1_BIT = 1 << 3          # IC38 QD
KS0_BIT = 1 << 4          # IC38 QE
PFMC_BIT = 1 << 5         # IC38 QF
TXLED_BIT = 1 << 6        # IC38 QG
CODEC_RESET_BIT = 1 << 7  # IC38 QH (active-low reset)
BERC_BIT = 1 << 8         # IC37 QA
MGAIN1_BIT = 1 << 9       # IC37 QB
MGAIN2_BIT = 1 << 10      # IC37 QC
BTMICSW_BIT = 1 << 11     # IC37 QD (BT mic switch)
MICSW_BIT = 1 << 12       # IC37 QE (mic analog switch)
MGAIN3_BIT = 1 << 13      # IC37 QF
INTMIC_BIT = 1 << 14      # IC37 QG (internal MEMS mic power)
DCSFT_BIT = 1 << 15       # IC37 QH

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

    def audio_switches(self) -> dict[str, int | bool]:
        """Decode IC37/IC38 audio routing and mic gain bits from the latched shift register."""
        sr = self._latched_rows
        return {
            "raw": sr,
            "i2s_sel": bool(sr & I2S_SEL_BIT),
            "codec_reset_n": bool(sr & CODEC_RESET_BIT),
            "micsw": bool(sr & MICSW_BIT),
            "btmicsw": bool(sr & BTMICSW_BIT),
            "intmic": bool(sr & INTMIC_BIT),
            "mgain1": bool(sr & MGAIN1_BIT),
            "mgain2": bool(sr & MGAIN2_BIT),
            "mgain3": bool(sr & MGAIN3_BIT),
        }

    def active_columns(self, row_mask: int | None = None) -> int:
        """Return 5-bit active-LOW column byte (& 0x1F) for Sub-CPU status payload[50]."""
        mask = self._latched_rows if row_mask is None else row_mask
        cols = KEY_COLUMNS_IDLE
        for key in self.pressed_keys:
            entry = MATRIX_KEYS.get(key)
            if entry is None:
                continue
            row_bit, col_bit = entry
            if (mask & row_bit) == 0:
                cols &= ~col_bit
        return cols & KEY_COLUMNS_IDLE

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
            self._subcpu.mic_ptt_pressed = ("MIC_PTT" in self.pressed_keys) or self.external_mic_ptt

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
