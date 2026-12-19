"""Unit tests for AMBE-2450, IMBE-7200x4400, IMBE-7100x4400, and Hamming(15,11)."""

from __future__ import annotations

import random
import unittest

from pymbelib import (
    Ambe2450Decoder,
    Imbe7100x4400Decoder,
    Imbe7200x4400Decoder,
    MbeParms,
    convert_imbe7100_to_7200,
    decode_ambe2450_parms,
    decode_imbe4400_parms,
    demodulate_ambe3600x2450_data,
    demodulate_imbe7100x4400_data,
    demodulate_imbe7200x4400_data,
    ecc_ambe3600x2450_c0,
    ecc_ambe3600x2450_data,
    ecc_imbe7100x4400_c0,
    ecc_imbe7100x4400_data,
    ecc_imbe7200x4400_c0,
    ecc_imbe7200x4400_data,
    hamming1511,
    hamming1511_encode,
    imbe7100x4400_hamming1511,
    imbe7100x4400_hamming1511_encode,
    init_mbe_parms,
    pack_ambe3600x2450_frame,
    pack_imbe7100x4400_frame,
    pack_imbe7200x4400_frame,
)


class TestHamming1511(unittest.TestCase):
    def test_hamming1511_roundtrip_and_error_detection(self) -> None:
        rng = random.Random(101)
        for encode_fn, decode_fn in (
            (hamming1511_encode, hamming1511),
            (imbe7100x4400_hamming1511_encode, imbe7100x4400_hamming1511),
        ):
            for _ in range(30):
                data = [rng.randint(0, 1) for _ in range(11)]
                cw = encode_fn(data)
                out, errs = decode_fn(cw)
                self.assertEqual(errs, 0)
                self.assertEqual([out[i] for i in range(14, 3, -1)], data)

                # Any single-bit flip must be detected (errs == 1)
                for bit_pos in range(15):
                    corrupted = list(cw)
                    corrupted[bit_pos] ^= 1
                    _, errs = decode_fn(corrupted)
                    self.assertEqual(errs, 1)


class TestAmbe2450Codec(unittest.TestCase):
    def test_pack_unpack_with_errors(self) -> None:
        rng = random.Random(2450)
        ambe_d = [rng.randint(0, 1) for _ in range(49)]
        ambe_d[0] = 0  # b0 < 64 (voice)

        fr = pack_ambe3600x2450_frame(ambe_d)
        fr[0][22] ^= 1
        fr[1][21] ^= 1
        fr[1][15] ^= 1

        e0 = ecc_ambe3600x2450_c0(fr)
        demodulate_ambe3600x2450_data(fr)
        recovered, e1 = ecc_ambe3600x2450_data(fr)
        self.assertEqual(e0, 1)
        self.assertEqual(e1, 2)
        self.assertEqual(recovered, ambe_d)

    def test_special_frames_erasure_silence_tone(self) -> None:
        def make_b0(val: int) -> list[int]:
            d = [0] * 49
            d[0] = (val >> 6) & 1
            d[1] = (val >> 5) & 1
            d[2] = (val >> 4) & 1
            d[3] = (val >> 3) & 1
            d[37] = (val >> 2) & 1
            d[38] = (val >> 1) & 1
            d[39] = val & 1
            return d

        dec = Ambe2450Decoder(seed=1)

        # Erasure (120..123)
        pcm, err_str = dec.decode_ambe_d(make_b0(121))
        self.assertEqual(err_str, "E")
        self.assertEqual(pcm, [0] * 160)

        # Tone (126..127)
        pcm, err_str = dec.decode_ambe_d(make_b0(126))
        self.assertEqual(err_str, "T")
        self.assertEqual(pcm, [0] * 160)

        # Silence (124..125)
        cur_mp, prev_mp, prev_enh = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur_mp, prev_mp, prev_enh)
        ret = decode_ambe2450_parms(make_b0(124), cur_mp, prev_mp)
        self.assertEqual(ret, 0)
        self.assertEqual(cur_mp.L, 14)
        self.assertTrue(all(cur_mp.Vl[l] == 0 for l in range(1, 15)))


class TestImbe7200x4400Codec(unittest.TestCase):
    def test_pack_unpack_with_errors_and_decode(self) -> None:
        rng = random.Random(7200)
        imbe_d = [rng.randint(0, 1) for _ in range(88)]
        imbe_d[0] = 0  # b0 <= 127 -> valid voice

        fr = pack_imbe7200x4400_frame(imbe_d)
        # Inject 1 bit error in C0, 2 in C1 (Golay)
        fr[0][22] ^= 1
        fr[1][21] ^= 1
        fr[1][12] ^= 1

        e0 = ecc_imbe7200x4400_c0(fr)
        demodulate_imbe7200x4400_data(fr)
        recovered, e_data = ecc_imbe7200x4400_data(fr)
        self.assertEqual(e0, 1)
        self.assertEqual(e_data, 2)
        self.assertEqual(recovered, imbe_d)

        dec = Imbe7200x4400Decoder(seed=42)
        pcm, d_out, errs, errs2, err_str = dec.decode_frame(pack_imbe7200x4400_frame(imbe_d))
        self.assertEqual(len(pcm), 160)
        self.assertEqual(d_out, imbe_d)
        self.assertEqual(errs, 0)
        self.assertEqual(errs2, 0)
        self.assertEqual(err_str, "")

    def test_invalid_b0_triggers_repeat(self) -> None:
        imbe_d = [0] * 88
        # b0 = 216 (silence/invalid) -> 11011000
        imbe_d[0], imbe_d[1], imbe_d[2], imbe_d[3], imbe_d[4], imbe_d[5], imbe_d[85], imbe_d[86] = (
            1, 1, 0, 1, 1, 0, 0, 0
        )
        cur_mp, prev_mp, prev_enh = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur_mp, prev_mp, prev_enh)
        self.assertEqual(decode_imbe4400_parms(imbe_d, cur_mp, prev_mp), 1)

        dec = Imbe7200x4400Decoder(seed=1)
        _, err_str = dec.decode_imbe_d(imbe_d)
        self.assertEqual(err_str, "R")


class TestImbe7100x4400Codec(unittest.TestCase):
    def test_pack_unpack_and_decode(self) -> None:
        rng = random.Random(7100)
        imbe_d = [rng.randint(0, 1) for _ in range(88)]
        imbe_d[1] = 0  # b0 <= 127 -> valid voice

        fr = pack_imbe7100x4400_frame(imbe_d)
        # Inject 1 bit error in C0 and 1 in C1 (Golay)
        fr[0][15] ^= 1
        fr[1][20] ^= 1

        e0 = ecc_imbe7100x4400_c0(fr)
        demodulate_imbe7100x4400_data(fr)
        recovered, e_data = ecc_imbe7100x4400_data(fr)
        self.assertEqual(e0, 1)
        self.assertEqual(e_data, 1)
        self.assertEqual(recovered, imbe_d)

        dec = Imbe7100x4400Decoder(seed=7)
        pcm, converted_d, errs, errs2, err_str = dec.decode_frame(pack_imbe7100x4400_frame(imbe_d))
        self.assertEqual(len(pcm), 160)
        self.assertEqual(len(converted_d), 88)
        self.assertEqual(errs, 0)
        self.assertEqual(errs2, 0)
        self.assertEqual(err_str, "")

        expected_converted = list(imbe_d)
        convert_imbe7100_to_7200(expected_converted)
        self.assertEqual(converted_d, expected_converted)

    def test_prev_L56_clamp_and_imbe_copy_zero(self) -> None:
        from pymbelib.ambe2400 import decode_ambe2400_parms
        from pymbelib.common import interpolate_prev_log2_ml

        # IMBE-7200/7100 must NOT overwrite prev_mp.log2Ml[0] (matches C imbe7200x4400.c)
        cur_mp, prev_mp, prev_enh = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur_mp, prev_mp, prev_enh)
        prev_mp.L = 56
        prev_mp.log2Ml[0] = 0.0
        prev_mp.log2Ml[1] = 3.5
        for l in range(2, 57):
            prev_mp.log2Ml[l] = 0.5
        cur_mp.L = 56
        interp, _ = interpolate_prev_log2_ml(cur_mp, prev_mp, copy_zero=False)
        self.assertEqual(prev_mp.log2Ml[0], 0.0)
        self.assertEqual(len(interp), 57)

        # Ensure decode_ambe2400_parms / decode_ambe2450_parms / decode_imbe4400_parms
        # do not raise IndexError when prev_mp.L == 56 and cur_mp.L is near/at max.
        for decode_fn, nbits in (
            (decode_ambe2400_parms, 49),
            (decode_ambe2450_parms, 49),
            (decode_imbe4400_parms, 88),
        ):
            cur_mp, prev_mp, prev_enh = MbeParms(), MbeParms(), MbeParms()
            init_mbe_parms(cur_mp, prev_mp, prev_enh)
            prev_mp.L = 56
            for l in range(1, 57):
                prev_mp.log2Ml[l] = 0.5
                prev_mp.Ml[l] = 2.0 ** 0.5
            bits = [0] * nbits
            if nbits == 88:
                # b0 = 197 -> L = 54
                bits[0], bits[1], bits[5], bits[86] = 1, 1, 1, 1
            else:
                # b0 = 119 -> max L
                last_idx = 48 if decode_fn is decode_ambe2400_parms else 39
                bits[0], bits[1], bits[2], bits[4], bits[5], bits[last_idx] = 1, 1, 1, 1, 1, 1
            decode_fn(bits, cur_mp, prev_mp)


if __name__ == "__main__":
    unittest.main()
