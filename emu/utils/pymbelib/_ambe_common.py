"""Shared AMBE-3600x2400 / AMBE-3600x2450 channel framing, IDCT, and frame loop."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import math
import random

from .common import (
    DecodedDataFloat,
    DecodedFrame,
    DecodedFrameFloat,
    FrameStatus,
    build_idct_cos_table,
    extract_int_msb,
    interpolate_prev_log2_ml,
    xor_prng_rows,
)
from .ecc import golay2312, golay2312_encode, golay2412_encode
from .mbe import (
    MbeParms,
    float_to_short,
    init_mbe_parms,
    move_mbe_parms,
    spectral_amp_enhance,
    synthesize_silence_f,
    synthesize_speech_f,
    use_last_mbe_parms,
)

AMBE_DATA_BITS = 49
_AMBE_C1_ROWS = ((1, 23),)

# 8-point IDCT for Gm[2..8] (Gm[1] is always 0.0; ak = 2.0 for m >= 2).
IDCT8_COS: tuple[tuple[float, ...], ...] = build_idct_cos_table(8, start_k=2)

HALF_LOG2_L: tuple[float, ...] = tuple(
    0.0 if l == 0 else 0.5 * math.log2(l) for l in range(57)
)
RCONST = 1.0 / (2.0 * math.sqrt(2.0))


def ecc_ambe3600_c0(ambe_fr: list[list[int]]) -> int:
    """Apply Golay(23,12) error correction to C0 of an AMBE-3600 frame in-place."""
    out_bits, errs = golay2312(ambe_fr[0][1:24])
    ambe_fr[0][1:24] = out_bits
    return errs


def demodulate_ambe3600_data(ambe_fr: list[list[int]]) -> None:
    """Demodulate (or modulate, as XOR is involutive) C1 using the C0-seeded PRNG."""
    c0_data = extract_int_msb(reversed(ambe_fr[0][12:24]))
    xor_prng_rows(ambe_fr, c0_data, _AMBE_C1_ROWS)


def ecc_ambe3600_data(ambe_fr: list[list[int]]) -> tuple[list[int], int]:
    """Extract 49-bit `ambe_d` from `ambe_fr[4][24]`, applying Golay(23,12) to C1."""
    c0_bits = [b & 1 for b in reversed(ambe_fr[0][12:24])]
    gout, errs = golay2312(ambe_fr[1][:23])
    c1_bits = list(reversed(gout[11:23]))
    c2_bits = [b & 1 for b in reversed(ambe_fr[2][:11])]
    c3_bits = [b & 1 for b in reversed(ambe_fr[3][:14])]
    return [*c0_bits, *c1_bits, *c2_bits, *c3_bits], errs


def pack_ambe3600_frame(ambe_d: Sequence[int]) -> list[list[int]]:
    """Channel-encode 49-bit `ambe_d` into an AMBE-3600 `ambe_fr[4][24]` frame."""
    if len(ambe_d) != AMBE_DATA_BITS:
        raise ValueError(f"Expected {AMBE_DATA_BITS} bits in ambe_d, got {len(ambe_d)}")

    ambe_fr = [[0] * 24 for _ in range(4)]
    ambe_fr[0][:] = golay2412_encode(ambe_d[0:12])
    ambe_fr[1][:23] = golay2312_encode(ambe_d[12:24])
    demodulate_ambe3600_data(ambe_fr)
    ambe_fr[2][:11] = [b & 1 for b in reversed(ambe_d[24:35])]
    ambe_fr[3][:14] = [b & 1 for b in reversed(ambe_d[35:49])]
    return ambe_fr


def compute_ambe_spectral_residuals(
    g2_4: Sequence[float],
    g5_8: Sequence[float],
    hocs: tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...], tuple[float, ...]],
    lmprbl_row: tuple[int, ...],
    idct_block_cos: dict[int, tuple[tuple[float, ...], ...]],
    L: int,
) -> tuple[list[float], float]:
    """Run the 8-point and 4-block IDCTs to produce AMBE residuals `Tl[1..L]` and sum."""
    g2, g3, g4 = g2_4
    g5, g6, g7, g8 = g5_8

    r1, r2, r3, r4, r5, r6, r7, r8 = (
        g2 * c2 + g3 * c3 + g4 * c4 + g5 * c5 + g6 * c6 + g7 * c7 + g8 * c8
        for c2, c3, c4, c5, c6, c7, c8 in IDCT8_COS
    )

    rc = RCONST
    blocks = (
        (0.5 * (r1 + r2), rc * (r1 - r2), hocs[0]),
        (0.5 * (r3 + r4), rc * (r3 - r4), hocs[1]),
        (0.5 * (r5 + r6), rc * (r5 - r6), hocs[2]),
        (0.5 * (r7 + r8), rc * (r7 - r8), hocs[3]),
    )

    Tl = [0.0] * (L + 1)
    l = 1
    sum42 = 0.0
    for ji, (c1_val, c2_val, hoc) in zip(lmprbl_row, blocks, strict=False):
        cos_rows = idct_block_cos[ji]
        if ji >= 6:
            h0, h1, h2, h3 = hoc
            for row in cos_rows:
                val = (
                    c1_val * row[0]
                    + c2_val * row[1]
                    + h0 * row[2]
                    + h1 * row[3]
                    + h2 * row[4]
                    + h3 * row[5]
                )
                Tl[l] = val
                sum42 += val
                l += 1
        else:
            coeffs = (c1_val, c2_val, *hoc[: max(0, ji - 2)])
            for row in cos_rows:
                val = 0.0
                for cv, rv in zip(coeffs, row, strict=False):
                    val += cv * rv
                Tl[l] = val
                sum42 += val
                l += 1

    return Tl, sum42


def update_ambe_log2_amplitudes(
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    Tl: list[float],
    sum42: float,
    unvc: float,
) -> None:
    """Interpolate previous `log2Ml` and apply spectral residuals `Tl` into `cur_mp`."""
    L = cur_mp.L
    interp, sum43_raw = interpolate_prev_log2_ml(cur_mp, prev_mp)
    sum43 = (0.65 / L) * sum43_raw

    big_gamma = cur_mp.gamma - HALF_LOG2_L[L] - (sum42 / L) - sum43
    cur_log2Ml = cur_mp.log2Ml
    cur_Ml = cur_mp.Ml
    cur_Vl = cur_mp.Vl
    exp = math.exp
    for l in range(1, L + 1):
        log2_ml = Tl[l] + 0.65 * interp[l] + big_gamma
        cur_log2Ml[l] = log2_ml
        amp = exp(0.693 * log2_ml)
        cur_Ml[l] = amp if cur_Vl[l] == 1 else (unvc * amp)


def process_ambe_data_f(
    ambe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    decode_parms: Callable[[Sequence[int], MbeParms, MbeParms], FrameStatus],
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedDataFloat:
    """Shared AMBE-2400 / AMBE-2450 parameter decode + error concealment + synthesis."""
    err_chars = ["="] * errs2
    status = decode_parms(ambe_d, cur_mp, prev_mp)

    if status == FrameStatus.ERROR:
        err_chars.append("E")
        cur_mp.repeat = 0
    elif status == FrameStatus.TONE:
        err_chars.append("T")
        cur_mp.repeat = 0
    elif errs2 > 3:
        use_last_mbe_parms(cur_mp, prev_mp)
        cur_mp.repeat += 1
        err_chars.append("R")
    else:
        cur_mp.repeat = 0

    if status == FrameStatus.VOICE:
        if cur_mp.repeat <= 3:
            move_mbe_parms(cur_mp, prev_mp)
            spectral_amp_enhance(cur_mp)
            aout_buf = synthesize_speech_f(
                cur_mp, prev_mp_enhanced, uvquality=uvquality, rng=rng
            )
            move_mbe_parms(cur_mp, prev_mp_enhanced)
        else:
            err_chars.append("M")
            aout_buf = synthesize_silence_f()
            init_mbe_parms(cur_mp, prev_mp, prev_mp_enhanced)
    else:
        aout_buf = synthesize_silence_f()
        init_mbe_parms(cur_mp, prev_mp, prev_mp_enhanced)

    return DecodedDataFloat(aout_buf, "".join(err_chars))


def process_ambe_frame_f(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    decode_parms: Callable[[Sequence[int], MbeParms, MbeParms], FrameStatus],
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrameFloat:
    """Shared AMBE-3600 frame loop (C0 ECC -> demod -> C1 ECC -> synthesis)."""
    errs = ecc_ambe3600_c0(ambe_fr)
    demodulate_ambe3600_data(ambe_fr)
    ambe_d, c1_errs = ecc_ambe3600_data(ambe_fr)
    errs2 = errs + c1_errs
    aout_buf, status = process_ambe_data_f(
        ambe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        decode_parms,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedFrameFloat(aout_buf, ambe_d, errs, errs2, status)


def process_ambe_frame(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    decode_parms: Callable[[Sequence[int], MbeParms, MbeParms], FrameStatus],
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrame:
    """Shared AMBE-3600 frame loop returning 160 int16 PCM samples."""
    float_buf, ambe_d, errs, errs2, status = process_ambe_frame_f(
        ambe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        decode_parms,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedFrame(float_to_short(float_buf), ambe_d, errs, errs2, status)
