"""ID-50 physical keypad: direct GPIO side keys and PORT5/PORTD key matrix."""

from __future__ import annotations

from emu.hardware.board.keypad import KeypadDevice
from emu.hardware.onchip.gpio import PORT3, PORT5, PORTD, GpioController

# Side keys on PORT3 (active-LOW external inputs, idle HIGH = 1).
PIN_PWR_SW = 1  # PORT3.bit1
PIN_SQL = 5     # PORT3.bit5

# Front-panel matrix: PORT5.PODR bits 0..3 drive rows LOW, PORTD.PIDR bits 0..2
# are active-LOW column inputs with internal pull-ups configured by firmware.
ROW_PORT = PORT5
ROW_MASK = 0x0F
COL_PORT = PORTD
COL_MASK = 0x07

# Front-panel keys -> (row bit index 0..3, column bit index 0..2).
MATRIX_KEYS: dict[str, tuple[int, int]] = {
    "MODE": (0, 0),
    "LEFT": (0, 1),
    "MENU": (0, 2),
    "DOWN": (1, 0),
    "ENT": (1, 1),
    "UP": (1, 2),
    "M_CALL": (2, 0),
    "RIGHT": (2, 1),
    "V_MHZ": (2, 2),
    "QUICK": (3, 0),
    "MAIN": (3, 2),
}


class KeypadId50(KeypadDevice):
    """Models ID-50 side keys (PORT3) and 4x3 matrix (PORT5 rows, PORTD columns)."""

    kind = "id50"

    def _install(self) -> None:
        assert self._gpio is not None
        gpio: GpioController = self._gpio
        gpio.set_default_pull(PORT3, (1 << PIN_PWR_SW) | (1 << PIN_SQL), high=True)
        gpio.set_default_pull(COL_PORT, COL_MASK, high=True)
        for bit in range(4):
            gpio.watch_pin(ROW_PORT, bit, self._on_row_change)

    def _on_row_change(self, _port: int, _pin: int, _old: int, _new: int) -> None:
        self._sync_matrix()

    def _sync_outputs(self) -> None:
        if self._gpio is None:
            return
        self._gpio.set_external_input(
            PORT3, PIN_SQL, 0 if "SQL" in self.pressed_keys else 1
        )
        self._gpio.set_external_input(
            PORT3, PIN_PWR_SW, 0 if "PWR" in self.pressed_keys else 1
        )
        self._sync_matrix()

    def _sync_matrix(self) -> None:
        if self._gpio is None:
            return
        gpio = self._gpio
        pdr = gpio.pdr[ROW_PORT]
        podr = gpio.podr[ROW_PORT]
        for col in range(3):
            low = False
            for key in self.pressed_keys:
                entry = MATRIX_KEYS.get(key)
                if entry is None:
                    continue
                row, key_col = entry
                if key_col != col:
                    continue
                bit = 1 << row
                if (pdr & bit) and not (podr & bit):
                    low = True
                    break
            gpio.set_external_input(COL_PORT, col, 0 if low else None)
