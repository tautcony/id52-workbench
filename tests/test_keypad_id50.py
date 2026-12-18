import unittest

from emu.core.memory import MemoryBus
from emu.hardware.board.keypad_id50 import (
    MATRIX_KEYS,
    PIN_PWR_SW,
    PIN_SQL,
    KeypadId50,
)
from emu.hardware.onchip.gpio import GPIO_BASE, PORT3, PORT5, PORTD, GpioController


class Id50KeypadTests(unittest.TestCase):
    def setUp(self):
        self.mem = MemoryBus(b"")
        self.gpio = GpioController()
        self.gpio.install(self.mem)
        # PORT5 bits 0..3 are row-select outputs. Idle all rows are driven LOW.
        self.mem.write_u8(GPIO_BASE + PORT5, 0x0F)
        self.keypad = KeypadId50()
        self.keypad.install(self.gpio)

    def select_row(self, row):
        # Active-LOW row select: selected row bit 0, other row bits 1.
        self.mem.write_u8(GPIO_BASE + 0x20 + PORT5, 0x0F ^ (1 << row))

    def test_idle_levels(self):
        for col in range(3):
            self.assertEqual(self.gpio.read_pin(PORTD, col), 1)
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_PWR_SW), 1)
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_SQL), 1)

    def test_matrix_key_mapping_and_row_selection(self):
        for key, (row, col) in MATRIX_KEYS.items():
            with self.subTest(key=key):
                self.keypad.press(key)
                self.select_row(row)
                self.assertEqual(self.gpio.read_pin(PORTD, col), 0)
                for other_col in range(3):
                    if other_col != col:
                        self.assertEqual(self.gpio.read_pin(PORTD, other_col), 1)
                self.select_row((row + 1) % 4)
                self.assertEqual(self.gpio.read_pin(PORTD, col), 1)
                self.keypad.release(key)
        self.assertEqual(MATRIX_KEYS["MODE"], (0, 0))
        self.assertEqual(MATRIX_KEYS["MENU"], (0, 2))
        self.assertEqual(MATRIX_KEYS["QUICK"], (3, 0))
        self.assertEqual(MATRIX_KEYS["MAIN"], (3, 2))

    def test_all_rows_low_keeps_column_pressed_for_detection(self):
        self.mem.write_u8(GPIO_BASE + 0x20 + PORT5, 0x00)
        for key in ("ENT", "MAIN"):
            with self.subTest(key=key):
                self.keypad.press(key)
                col = MATRIX_KEYS[key][1]
                self.assertEqual(self.gpio.read_pin(PORTD, col), 0)
                self.keypad.release(key)
                self.assertEqual(self.gpio.read_pin(PORTD, col), 1)

    def test_side_keys_and_reset(self):
        self.keypad.press("SQL")
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_SQL), 0)
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_PWR_SW), 1)
        self.keypad.press("PWR")
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_PWR_SW), 0)
        self.keypad.release("SQL")
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_SQL), 1)
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_PWR_SW), 0)
        self.keypad.press("MENU")
        self.select_row(0)
        self.assertEqual(self.gpio.read_pin(PORTD, 2), 0)
        self.keypad.reset()
        self.assertEqual(self.keypad.pressed_keys, set())
        self.assertEqual(self.gpio.read_pin(PORT3, PIN_PWR_SW), 1)
        self.assertEqual(self.gpio.read_pin(PORTD, 2), 1)

    def test_snapshot_round_trip(self):
        self.keypad.press("MENU")
        state = self.keypad.snapshot()
        self.keypad.release()
        self.assertEqual(self.gpio.read_pin(PORTD, 2), 1)
        self.keypad.restore(state)
        self.assertEqual(self.keypad.pressed_keys, {"MENU"})
        self.select_row(0)
        self.assertEqual(self.gpio.read_pin(PORTD, 2), 0)

    def test_unknown_key_rejected(self):
        with self.assertRaises(ValueError):
            self.keypad.press("NOPE")


if __name__ == "__main__":
    unittest.main()
