"""Unit tests for pyambe2400 (AMBE-2400 / AMBE-3600x2400 codec)."""

from __future__ import annotations

import math
import random
import unittest

from pyambe2400 import (
    Ambe2400Decoder,
    MbeParms,
    decode_ambe2400_parms,
    decode_tone_info,
    demodulate_ambe3600x2400_data,
    ecc_ambe3600x2400_c0,
    ecc_ambe3600x2400_data,
    float_to_short,
    golay2312,
    golay2312_encode,
    init_mbe_parms,
    pack_ambe3600x2400_frame,
    pack_dstar_bytes,
    spectral_amp_enhance,
    synthesize_silence,
    synthesize_silence_f,
    unpack_dstar_bytes,
)


class TestMbeBasics(unittest.TestCase):
    def test_synthesize_silence_f(self) -> None:
        buf = synthesize_silence_f()
        self.assertEqual(len(buf), 160)
        self.assertTrue(all(x == 0.0 for x in buf))

    def test_synthesize_silence(self) -> None:
        buf = synthesize_silence()
        self.assertEqual(len(buf), 160)
        self.assertTrue(all(x == 0 for x in buf))

    def test_float_to_short_matches_mbelib_gtest(self) -> None:
        float_buf = [0.0] * 160
        float_buf[0:5] = [1.23, -1.12, 4680.412, 4800.12, -4700.74]
        expected = [0] * 160
        expected[0:5] = [8, -7, 32760, 32760, -32760]
        self.assertEqual(float_to_short(float_buf), expected)


class TestGolay2312(unittest.TestCase):
    def test_encode_decode_with_up_to_3_bit_errors(self) -> None:
        rng = random.Random(42)
        for _ in range(50):
            data = [rng.randint(0, 1) for _ in range(12)]
            codeword = golay2312_encode(data)

            # 0 errors
            out, errs = golay2312(codeword)
            self.assertEqual(errs, 0)
            self.assertEqual([out[i] for i in range(22, 10, -1)], data)

            # 1..3 random bit flips anywhere in the 23-bit codeword
            for n_err in (1, 2, 3):
                corrupted = list(codeword)
                positions = rng.sample(range(23), n_err)
                for p in positions:
                    corrupted[p] ^= 1
                out, errs = golay2312(corrupted)
                self.assertEqual([out[i] for i in range(22, 10, -1)], data)
                expected_data_errs = sum(1 for p in positions if p >= 11)
                self.assertEqual(errs, expected_data_errs)


class TestAmbe2400Codec(unittest.TestCase):
    def test_pack_unpack_frame_roundtrip_with_errors(self) -> None:
        rng = random.Random(123)
        ambe_d = [rng.randint(0, 1) for _ in range(49)]
        # Ensure not a tone frame (b0 & 0x7E != 0x7E)
        ambe_d[0] = 0

        fr = pack_ambe3600x2400_frame(ambe_d)
        # Inject 2 bit errors into C0 data bits and 2 into C1 data bits
        fr[0][23] ^= 1
        fr[0][15] ^= 1
        fr[1][22] ^= 1
        fr[1][12] ^= 1

        c0_errs = ecc_ambe3600x2400_c0(fr)
        demodulate_ambe3600x2400_data(fr)
        recovered_d, c1_errs = ecc_ambe3600x2400_data(fr)

        self.assertEqual(c0_errs, 2)
        self.assertEqual(c1_errs, 2)
        self.assertEqual(recovered_d, ambe_d)

    def test_dstar_bytes_roundtrip(self) -> None:
        rng = random.Random(7)
        ambe_d = [rng.randint(0, 1) for _ in range(49)]
        ambe_d[0] = 0
        fr = pack_ambe3600x2400_frame(ambe_d)
        raw = pack_dstar_bytes(fr)
        self.assertEqual(len(raw), 9)
        fr2 = unpack_dstar_bytes(raw)
        self.assertEqual(fr2, fr)

        dec = Ambe2400Decoder(seed=99)
        pcm, decoded_d, errs, errs2, err_str = dec.decode_dstar_bytes(raw)
        self.assertEqual(len(pcm), 160)
        self.assertEqual(decoded_d, ambe_d)
        self.assertEqual(errs, 0)
        self.assertEqual(errs2, 0)
        self.assertEqual(err_str, "")

    def test_tone_frame_detection(self) -> None:
        # Tone frame example from ambe3600x2400.c comment:
        # exm 1111110101001110100000001000000000000000001100000 : t=0111100 (60)
        exm = "1111110101001110100000001000000000000000001100000"
        ambe_d = [int(c) for c in exm]
        tone = decode_tone_info(ambe_d)
        self.assertEqual(tone.index, 0b0111100)
        self.assertEqual(tone.kind, "single")
        self.assertAlmostEqual(tone.frequency_hz or 0.0, 60 * 31.25)

        cur_mp, prev_mp, prev_enh = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur_mp, prev_mp, prev_enh)
        ret = decode_ambe2400_parms(ambe_d, cur_mp, prev_mp)
        self.assertEqual(ret, 3)

        dec = Ambe2400Decoder(seed=1)
        pcm, err_str = dec.decode_ambe_d(ambe_d)
        self.assertEqual(err_str, "T")
        self.assertEqual(pcm, [0] * 160)

    def test_error_repeat_and_mute(self) -> None:
        rng = random.Random(5)
        ambe_d = [rng.randint(0, 1) for _ in range(49)]
        ambe_d[0] = 0
        dec = Ambe2400Decoder(seed=1)

        # First valid frame
        pcm, err_str = dec.decode_ambe_d(ambe_d, errs=0, errs2=0)
        self.assertEqual(err_str, "")
        self.assertEqual(len(pcm), 160)

        # 3 consecutive high-error frames -> repeat ('R')
        for _ in range(3):
            _, err_str = dec.decode_ambe_d(ambe_d, errs=2, errs2=4)
            self.assertEqual(err_str, "====R")

        # 4th consecutive high-error frame -> mute ('RM') and silence
        pcm, err_str = dec.decode_ambe_d(ambe_d, errs=2, errs2=4)
        self.assertEqual(err_str, "====RM")
        self.assertEqual(pcm, [0] * 160)

    def test_spectral_amp_enhance_preserves_energy(self) -> None:
        cur_mp, prev_mp, prev_enh = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur_mp, prev_mp, prev_enh)
        ambe_d = [0] * 49
        ambe_d[1] = 1
        ambe_d[6] = 1
        ambe_d[38] = 1
        ambe_d[39] = 1
        ambe_d[40] = 1
        ambe_d[41] = 1
        decode_ambe2400_parms(ambe_d, cur_mp, prev_mp)
        energy_before = sum(cur_mp.Ml[l] ** 2 for l in range(1, cur_mp.L + 1))
        spectral_amp_enhance(cur_mp)
        energy_after = sum(cur_mp.Ml[l] ** 2 for l in range(1, cur_mp.L + 1))
        self.assertAlmostEqual(energy_before, energy_after, places=4)


if __name__ == "__main__":
    unittest.main()
