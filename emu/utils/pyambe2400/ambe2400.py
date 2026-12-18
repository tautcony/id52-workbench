"""AMBE-2400 / AMBE-3600x2400 (D-STAR) codec implementation ported from mbelib."""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
from typing import Optional, Sequence

from .const import (
    AMBE_PLUS_DG,
    AMBE_PLUS_HOC_B5,
    AMBE_PLUS_HOC_B6,
    AMBE_PLUS_HOC_B7,
    AMBE_PLUS_HOC_B8,
    AMBE_PLUS_L_TABLE,
    AMBE_PLUS_LMPRBL,
    AMBE_PLUS_PRBA24,
    AMBE_PLUS_PRBA58,
    AMBE_PLUS_VUV,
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

# Tone index lookup tables for bits 5-7 of tone frames
_T7_TAB = (1, 0, 0, 0, 0, 1, 1, 1)
_T6_TAB = (0, 0, 0, 1, 1, 1, 1, 0)
_T5_TAB = (0, 0, 1, 0, 1, 1, 0, 1)


@dataclass(frozen=True)
class ToneInfo:
    """Decoded AMBE-2400 tone frame metadata."""

    index: int
    volume: int
    kind: str  # "single", "dual", or "invalid"
    frequency_hz: Optional[float] = None


def ecc_ambe3600x2400_c0(ambe_fr: list[list[int]]) -> int:
    """Apply Golay(23,12) error correction to C0 of an AMBE-3600x2400 frame in-place."""
    in_bits = [ambe_fr[0][j + 1] for j in range(23)]
    out_bits, errs = golay2312(in_bits)
    for j in range(23):
        ambe_fr[0][j + 1] = out_bits[j]
    return errs


def demodulate_ambe3600x2400_data(ambe_fr: list[list[int]]) -> None:
    """Demodulate (or modulate, as XOR is involutive) C1 using the C0-seeded PRNG in-place."""
    foo = 0
    for i in range(23, 11, -1):
        foo = (foo << 1) | (ambe_fr[0][i] & 1)

    pr = [0] * 24
    pr[0] = (16 * foo) & 0xFFFF
    for i in range(1, 24):
        pr[i] = (173 * pr[i - 1] + 13849) & 0xFFFF
    for i in range(1, 24):
        pr[i] = pr[i] >> 15

    k = 1
    for j in range(22, -1, -1):
        ambe_fr[1][j] = (ambe_fr[1][j] & 1) ^ pr[k]
        k += 1


# XOR modulation is identical to demodulation
modulate_ambe3600x2400_data = demodulate_ambe3600x2400_data


def ecc_ambe3600x2400_data(ambe_fr: list[list[int]]) -> tuple[list[int], int]:
    """Extract 49-bit `ambe_d` from `ambe_fr[4][24]`, applying Golay(23,12) to C1.

    Returns:
        Tuple of (ambe_d[49], c1_errs).
    """
    ambe_d: list[int] = []

    # C0: 12 data bits (indices 23 down to 12)
    for j in range(23, 11, -1):
        ambe_d.append(ambe_fr[0][j] & 1)

    # C1: Golay(23,12) -> 12 data bits (indices 22 down to 11)
    gin = [ambe_fr[1][j] & 1 for j in range(23)]
    gout, errs = golay2312(gin)
    for j in range(22, 10, -1):
        ambe_d.append(gout[j])

    # C2: 11 bits (indices 10 down to 0)
    for j in range(10, -1, -1):
        ambe_d.append(ambe_fr[2][j] & 1)

    # C3: 14 bits (indices 13 down to 0)
    for j in range(13, -1, -1):
        ambe_d.append(ambe_fr[3][j] & 1)

    return ambe_d, errs


def pack_ambe3600x2400_frame(ambe_d: Sequence[int]) -> list[list[int]]:
    """Channel-encode 49-bit `ambe_d` into an AMBE-3600x2400 `ambe_fr[4][24]` frame.

    Performs Golay(24,12) on C0, Golay(23,12) + PRNG modulation on C1, and places C2/C3.
    """
    if len(ambe_d) != 49:
        raise ValueError(f"Expected 49 bits in ambe_d, got {len(ambe_d)}")

    ambe_fr = [[0] * 24 for _ in range(4)]

    # C0: 12 bits -> Golay(24,12), stored in ambe_fr[0][0..23]
    c0 = golay2412_encode(ambe_d[0:12])
    ambe_fr[0][:] = c0

    # C1: 12 bits -> Golay(23,12), stored in ambe_fr[1][0..22]
    c1 = golay2312_encode(ambe_d[12:24])
    for j in range(23):
        ambe_fr[1][j] = c1[j]

    # Modulate C1 with PRNG seeded from C0
    modulate_ambe3600x2400_data(ambe_fr)

    # C2: 11 bits (ambe_d[24..34] -> ambe_fr[2][10..0])
    for idx, j in enumerate(range(10, -1, -1)):
        ambe_fr[2][j] = ambe_d[24 + idx] & 1

    # C3: 14 bits (ambe_d[35..48] -> ambe_fr[3][13..0])
    for idx, j in enumerate(range(13, -1, -1)):
        ambe_fr[3][j] = ambe_d[35 + idx] & 1

    return ambe_fr


def unpack_dstar_bytes(frame_bytes: bytes) -> list[list[int]]:
    """Unpack a 9-byte (72-bit) D-STAR AMBE-3600x2400 frame into `ambe_fr[4][24]`.

    Uses standard D-STAR bit-interleaving order (MSB-first per byte, matching dstar_r / mbelib).
    """
    if len(frame_bytes) != 9:
        raise ValueError(f"D-STAR AMBE frame must be 9 bytes (72 bits), got {len(frame_bytes)}")

    bits = [(b >> shift) & 1 for b in frame_bytes for shift in range(7, -1, -1)]
    ambe_fr = [[0] * 24 for _ in range(4)]

    # Standard D-STAR 72-bit deinterleaving:
    # 24 bits C0 (23..0), 23 bits C1 (22..0), 11 bits C2 (10..0), 14 bits C3 (13..0)
    # Interleaved across 3x24 bit blocks in D-STAR air interface:
    # w[i] for i in 0..71 maps to (row, col)
    # Here we support the canonical D-STAR bit order:
    # row 0: bits 0, 3, 6, ..., 69 -> col 23..0
    # row 1: bits 1, 4, 7, ..., 67 -> col 22..0
    # row 2: bits 2, 5, 8, ..., 32 -> col 10..0
    # row 3: bits 35, 38, ..., 71 and bit 70 -> col 13..0
    pos = 0
    for j in range(23, -1, -1):
        ambe_fr[0][j] = bits[pos]
        pos += 1
        if j > 0:
            ambe_fr[1][j - 1] = bits[pos]
            pos += 1
        if j >= 13:
            ambe_fr[2][j - 13] = bits[pos]
            pos += 1
        elif j >= 1:
            ambe_fr[3][j] = bits[pos]
            pos += 1
        else:
            ambe_fr[3][13] = bits[pos]
            pos += 1
            ambe_fr[3][0] = bits[pos]
            pos += 1

    return ambe_fr


def pack_dstar_bytes(ambe_fr: Sequence[Sequence[int]]) -> bytes:
    """Pack `ambe_fr[4][24]` into a 9-byte (72-bit) D-STAR AMBE-3600x2400 frame."""
    bits: list[int] = []
    for j in range(23, -1, -1):
        bits.append(ambe_fr[0][j] & 1)
        if j > 0:
            bits.append(ambe_fr[1][j - 1] & 1)
        if j >= 13:
            bits.append(ambe_fr[2][j - 13] & 1)
        elif j >= 1:
            bits.append(ambe_fr[3][j] & 1)
        else:
            bits.append(ambe_fr[3][13] & 1)
            bits.append(ambe_fr[3][0] & 1)

    out = bytearray(9)
    for byte_idx in range(9):
        val = 0
        for shift in range(8):
            val = (val << 1) | bits[byte_idx * 8 + shift]
        out[byte_idx] = val
    return bytes(out)


def decode_tone_info(ambe_d: Sequence[int]) -> ToneInfo:
    """Parse tone index and volume from a 49-bit AMBE-2400 tone frame."""
    def_idx = ((ambe_d[6] & 1) << 2) | ((ambe_d[7] & 1) << 1) | (ambe_d[8] & 1)
    b1 = (
        (_T7_TAB[def_idx] << 7)
        | (_T6_TAB[def_idx] << 6)
        | (_T5_TAB[def_idx] << 5)
        | ((ambe_d[9] & 1) << 4)
        | ((ambe_d[42] & 1) << 3)
        | ((ambe_d[43] & 1) << 2)
        | ((ambe_d[10] & 1) << 1)
        | (ambe_d[11] & 1)
    )
    b2 = (
        ((ambe_d[12] & 1) << 7)
        | ((ambe_d[13] & 1) << 6)
        | ((ambe_d[14] & 1) << 5)
        | ((ambe_d[15] & 1) << 4)
        | ((ambe_d[16] & 1) << 3)
        | ((ambe_d[44] & 1) << 2)
        | ((ambe_d[45] & 1) << 1)
        | (ambe_d[17] & 1)
    )
    if 5 <= b1 <= 122:
        return ToneInfo(index=b1, volume=b2, kind="single", frequency_hz=b1 * 31.25)
    if 128 <= b1 <= 163:
        return ToneInfo(index=b1, volume=b2, kind="dual", frequency_hz=None)
    return ToneInfo(index=b1, volume=b2, kind="invalid", frequency_hz=None)


# Precomputed IDCT cosine tables for decode_ambe2400_parms:
# - 8-point IDCT for Gm[2..8] (Gm[1] is always 0.0; ak = 2.0 for m >= 2).
_IDCT8_COS: tuple[tuple[float, ...], ...] = tuple(
    tuple(
        2.0 * math.cos((math.pi * (m - 1) * (i - 0.5)) / 8.0)
        for m in range(2, 9)
    )
    for i in range(1, 9)
)

# - Block IDCT cosine tables for Ci,k -> Tl (k > 6 is always 0.0).
_IDCT_BLOCK_COS: dict[int, tuple[tuple[float, ...], ...]] = {
    ji: tuple(
        tuple(
            (1.0 if k == 1 else 2.0)
            * math.cos((math.pi * (k - 1) * (j - 0.5)) / ji)
            for k in range(1, min(ji, 6) + 1)
        )
        for j in range(1, ji + 1)
    )
    for ji in {v for row in AMBE_PLUS_LMPRBL for v in row if v > 0}
}

_HALF_LOG2_L: tuple[float, ...] = tuple(
    0.0 if l == 0 else 0.5 * math.log2(l) for l in range(57)
)
_RCONST = 1.0 / (2.0 * math.sqrt(2.0))


def decode_ambe2400_parms(
    ambe_d: Sequence[int], cur_mp: MbeParms, prev_mp: MbeParms
) -> int:
    """Decode 49-bit `ambe_d` into MBE parameters (matches `mbe_decodeAmbe2400Parms`).

    Returns:
        0 for a normal voice frame, 3 for a tone/silence frame.
    """
    if len(ambe_d) < 49:
        raise ValueError(f"Expected 49 bits in ambe_d, got {len(ambe_d)}")

    cur_mp.repeat = prev_mp.repeat

    # Fundamental frequency index b0 (7 bits)
    b0 = (
        ((ambe_d[0] & 1) << 6)
        | ((ambe_d[1] & 1) << 5)
        | ((ambe_d[2] & 1) << 4)
        | ((ambe_d[3] & 1) << 3)
        | ((ambe_d[4] & 1) << 2)
        | ((ambe_d[5] & 1) << 1)
        | (ambe_d[48] & 1)
    )

    if (b0 & 0x7E) == 0x7E:
        tone = decode_tone_info(ambe_d)
        if tone.kind == "invalid":
            cur_mp.w0 = (2.0 * math.pi) / 32.0
            cur_mp.L = 14
            cur_Vl = cur_mp.Vl
            for l in range(1, 15):
                cur_Vl[l] = 0
        return 3

    # Fundamental frequency f0 and angular frequency w0
    f0 = 2.0 ** (-4.311767578125 - (2.1336e-2 * (b0 + 0.5)))
    w0 = f0 * (2.0 * math.pi)
    cur_mp.w0 = w0
    unvc = 0.2046 / math.sqrt(w0)

    # Number of harmonics L
    L = AMBE_PLUS_L_TABLE[b0]
    cur_mp.L = L

    # V/UV decisions (b1: 4 bits)
    b1 = (
        ((ambe_d[38] & 1) << 3)
        | ((ambe_d[39] & 1) << 2)
        | ((ambe_d[40] & 1) << 1)
        | (ambe_d[41] & 1)
    )
    vuv_row = AMBE_PLUS_VUV[b1]
    cur_Vl = cur_mp.Vl
    scale_f0 = 16.0 * f0
    for l in range(1, L + 1):
        cur_Vl[l] = vuv_row[int(l * scale_f0)]

    # Gain vector (b2: 6 bits)
    b2 = (
        ((ambe_d[6] & 1) << 5)
        | ((ambe_d[7] & 1) << 4)
        | ((ambe_d[8] & 1) << 3)
        | ((ambe_d[9] & 1) << 2)
        | ((ambe_d[42] & 1) << 1)
        | (ambe_d[43] & 1)
    )
    cur_mp.gamma = AMBE_PLUS_DG[b2] + (0.5 * prev_mp.gamma)

    # PRBA vectors (b3: 9 bits, b4: 7 bits)
    b3 = (
        ((ambe_d[10] & 1) << 8)
        | ((ambe_d[11] & 1) << 7)
        | ((ambe_d[12] & 1) << 6)
        | ((ambe_d[13] & 1) << 5)
        | ((ambe_d[14] & 1) << 4)
        | ((ambe_d[15] & 1) << 3)
        | ((ambe_d[16] & 1) << 2)
        | ((ambe_d[44] & 1) << 1)
        | (ambe_d[45] & 1)
    )
    g2, g3, g4 = AMBE_PLUS_PRBA24[b3]

    b4 = (
        ((ambe_d[17] & 1) << 6)
        | ((ambe_d[18] & 1) << 5)
        | ((ambe_d[19] & 1) << 4)
        | ((ambe_d[20] & 1) << 3)
        | ((ambe_d[21] & 1) << 2)
        | ((ambe_d[46] & 1) << 1)
        | (ambe_d[47] & 1)
    )
    g5, g6, g7, g8 = AMBE_PLUS_PRBA58[b4]

    # Compute Ri via precomputed 8-point IDCT (Gm[1] == 0.0)
    r1, r2, r3, r4, r5, r6, r7, r8 = (
        g2 * c2 + g3 * c3 + g4 * c4 + g5 * c5 + g6 * c6 + g7 * c7 + g8 * c8
        for c2, c3, c4, c5, c6, c7, c8 in _IDCT8_COS
    )

    # Higher-order coefficients (HOC)
    b5 = (
        ((ambe_d[22] & 1) << 3)
        | ((ambe_d[23] & 1) << 2)
        | ((ambe_d[25] & 1) << 1)
        | (ambe_d[26] & 1)
    )
    b6 = (
        ((ambe_d[27] & 1) << 3)
        | ((ambe_d[28] & 1) << 2)
        | ((ambe_d[29] & 1) << 1)
        | (ambe_d[30] & 1)
    )
    b7 = (
        ((ambe_d[31] & 1) << 3)
        | ((ambe_d[32] & 1) << 2)
        | ((ambe_d[33] & 1) << 1)
        | (ambe_d[34] & 1)
    )
    b8 = ((ambe_d[35] & 1) << 3) | ((ambe_d[36] & 1) << 2) | ((ambe_d[37] & 1) << 1)

    rconst = _RCONST
    blocks = (
        (0.5 * (r1 + r2), rconst * (r1 - r2), AMBE_PLUS_HOC_B5[b5]),
        (0.5 * (r3 + r4), rconst * (r3 - r4), AMBE_PLUS_HOC_B6[b6]),
        (0.5 * (r5 + r6), rconst * (r5 - r6), AMBE_PLUS_HOC_B7[b7]),
        (0.5 * (r7 + r8), rconst * (r7 - r8), AMBE_PLUS_HOC_B8[b8]),
    )
    ji_tuple = AMBE_PLUS_LMPRBL[L]

    # Inverse DCT each Ci,k block to produce Tl (k > 6 is always 0.0)
    Tl = [0.0] * (L + 1)
    l = 1
    sum42 = 0.0
    idct_block_cos = _IDCT_BLOCK_COS
    for idx in range(4):
        ji = ji_tuple[idx]
        c1_val, c2_val, hoc = blocks[idx]
        cos_rows = idct_block_cos[ji]
        if ji >= 6:
            h0, h1, h2, h3 = hoc[0], hoc[1], hoc[2], hoc[3]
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
            coeffs = (c1_val, c2_val) + hoc[: max(0, ji - 2)]
            for row in cos_rows:
                val = 0.0
                for cv, rv in zip(coeffs, row):
                    val += cv * rv
                Tl[l] = val
                sum42 += val
                l += 1

    # Determine log2Ml by applying Tl to interpolated previous log2Ml
    prev_L = prev_mp.L
    prev_Ml = prev_mp.Ml
    prev_log2Ml = prev_mp.log2Ml
    if L > prev_L:
        last_m = prev_Ml[prev_L]
        last_log2m = prev_log2Ml[prev_L]
        for l in range(prev_L + 1, L + 1):
            prev_Ml[l] = last_m
            prev_log2Ml[l] = last_log2m
    prev_log2Ml[0] = prev_log2Ml[1]
    prev_Ml[0] = prev_Ml[1]

    interp = [0.0] * (L + 1)
    sum43 = 0.0
    ratio_l = prev_L / L
    max_k = len(prev_log2Ml) - 1
    for l in range(1, L + 1):
        flok = ratio_l * l
        intk = int(flok)
        delta = flok - intk
        next_k = intk + 1 if intk < max_k else max_k
        v = ((1.0 - delta) * prev_log2Ml[intk]) + (delta * prev_log2Ml[next_k])
        interp[l] = v
        sum43 += v
    sum43 = (0.65 / L) * sum43

    big_gamma = cur_mp.gamma - _HALF_LOG2_L[L] - (sum42 / L) - sum43
    cur_log2Ml = cur_mp.log2Ml
    cur_Ml = cur_mp.Ml
    exp = math.exp
    for l in range(1, L + 1):
        log2_ml = Tl[l] + 0.65 * interp[l] + big_gamma
        cur_log2Ml[l] = log2_ml
        amp = exp(0.693 * log2_ml)
        cur_Ml[l] = amp if cur_Vl[l] == 1 else (unvc * amp)

    return 0


def process_ambe2400_data_f(
    ambe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: Optional[random.Random] = None,
) -> tuple[list[float], str]:
    """Decode 49-bit `ambe_d` and synthesize 160 float audio samples."""
    err_chars = ["="] * errs2
    bad = decode_ambe2400_parms(ambe_d, cur_mp, prev_mp)

    if bad == 2:
        err_chars.append("E")
        cur_mp.repeat = 0
    elif bad == 3:
        err_chars.append("T")
        cur_mp.repeat = 0
    elif errs2 > 3:
        use_last_mbe_parms(cur_mp, prev_mp)
        cur_mp.repeat += 1
        err_chars.append("R")
    else:
        cur_mp.repeat = 0

    if bad == 0:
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

    return aout_buf, "".join(err_chars)


def process_ambe2400_data(
    ambe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: Optional[random.Random] = None,
) -> tuple[list[int], str]:
    """Decode 49-bit `ambe_d` and synthesize 160 int16 PCM samples."""
    float_buf, err_str = process_ambe2400_data_f(
        ambe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )
    return float_to_short(float_buf), err_str


def process_ambe3600x2400_frame_f(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: Optional[random.Random] = None,
) -> tuple[list[float], list[int], int, int, str]:
    """Full AMBE-3600x2400 frame processing (C0 ECC -> demod -> C1 ECC -> synthesis).

    Returns:
        (float_samples[160], ambe_d[49], errs_c0, errs_total, err_str).
    """
    errs = ecc_ambe3600x2400_c0(ambe_fr)
    demodulate_ambe3600x2400_data(ambe_fr)
    ambe_d, c1_errs = ecc_ambe3600x2400_data(ambe_fr)
    errs2 = errs + c1_errs
    aout_buf, err_str = process_ambe2400_data_f(
        ambe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )
    return aout_buf, ambe_d, errs, errs2, err_str


def process_ambe3600x2400_frame(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: Optional[random.Random] = None,
) -> tuple[list[int], list[int], int, int, str]:
    """Full AMBE-3600x2400 frame processing returning 160 int16 PCM samples."""
    float_buf, ambe_d, errs, errs2, err_str = process_ambe3600x2400_frame_f(
        ambe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        uvquality=uvquality,
        rng=rng,
    )
    return float_to_short(float_buf), ambe_d, errs, errs2, err_str


class Ambe2400Decoder:
    """Stateful AMBE-2400 / AMBE-3600x2400 (D-STAR) decoder."""

    def __init__(self, uvquality: int = 3, seed: Optional[int] = None) -> None:
        self.uvquality = uvquality
        self.rng = random.Random(seed) if seed is not None else None
        self.cur_mp = MbeParms()
        self.prev_mp = MbeParms()
        self.prev_mp_enhanced = MbeParms()
        self.reset()

    def reset(self) -> None:
        """Reset internal vocoder state to initial defaults."""
        init_mbe_parms(self.cur_mp, self.prev_mp, self.prev_mp_enhanced)

    def decode_ambe_d_f(
        self, ambe_d: Sequence[int], errs: int = 0, errs2: int = 0
    ) -> tuple[list[float], str]:
        """Decode 49-bit `ambe_d` into 160 float PCM samples."""
        return process_ambe2400_data_f(
            ambe_d,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            errs=errs,
            errs2=errs2,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_ambe_d(
        self, ambe_d: Sequence[int], errs: int = 0, errs2: int = 0
    ) -> tuple[list[int], str]:
        """Decode 49-bit `ambe_d` into 160 int16 PCM samples."""
        return process_ambe2400_data(
            ambe_d,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            errs=errs,
            errs2=errs2,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_frame_f(
        self, ambe_fr: Sequence[Sequence[int]]
    ) -> tuple[list[float], list[int], int, int, str]:
        """Decode an `ambe_fr[4][24]` frame (non-destructively) into 160 float PCM samples."""
        fr_copy = [list(row) for row in ambe_fr]
        return process_ambe3600x2400_frame_f(
            fr_copy,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_frame(
        self, ambe_fr: Sequence[Sequence[int]]
    ) -> tuple[list[int], list[int], int, int, str]:
        """Decode an `ambe_fr[4][24]` frame (non-destructively) into 160 int16 PCM samples."""
        fr_copy = [list(row) for row in ambe_fr]
        return process_ambe3600x2400_frame(
            fr_copy,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_dstar_bytes(
        self, frame_bytes: bytes
    ) -> tuple[list[int], list[int], int, int, str]:
        """Decode a 9-byte (72-bit) D-STAR AMBE frame into 160 int16 PCM samples (20 ms @ 8 kHz)."""
        ambe_fr = unpack_dstar_bytes(frame_bytes)
        return self.decode_frame(ambe_fr)
