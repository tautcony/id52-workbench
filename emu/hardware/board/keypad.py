"""Common keypad device interface and shared key names."""

from __future__ import annotations

from typing import Any

from emu.hardware.onchip.gpio import GpioController

ALL_KEY_NAMES: frozenset[str] = frozenset({
    "SQL", "PWR", "PTT",
    "MODE", "LEFT", "MENU",
    "DOWN", "ENT", "UP",
    "M_CALL", "RIGHT", "V_MHZ",
    "QUICK", "MAIN",
})


def normalize_key(key_name: str) -> str:
    """Return the canonical key name or raise ``ValueError``."""
    name = key_name.strip().upper()
    if name not in ALL_KEY_NAMES:
        raise ValueError(f"Unknown key name: {key_name!r}")
    return name


class KeypadDevice:
    """Base interface shared by model-specific keypad implementations."""

    kind = "generic"

    def __init__(self) -> None:
        self.pressed_keys: set[str] = set()
        self._gpio: GpioController | None = None
        self._subcpu: Any = None

    def install(self, gpio: GpioController, subcpu: Any = None) -> None:
        self._gpio = gpio
        self._subcpu = subcpu
        self._install()
        self._sync_outputs()

    def press(self, key_name: str) -> None:
        self.pressed_keys.add(normalize_key(key_name))
        self._sync_outputs()

    def release(self, key_name: str | None = None) -> None:
        if key_name is None:
            self.pressed_keys.clear()
        else:
            self.pressed_keys.discard(normalize_key(key_name))
        self._sync_outputs()

    def reset(self) -> None:
        self.pressed_keys.clear()
        self._reset_state()
        self._sync_outputs()

    def snapshot(self) -> dict[str, Any]:
        return {"kind": self.kind, "pressed_keys": sorted(self.pressed_keys)}

    def restore(self, data: dict[str, Any]) -> None:
        self.pressed_keys = {str(key) for key in data.get("pressed_keys", [])}
        self._sync_outputs()

    def encoder_busy(self) -> bool:
        return False

    def tick_encoders(self) -> None:
        pass

    def adjust_encoder(self, idx: int, delta: int) -> None:
        raise ValueError("当前面板无直连编码器")

    def tx_led_on(self) -> bool:
        return False

    def _install(self) -> None:
        pass

    def _reset_state(self) -> None:
        pass

    def _sync_outputs(self) -> None:
        pass


# Re-export the ID-52 implementation at the historical import location.
from emu.hardware.board.keypad_id52 import (  # noqa: E402
    KS0_BIT,
    KS1_BIT,
    KS2_BIT,
    KS3_BIT,
    MATRIX_KEYS,
    PIN_CK,
    PIN_DATA,
    PIN_LIOSTB,
    PIN_PWR_SW,
    PIN_SQL,
    SIDE_KEYS,
    SUBTXD_BIT,
    SUBRXD_BIT,
    SUB_YOBI2_BIT,
    KeypadMatrix,
)
