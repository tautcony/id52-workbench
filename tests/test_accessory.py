"""Tests for external SP/MIC jack (J301/J302), MIC_PTT, and IC37/IC38 audio routing."""

from __future__ import annotations

import unittest

from emu.core.memory import MemoryBus
from emu.hardware.board.accessory import PIN_ID50_MIC_PTT, SpMicJack
from emu.hardware.board.audio import AudioSink
from emu.hardware.board.keypad_id50 import KeypadId50
from emu.hardware.board.keypad_id52 import (
    BTMICSW_BIT,
    CODEC_RESET_BIT,
    I2S_SEL_BIT,
    INTMIC_BIT,
    MGAIN1_BIT,
    MICSW_BIT,
    TXLED_BIT,
    KeypadMatrix,
)
from emu.hardware.board.subcpu import INPUT_STATUS_OFFSET, SubCpuDevice
from emu.hardware.onchip.gpio import PORTB, GpioController


class SpMicJackTests(unittest.TestCase):
    def test_id52_presets_speaker_mute_and_subcpu_mic_ptt(self) -> None:
        gpio = GpioController()
        subcpu = SubCpuDevice()
        subcpu.install(gpio)
        keypad = KeypadMatrix()
        keypad.install(gpio, subcpu)
        jack = SpMicJack()
        jack.install(gpio, subcpu=subcpu, keypad=keypad)
        audio = AudioSink(MemoryBus(b"", b""), accessory=jack)

        # Default unplugged state: internal speaker active, MIC_PTT low (bit1=0).
        self.assertEqual(jack.preset, "none")
        self.assertFalse(jack.internal_speaker_muted)
        self.assertEqual(jack.speaker_route, "internal")
        self.assertEqual(subcpu.build_status_payload()[INPUT_STATUS_OFFSET], 0x01)

        # Earphone plug: mutes internal speaker, enables EARANT, MIC remains unplugged.
        diag = jack.configure(preset="earphone")
        self.assertEqual(diag["preset"], "earphone")
        self.assertTrue(diag["sp_plugged"])
        self.assertFalse(diag["mic_plugged"])
        self.assertTrue(diag["internal_speaker_muted"])
        self.assertTrue(diag["earphone_antenna"])
        self.assertEqual(audio.diagnostics()["speaker_route"], "external")

        # Cannot assert MIC_PTT while explicitly keeping mic_plugged=False.
        with self.assertRaises(ValueError):
            jack.configure(mic_plugged=False, mic_ptt=True)

        # Speaker-mic preset + MIC_PTT drives Sub-CPU payload[51].bit1 HIGH and queues status frame.
        queued_before = len(subcpu._rx_queue)
        diag = jack.configure(preset="speaker_mic", mic_ptt=True)
        self.assertTrue(diag["mic_plugged"])
        self.assertTrue(diag["mic_ptt"])
        self.assertEqual(subcpu.build_status_payload()[INPUT_STATUS_OFFSET], 0x03)
        self.assertGreater(len(subcpu._rx_queue), queued_before)

        # Snapshot/restore preserves plug & MIC_PTT state.
        snap = jack.snapshot()
        jack.configure(preset="none")
        self.assertEqual(subcpu.build_status_payload()[INPUT_STATUS_OFFSET], 0x01)
        jack.restore(snap)
        self.assertTrue(jack.sp_plugged and jack.mic_plugged and jack.mic_ptt)
        self.assertEqual(subcpu.build_status_payload()[INPUT_STATUS_OFFSET], 0x03)

    def test_id52_ic37_ic38_audio_switch_decoding(self) -> None:
        gpio = GpioController()
        subcpu = SubCpuDevice()
        subcpu.install(gpio)
        keypad = KeypadMatrix()
        keypad.install(gpio, subcpu)
        jack = SpMicJack()
        jack.install(gpio, subcpu=subcpu, keypad=keypad)

        # Idle RX (0x0281): I2S_SEL + CODEC_RESET + MGAIN1, no mic switch active.
        keypad._latched_rows = I2S_SEL_BIT | CODEC_RESET_BIT | MGAIN1_BIT
        self.assertEqual(jack.mic_route, "none")

        # INTPTT TX (0x52C0): INTMIC + MICSW + TXLED -> internal MEMS mic.
        keypad._latched_rows = INTMIC_BIT | MICSW_BIT | MGAIN1_BIT | CODEC_RESET_BIT | TXLED_BIT
        self.assertEqual(jack.mic_route, "internal")
        sw = jack.diagnostics()["ic37_ic38"]
        self.assertTrue(sw["intmic"] and sw["micsw"] and not sw["btmicsw"])

        # MIC_PTT TX (0x12C0): MICSW without INTMIC -> external mic.
        keypad._latched_rows = MICSW_BIT | MGAIN1_BIT | CODEC_RESET_BIT | TXLED_BIT
        self.assertEqual(jack.mic_route, "external")
        sw = jack.diagnostics()["ic37_ic38"]
        self.assertFalse(sw["intmic"])
        self.assertTrue(sw["micsw"])

        # Bluetooth mic switch active -> bluetooth route.
        keypad._latched_rows = BTMICSW_BIT | CODEC_RESET_BIT
        self.assertEqual(jack.mic_route, "bluetooth")

    def test_id50_portb4_mic_ptt_linkage(self) -> None:
        gpio = GpioController()
        gpio.set_default_pull(PORTB, 1 << PIN_ID50_MIC_PTT, high=False)
        keypad = KeypadId50()
        keypad.install(gpio)
        jack = SpMicJack()
        jack.install(gpio, keypad=keypad)

        self.assertEqual(gpio.read_pin(PORTB, PIN_ID50_MIC_PTT), 0)
        jack.configure(preset="speaker_mic", mic_ptt=True)
        self.assertEqual(gpio.read_pin(PORTB, PIN_ID50_MIC_PTT), 1)
        self.assertEqual(jack.mic_route, "external")

        # Releasing accessory MIC_PTT returns PORTB.4 LOW unless key "MIC_PTT" is held.
        jack.configure(mic_ptt=False)
        self.assertEqual(gpio.read_pin(PORTB, PIN_ID50_MIC_PTT), 0)
        keypad.press("MIC_PTT")
        self.assertEqual(gpio.read_pin(PORTB, PIN_ID50_MIC_PTT), 1)
        keypad.release("MIC_PTT")
        self.assertEqual(gpio.read_pin(PORTB, PIN_ID50_MIC_PTT), 0)


if __name__ == "__main__":
    unittest.main()
