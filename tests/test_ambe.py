"""Tests for ID-50 AMBE-2400 frame unpacking, pure-Python decoding, and AudioSink mixing."""

from __future__ import annotations

import struct
import unittest

import pymbelib

from emu.core.memory import MemoryBus
from emu.hardware.board.ambe import (
    AMBE_DATA_BITS,
    AMBE_FRAME_MS,
    AMBE_SAMPLES_PER_FRAME,
    Ambe2400Decoder,
    unpack_id50_frame,
)
from emu.hardware.board.audio import AudioSink
from emu.hardware.board.dsp import PORT2, PORT3, SCI1_BASE
from emu.hardware.board.dsp_id50 import DspProtocol
from emu.hardware.onchip.gpio import GpioController
from emu.hardware.onchip.icu import Icu

_SCI1_SCR = SCI1_BASE + 2
_SCI1_TDR = SCI1_BASE + 3
_SCI1_RDR = SCI1_BASE + 5


def _sci1_exchange(mem: MemoryBus, gpio: GpioController, tx: bytes) -> bytes:
    mem.write_u8(_SCI1_SCR, 0x30)
    gpio.podr[PORT2] &= ~(1 << 5)
    gpio.pdr[PORT2] |= 1 << 5
    rx = bytearray()
    for byte in tx:
        mem.write_u8(_SCI1_TDR, byte)
        rx.append(mem.read_u8(_SCI1_RDR))
    gpio.podr[PORT2] |= 1 << 5
    return bytes(rx)


class Ambe2400Tests(unittest.TestCase):
    def test_unpack_id50_frame_omits_unused_bit24(self) -> None:
        # Word 0 voiced vowel frame f13 from ID-50 J1.05 ROM (0xFFFAC92A + 13*6).
        bits = unpack_id50_frame(bytes.fromhex("5397329f2f8e"))
        self.assertEqual(len(bits), AMBE_DATA_BITS)
        self.assertEqual(bits[24], 0)
        b0 = (
            (bits[0] << 6) | (bits[1] << 5) | (bits[2] << 4)
            | (bits[3] << 3) | (bits[4] << 2) | (bits[5] << 1) | bits[48]
        )
        b1 = (bits[38] << 3) | (bits[39] << 2) | (bits[40] << 1) | bits[41]
        b2 = (
            (bits[6] << 5) | (bits[7] << 4) | (bits[8] << 3)
            | (bits[9] << 2) | (bits[42] << 1) | bits[43]
        )
        self.assertEqual(b0, 40)
        self.assertEqual(b1, 15)  # all 4 bands voiced
        self.assertEqual(b2, 56)

        # Trailing silence frame f32 (0x455952c6303e): u0=0x455, b1=0.
        sil = unpack_id50_frame(bytes.fromhex("455952c6303e"))
        sil_b1 = (sil[38] << 3) | (sil[39] << 2) | (sil[40] << 1) | sil[41]
        self.assertEqual(sil_b1, 0)

        with self.assertRaises(ValueError):
            unpack_id50_frame(b"\x00" * 5)

    def test_id50_keeps_accumulated_phase_without_changing_upstream_defaults(self) -> None:
        payload = bytes.fromhex("5397329f2f8e")
        decoder = Ambe2400Decoder()
        default = pymbelib.Ambe2400Decoder()
        for _ in range(2):
            decoder.decode_frame(payload)
            default.decode_data(unpack_id50_frame(payload))
            state = decoder._py.prev_mp_enhanced
            self.assertEqual(state.PHIl[1], state.PSIl[1])
            other = default.prev_mp_enhanced
            self.assertNotEqual(other.PHIl[1], other.PSIl[1])
            decoder.reset()
            default.reset()

    def test_max_harmonics_boundary_does_not_overflow(self) -> None:
        # Regression: prev_mp.L == 56 (b0 == 120) must not overflow log2Ml[intk + 1].
        dec = Ambe2400Decoder()
        self.assertEqual(len(dec.decode_frame(bytes.fromhex("f00000000000"))), AMBE_SAMPLES_PER_FRAME)
        self.assertEqual(len(dec.decode_frame(bytes.fromhex("5397329f2f8e"))), AMBE_SAMPLES_PER_FRAME)
        self.assertEqual(dec.frames_decoded, 2)

    def test_pymbelib_dsp_and_audio_sink_integration(self) -> None:
        dec = Ambe2400Decoder()
        self.assertTrue(dec.available)
        self.assertEqual(dec.backend, "pymbelib")

        mem = MemoryBus(b"")
        gpio = GpioController()
        gpio.install(mem)
        icu = Icu()
        audio = AudioSink(mem)
        dsp = DspProtocol(ambe=dec)
        dsp.install(mem, gpio, icu)
        dsp.attach_audio(audio)

        # Drain 23-byte boot version frame so DSP becomes ready.
        _sci1_exchange(mem, gpio, b"\xff" * 23)
        self.assertTrue(dsp.diagnostics()["ready"])

        # Send first 0x12 speech frame (20 ms = 160 samples @ 8 kHz) and
        # drain the busy status frame (0x04 0x02 0x00 0x40 0xFF).
        frame_payload = bytes.fromhex("5397329f2f8e")
        packet = bytes((8, 0x12)) + frame_payload + b"\xff"
        _sci1_exchange(mem, gpio, packet)
        self.assertEqual(_sci1_exchange(mem, gpio, b"\xff" * 5), bytes.fromhex("04020040ff"))

        # Send second 0x12 frame (40 ms total = 320 samples @ 8 kHz).
        _sci1_exchange(mem, gpio, packet)

        diag = dsp.diagnostics()
        self.assertEqual(diag["ambe_decoder"], "pymbelib")
        self.assertEqual(diag["speech_frames"], 2)
        self.assertEqual(diag["speech_words"], 1)
        self.assertEqual(diag["ambe_frames_decoded"], 2)
        self.assertTrue(diag["speech_playing"])

        # Advance 20 ms: speech still playing, 160 stereo samples mixed out.
        dsp.tick(AMBE_FRAME_MS)
        audio.tick(AMBE_FRAME_MS)
        self.assertTrue(dsp.diagnostics()["speech_playing"])
        pcm = audio.take()
        self.assertEqual(len(pcm), AMBE_SAMPLES_PER_FRAME * 4)
        samples = struct.unpack(f"<{AMBE_SAMPLES_PER_FRAME * 2}h", pcm)
        self.assertGreater(max(abs(s) for s in samples), 100)
        self.assertEqual(audio.dsp_frames_consumed, AMBE_SAMPLES_PER_FRAME)
        self.assertEqual(audio.frames_consumed, 0)

        # Advance remaining 20 ms: word finishes and queues idle 0x02 status.
        dsp.tick(AMBE_FRAME_MS)
        audio.tick(AMBE_FRAME_MS)
        self.assertFalse(dsp.diagnostics()["speech_playing"])
        self.assertEqual(gpio.read_pin(PORT3, 4), 1)
        self.assertEqual(_sci1_exchange(mem, gpio, b"\xff" * 5), bytes.fromhex("04020000ff"))
        self.assertEqual(audio.dsp_frames_consumed, 2 * AMBE_SAMPLES_PER_FRAME)
        self.assertEqual(len(audio.take()), AMBE_SAMPLES_PER_FRAME * 4)


if __name__ == "__main__":
    unittest.main()
