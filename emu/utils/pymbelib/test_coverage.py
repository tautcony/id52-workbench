"""Comprehensive edge-case, API, and branch-coverage tests for pymbelib."""

from __future__ import annotations

import random
import unittest

from pymbelib import (
    Ambe2400Decoder,
    Ambe2450Decoder,
    FrameStatus,
    Imbe7100x4400Decoder,
    Imbe7200x4400Decoder,
    MbeParms,
    check_golay_block,
    convert_imbe7100_to_7200,
    decode_ambe2400_parms,
    decode_ambe2450_parms,
    decode_imbe4400_parms,
    decode_tone_info,
    golay2312,
    golay2312_encode,
    golay2412_encode,
    hamming1511,
    hamming1511_encode,
    imbe7100x4400_hamming1511,
    imbe7100x4400_hamming1511_encode,
    init_mbe_parms,
    pack_ambe3600x2400_frame,
    pack_ambe3600x2450_frame,
    pack_imbe7100x4400_frame,
    pack_imbe7200x4400_frame,
    process_ambe2400_data,
    process_ambe3600x2400_frame,
    process_ambe3600x2450_frame,
    process_imbe4400_data,
    process_imbe7100x4400_frame,
    process_imbe7200x4400_frame,
    synthesize_speech,
    synthesize_speech_f,
    unpack_dstar_bytes,
)
from pymbelib.imbe7100x4400 import process_imbe7100_data


def _make_ambe2400_b0(val: int) -> list[int]:
    d = [0] * 49
    for idx, shift in zip((0, 1, 2, 3, 4, 5, 48), range(6, -1, -1), strict=False):
        d[idx] = (val >> shift) & 1
    return d


def _make_ambe2450_b0(val: int) -> list[int]:
    d = [0] * 49
    for idx, shift in zip((0, 1, 2, 3, 37, 38, 39), range(6, -1, -1), strict=False):
        d[idx] = (val >> shift) & 1
    return d


def _make_imbe7200_b0(val: int) -> list[int]:
    d = [0] * 88
    for idx, shift in zip((0, 1, 2, 3, 4, 5, 85, 86), range(7, -1, -1), strict=False):
        d[idx] = (val >> shift) & 1
    return d


class TestUnifiedDecoderApi(unittest.TestCase):
    def test_all_decoders_expose_and_execute_unified_api(self) -> None:
        rng = random.Random(2026)
        specs = (
            (Ambe2400Decoder, pack_ambe3600x2400_frame, 49, (0, 1, 2, 3, 4, 5, 48), 119),
            (Ambe2450Decoder, pack_ambe3600x2450_frame, 49, (0, 1, 2, 3, 37, 38, 39), 119),
            (Imbe7200x4400Decoder, pack_imbe7200x4400_frame, 88, (0, 1, 2, 3, 4, 5, 85, 86), 207),
            (Imbe7100x4400Decoder, pack_imbe7100x4400_frame, 88, (1, 2, 3, 4, 5, 6, 86, 87), 207),
        )
        for cls, packer, nbits, b0_idx, b0_max in specs:
            with self.subTest(decoder=cls.__name__):
                dec = cls(seed=11)
                d = [rng.randint(0, 1) for _ in range(nbits)]
                b0 = rng.randint(0, b0_max)
                for idx, shift in zip(b0_idx, range(len(b0_idx) - 1, -1, -1), strict=False):
                    d[idx] = (b0 >> shift) & 1
                d_orig = list(d)

                res_data = dec.decode_data(d)
                res_data_f = dec.decode_data_f(d)
                self.assertEqual(d, d_orig)
                self.assertEqual(len(res_data.samples), 160)
                self.assertEqual(len(res_data_f.samples), 160)

                fr = packer(d)
                fr_orig = [list(r) for r in fr]
                res_fr = dec.decode_frame(fr)
                res_fr_f = dec.decode_frame_f(fr)
                self.assertEqual(fr, fr_orig)  # non-destructive
                self.assertEqual(len(res_fr.samples), 160)
                self.assertEqual(len(res_fr_f.samples), 160)
                self.assertEqual(res_fr.c0_errors, 0)
                self.assertEqual(res_fr.total_errors, 0)
                dec.reset()


class TestValidationAndErrorPaths(unittest.TestCase):
    def test_ecc_input_validation(self) -> None:
        self.assertEqual(check_golay_block(0), 0)
        with self.assertRaises(ValueError):
            golay2312([0] * 10)
        with self.assertRaises(ValueError):
            golay2312_encode([0] * 5)
        with self.assertRaises(ValueError):
            golay2412_encode([0] * 5)
        with self.assertRaises(ValueError):
            hamming1511([0] * 8)
        with self.assertRaises(ValueError):
            hamming1511_encode([0] * 8)
        with self.assertRaises(ValueError):
            imbe7100x4400_hamming1511([0] * 8)
        with self.assertRaises(ValueError):
            imbe7100x4400_hamming1511_encode([0] * 8)

    def test_codec_input_validation(self) -> None:
        cur, prev, _ = MbeParms(), MbeParms(), MbeParms()
        with self.assertRaises(ValueError):
            unpack_dstar_bytes(b"\x00" * 5)
        with self.assertRaises(ValueError):
            pack_ambe3600x2400_frame([0] * 10)
        with self.assertRaises(ValueError):
            pack_imbe7200x4400_frame([0] * 10)
        with self.assertRaises(ValueError):
            pack_imbe7100x4400_frame([0] * 10)
        with self.assertRaises(ValueError):
            convert_imbe7100_to_7200([0] * 10)
        with self.assertRaises(ValueError):
            decode_ambe2400_parms([0] * 10, cur, prev)
        with self.assertRaises(ValueError):
            decode_ambe2450_parms([0] * 10, cur, prev)
        with self.assertRaises(ValueError):
            decode_imbe4400_parms([0] * 10, cur, prev)


class TestToneAndFrameHelpers(unittest.TestCase):
    def test_ambe2400_dual_and_invalid_tone(self) -> None:
        # Tone frame with def_idx=0 -> T7=1,T6=0,T5=0 (128) => dual tone
        d_dual = _make_ambe2400_b0(126)
        tone_dual = decode_tone_info(d_dual)
        self.assertEqual(tone_dual.kind, "dual")
        self.assertEqual(tone_dual.index, 128)

        # Tone frame with def_idx=1 -> T7=0,T6=0,T5=0 (0 < 5) => invalid tone
        d_inv = _make_ambe2400_b0(126)
        d_inv[8] = 1
        tone_inv = decode_tone_info(d_inv)
        self.assertEqual(tone_inv.kind, "invalid")

        cur, prev, prev_e = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur, prev, prev_e)
        status = decode_ambe2400_parms(d_inv, cur, prev)
        self.assertEqual(status, FrameStatus.TONE)
        self.assertEqual(cur.L, 14)
        self.assertTrue(all(cur.Vl[l] == 0 for l in range(1, 15)))

    def test_ambe2400_large_and_small_L_branches(self) -> None:
        cur, prev, prev_e = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur, prev, prev_e)

        # Small b0 (L < 24 -> ji < 6)
        d_small = _make_ambe2400_b0(10)
        self.assertEqual(decode_ambe2400_parms(d_small, cur, prev), FrameStatus.VOICE)

        # Large b0 (L == 56 -> ji >= 6)
        d_large = _make_ambe2400_b0(118)
        self.assertEqual(decode_ambe2400_parms(d_large, cur, prev), FrameStatus.VOICE)
        self.assertEqual(cur.L, 56)

    def test_ambe2450_voice_and_wrappers(self) -> None:
        rng = random.Random(314)
        d = [rng.randint(0, 1) for _ in range(49)]
        d[0] = 0
        fr = pack_ambe3600x2450_frame(d)

        cur, prev, prev_e = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur, prev, prev_e)
        pcm, out_d, e0, e2, status = process_ambe3600x2450_frame(fr, cur, prev, prev_e)
        self.assertEqual(len(pcm), 160)
        self.assertEqual(out_d, d)
        self.assertEqual((e0, e2, status), (0, 0, ""))

        # Exercise AMBE-2400 direct wrappers
        fr24 = pack_ambe3600x2400_frame(d)
        init_mbe_parms(cur, prev, prev_e)
        pcm24, _ = process_ambe2400_data(d, cur, prev, prev_e)
        self.assertEqual(len(pcm24), 160)
        pcm24f, _, _, _, _ = process_ambe3600x2400_frame(fr24, cur, prev, prev_e)
        self.assertEqual(len(pcm24f), 160)

    def test_imbe_wrappers_and_repeat_mute(self) -> None:
        rng = random.Random(2718)
        d = [rng.randint(0, 1) for _ in range(88)]
        d[0] = 0
        cur, prev, prev_e = MbeParms(), MbeParms(), MbeParms()
        init_mbe_parms(cur, prev, prev_e)

        pcm, _ = process_imbe4400_data(d, cur, prev, prev_e)
        self.assertEqual(len(pcm), 160)

        fr72 = pack_imbe7200x4400_frame(d)
        pcm72, _, _, _, _ = process_imbe7200x4400_frame(fr72, cur, prev, prev_e)
        self.assertEqual(len(pcm72), 160)

        d71 = list(d)
        d71[1] = 0
        fr71 = pack_imbe7100x4400_frame(d71)
        pcm71, _, _, _, _ = process_imbe7100x4400_frame(fr71, cur, prev, prev_e)
        self.assertEqual(len(pcm71), 160)
        pcm71d, _ = process_imbe7100_data(d71, cur, prev, prev_e)
        self.assertEqual(len(pcm71d), 160)

        # 4 consecutive invalid frames trigger repeat -> mute
        dec = Imbe7200x4400Decoder(seed=1)
        bad = _make_imbe7200_b0(216)
        for _ in range(3):
            _, s = dec.decode_data(bad)
            self.assertEqual(s, "R")
        pcm_mute, s = dec.decode_data(bad)
        self.assertEqual(s, "RM")
        self.assertEqual(pcm_mute, [0] * 160)


class TestMbeSynthesisPaths(unittest.TestCase):
    def test_voiced_unvoiced_transitions_and_uvquality(self) -> None:
        rng = random.Random(99)
        for uvquality in (1, 3, 5):
            cur, prev, prev_e = MbeParms(), MbeParms(), MbeParms()
            init_mbe_parms(cur, prev, prev_e)

            # Frame 1: voiced
            cur.w0 = 0.22
            cur.L = 14
            for l in range(1, 15):
                cur.Vl[l] = 1
                cur.Ml[l] = 200.0 / (l + 1)
            pcm_i = synthesize_speech(cur, prev_e, uvquality=uvquality, rng=rng)
            self.assertEqual(len(pcm_i), 160)

            # Frame 2: mixed voiced/unvoiced transitioning from prev_e
            prev_e.copy_from(cur)
            cur.L = 20
            cur.w0 = 0.15
            for l in range(1, 21):
                cur.Vl[l] = 1 if l % 2 == 0 else 0
                cur.Ml[l] = 150.0 / (l + 1)
            pcm_f = synthesize_speech_f(cur, prev_e, uvquality=uvquality, rng=rng)
            self.assertEqual(len(pcm_f), 160)

            # Frame 3: fully unvoiced
            prev_e.copy_from(cur)
            for l in range(1, 21):
                cur.Vl[l] = 0
            pcm_uv = synthesize_speech_f(cur, prev_e, uvquality=uvquality, rng=rng)
            self.assertEqual(len(pcm_uv), 160)

            # Frame 4: high-pitch w0 >= 0.314159 (unvoiced branch / pitch check)
            prev_e.copy_from(cur)
            cur.L = 9
            cur.w0 = 0.34
            for l in range(1, 10):
                cur.Vl[l] = 1 if l < 5 else 0
                cur.Ml[l] = 100.0
            pcm_hp = synthesize_speech_f(cur, prev_e, uvquality=uvquality, rng=rng)
            self.assertEqual(len(pcm_hp), 160)


if __name__ == "__main__":
    unittest.main()
