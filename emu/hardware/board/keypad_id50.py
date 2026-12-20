"""ID-50 physical keypad: direct GPIO side keys and PORT5/PORTD key matrix."""

from __future__ import annotations

from collections import deque
from typing import Any

from emu.hardware.board.keypad import KeypadDevice
from emu.hardware.onchip.gpio import PORT3, PORT5, PORT6, PORTB, PORTD, GpioController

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

    def __init__(self) -> None:
        super().__init__()
        self._edges: deque[int] = deque()
        self._phase = [0, 0]
        self._delay = 0

    def tx_led_on(self) -> bool:
        assert self._gpio is not None
        return bool(self._gpio.pdr[PORT6] & self._gpio.podr[PORT6] & 0x02)

    def adjust_encoder(self, idx: int, delta: int) -> None:
        # J1.05 counts both DICK edges. Each detent spans half a Gray cycle.
        edge = (idx + 1) if delta > 0 else -(idx + 1)
        self._edges.extend([edge] * (2 * abs(delta)))

    def encoder_busy(self) -> bool:
        return bool(self._edges or self._delay)

    def tick_encoders(self) -> None:
        if self._delay:
            self._delay -= 1
        elif self._edges:
            edge = self._edges.popleft()
            idx = abs(edge) - 1
            self._phase[idx] = (self._phase[idx] + (1 if edge > 0 else -1)) % 4
            self._drive_encoders()
            self._delay = 5  # Hold for six 1 ms polls, including debounce.

    def _drive_encoders(self) -> None:
        assert self._gpio is not None
        for idx, phase in enumerate(self._phase):
            pins = (3, 1, 0, 2)[phase]
            self._gpio.set_external_input(PORTB, idx, pins & 1)
            self._gpio.set_external_input(PORTB, idx + 2, pins >> 1)

    def _reset_state(self) -> None:
        self._edges.clear()
        self._phase = [0, 0]
        self._delay = 0

    def snapshot(self) -> dict[str, Any]:
        return {**super().snapshot(), "edges": list(self._edges),
                "phase": list(self._phase), "delay": self._delay}

    def restore(self, data: dict[str, Any]) -> None:
        self._edges = deque(data.get("edges", []))
        self._phase = list(data.get("phase", [0, 0]))
        self._delay = int(data.get("delay", 0))
        super().restore(data)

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
        self._drive_encoders()
        self._gpio.set_external_input(PORTB, 5, 0 if "PTT" in self.pressed_keys else 1)
        mic_ptt = ("MIC_PTT" in self.pressed_keys) or self.external_mic_ptt
        self._gpio.set_external_input(PORTB, 4, 1 if mic_ptt else 0)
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
