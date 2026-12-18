"""Tests for ID-50 AMBE-2400 frame unpacking, libmbe ctypes bridge, and AudioSink mixing."""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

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

_STUB_MBELIB_C = r"""
#include <stdint.h>

typedef struct {
    float w0;
    int L;
    int K;
    int Vl[57];
    float Ml[57];
    float log2Ml[57];
    float PHIl[57];
    float PSIl[57];
    float gamma;
    int un;
    int repeat;
} mbe_parms;

void mbe_initMbeParms(mbe_parms *cur_mp, mbe_parms *prev_mp, mbe_parms *prev_mp_enhanced) {
    prev_mp->w0 = 0.09378f;
    prev_mp->L = 30;
    prev_mp->K = 10;
    prev_mp->gamma = 0.0f;
    prev_mp->repeat = 0;
    *cur_mp = *prev_mp;
    *prev_mp_enhanced = *prev_mp;
}

void mbe_processAmbe2400Data(
    short *aout_buf,
    int *errs,
    int *errs2,
    char *err_str,
    char ambe_d[49],
    mbe_parms *cur_mp,
    mbe_parms *prev_mp,
    mbe_parms *prev_mp_enhanced,
    int uvquality
) {
    int b0 = (ambe_d[0] << 6) | (ambe_d[1] << 5) | (ambe_d[2] << 4)
           | (ambe_d[3] << 3) | (ambe_d[4] << 2) | (ambe_d[5] << 1) | ambe_d[48];
    int b1 = (ambe_d[38] << 3) | (ambe_d[39] << 2) | (ambe_d[40] << 1) | ambe_d[41];
    short marker = (short)((b0 << 4) | b1);
    *errs = 0;
    *errs2 = 0;
    err_str[0] = '\0';
    cur_mp->L = prev_mp->L;
    prev_mp_enhanced->L = cur_mp->L;
    for (int i = 0; i < 160; i++) {
        aout_buf[i] = (short)((i & 1) ? -marker : marker);
    }
    (void)uvquality;
}
"""


def _compile_stub_lib(tmp_dir: Path) -> Path:
    cc = shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
    if cc is None:
        raise unittest.SkipTest("缺少 C 编译器，跳过 libmbe ctypes ABI 测试")
    src = tmp_dir / "stub_mbe.c"
    lib = tmp_dir / "libmbe_stub.dylib"
    src.write_text(_STUB_MBELIB_C, encoding="utf-8")
    subprocess.run(
        [cc, "-shared", "-fPIC", "-O2", str(src), "-o", str(lib)],
        check=True,
        capture_output=True,
    )
    return lib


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

    def test_default_pyambe2400_backend_and_dsp_integration(self) -> None:
        dec = Ambe2400Decoder(backend="pyambe2400")
        self.assertTrue(dec.available)
        self.assertEqual(dec.backend, "pyambe2400")
        self.assertIsNone(dec.library_path)

        mem = MemoryBus(b"")
        gpio = GpioController()
        gpio.install(mem)
        icu = Icu()
        audio = AudioSink(mem)
        dsp = DspProtocol(ambe=dec)
        dsp.install(mem, gpio, icu)
        dsp.attach_audio(audio)

        _sci1_exchange(mem, gpio, b"\xff" * 23)
        frame_payload = bytes.fromhex("5397329f2f8e")
        packet = bytes((8, 0x12)) + frame_payload + b"\xff"
        _sci1_exchange(mem, gpio, packet)
        self.assertEqual(_sci1_exchange(mem, gpio, b"\xff" * 5), bytes.fromhex("04020040ff"))

        diag = dsp.diagnostics()
        self.assertEqual(diag["ambe_decoder"], "pyambe2400")
        self.assertEqual(diag["ambe_frames_decoded"], 1)

        dsp.tick(AMBE_FRAME_MS)
        audio.tick(AMBE_FRAME_MS)
        pcm = audio.take()
        self.assertEqual(len(pcm), AMBE_SAMPLES_PER_FRAME * 4)
        samples = struct.unpack(f"<{AMBE_SAMPLES_PER_FRAME * 2}h", pcm)
        self.assertGreater(max(abs(s) for s in samples), 100)
        self.assertEqual(audio.dsp_frames_consumed, AMBE_SAMPLES_PER_FRAME)
        self.assertFalse(dsp.diagnostics()["speech_playing"])

        # Regression: prev_mp.L == 56 (b0 == 120) must not overflow log2Ml[intk + 1].
        max_l_frame = bytes.fromhex("f00000000000")
        py_edge = Ambe2400Decoder(backend="pyambe2400")
        self.assertEqual(len(py_edge.decode_frame(max_l_frame)), AMBE_SAMPLES_PER_FRAME)
        self.assertEqual(len(py_edge.decode_frame(frame_payload)), AMBE_SAMPLES_PER_FRAME)

        # Compare voiced frame output against host libmbe when installed.
        c_dec = Ambe2400Decoder(backend="mbelib")
        if c_dec.available:
            py_dec = Ambe2400Decoder(backend="pyambe2400")
            self.assertEqual(py_dec.decode_frame(frame_payload), c_dec.decode_frame(frame_payload))

    def test_missing_library_degrades_gracefully(self) -> None:
        dec = Ambe2400Decoder(library_path="/nonexistent/libmbe.dylib")
        self.assertFalse(dec.available)
        self.assertIsNone(dec.backend)
        self.assertIsNone(dec.library_path)
        self.assertEqual(dec.decode_frame(bytes.fromhex("5397329f2f8e")), ())
        self.assertEqual(dec.frames_decoded, 0)

    def test_ctypes_abi_and_dsp_audio_sink_integration(self) -> None:
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            lib_path = _compile_stub_lib(Path(tmp))
            dec = Ambe2400Decoder(library_path=lib_path)
            self.assertTrue(dec.available)
            self.assertEqual(dec.backend, "mbelib")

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
            status_busy = _sci1_exchange(mem, gpio, b"\xff" * 5)
            self.assertEqual(status_busy, bytes.fromhex("04020040ff"))

            # Send second 0x12 frame (40 ms total = 320 samples @ 8 kHz).
            _sci1_exchange(mem, gpio, packet)

            diag = dsp.diagnostics()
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
            expected = (40 << 4) | 15
            self.assertEqual(struct.unpack_from("<hh", pcm, 0), (expected, expected))
            self.assertEqual(struct.unpack_from("<hh", pcm, 4), (-expected, -expected))
            self.assertEqual(audio.dsp_frames_consumed, AMBE_SAMPLES_PER_FRAME)
            self.assertEqual(audio.frames_consumed, 0)

            # Advance remaining 20 ms: word finishes and queues idle 0x02 status.
            dsp.tick(AMBE_FRAME_MS)
            audio.tick(AMBE_FRAME_MS)
            self.assertFalse(dsp.diagnostics()["speech_playing"])
            self.assertEqual(gpio.read_pin(PORT3, 4), 1)
            status_idle = _sci1_exchange(mem, gpio, b"\xff" * 5)
            self.assertEqual(status_idle, bytes.fromhex("04020000ff"))
            self.assertEqual(audio.dsp_frames_consumed, 2 * AMBE_SAMPLES_PER_FRAME)
            self.assertEqual(len(audio.take()), AMBE_SAMPLES_PER_FRAME * 4)


if __name__ == "__main__":
    unittest.main()
