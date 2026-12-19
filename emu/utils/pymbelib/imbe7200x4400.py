"""IMBE 7200x4400 (P25 Phase 1) pure-Python codec."""

from __future__ import annotations

from collections.abc import Sequence
import math
import random

from .common import (
    BaseMbeDecoder,
    DecodedData,
    DecodedDataFloat,
    DecodedFrame,
    DecodedFrameFloat,
    build_idct_cos_table,
    extract_bits,
    extract_int_msb,
    interpolate_prev_log2_ml,
    xor_prng_rows,
)
from .ecc import (
    golay2312,
    golay2312_encode,
    hamming1511,
    hamming1511_encode,
)
from .imbe7200x4400_const import B2, BA, BO, HOBA, IMBE_JI, QUANTSTEP, STANDDEV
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

IMBE_DATA_BITS = 88
_IMBE7200_PRNG_ROWS = ((1, 23), (2, 23), (3, 23), (4, 15), (5, 15), (6, 15))

# Declarative bit-index table for IMBE fundamental frequency index b0 (8 bits, MSB-first).
_B0_BITS = (0, 1, 2, 3, 4, 5, 85, 86)


def _compute_b0_entry(b0: int) -> tuple[float, int, int] | None:
    if b0 > 207:
        return None
    w0 = (4.0 * math.pi) / (b0 + 39.5)
    L = int(0.9254 * int((math.pi / w0) + 0.25))
    if L > 56 or L < 9:
        return None
    K = (L + 2) // 3 if L < 37 else 12
    return (w0, L, K)


# Precomputed (w0, L, K) lookup for every 8-bit b0 value (0..255).
_B0_PARAMS: tuple[tuple[float, int, int] | None, ...] = tuple(
    _compute_b0_entry(b0) for b0 in range(256)
)

# Precomputed (b_idx, bit_mask) pairs for unpacking imbe_d[6..84] directly into integers.
_BO_MASKS: tuple[tuple[tuple[int, int], ...], ...] = tuple(
    tuple((b_idx, 1 << bit_idx) for b_idx, bit_idx in row) for row in BO
)

# Precomputed BA scaling parameters: (ba2, 2^(ba1 - 1) - 0.5) per L9 and band.
_BA_SCALES: tuple[tuple[tuple[float, float], ...], ...] = tuple(
    tuple((ba2, (2.0 ** (ba1 - 1.0)) - 0.5) for ba1, ba2 in row) for row in BA
)

# Precomputed 6-point IDCT cosine matrix for Gm[1..6] -> Ri[1..6].
_IDCT6_COS: tuple[tuple[float, ...], ...] = build_idct_cos_table(6)

# Precomputed block IDCT cosine tables for IMBE Ci,k -> Tl.
_IDCT_IMBE_COS: dict[int, tuple[tuple[float, ...], ...]] = {
    ji: build_idct_cos_table(ji)
    for ji in {v for row in IMBE_JI for v in row if v > 0}
}

# Precomputed quantization offsets (2^(Bm - 1) - 0.5) and step * standdev tables.
_HOC_OFFSET: tuple[float, ...] = tuple(
    0.0 if bm == 0 else ((2.0 ** (bm - 1)) - 0.5) for bm in range(len(QUANTSTEP) + 1)
)
_HOC_SCALE: tuple[tuple[float, ...], ...] = (
    (),
    *(
        tuple(QUANTSTEP[bm - 1] * sd for sd in STANDDEV)
        for bm in range(1, len(QUANTSTEP) + 1)
    ),
)

# Precomputed prediction weight rho(L) for L = 0..56.
_RHO_BY_L: tuple[float, ...] = tuple(
    0.4 if l <= 15 else ((0.03 * l) - 0.05 if l <= 24 else 0.7) for l in range(57)
)


def ecc_imbe7200x4400_c0(imbe_fr: list[list[int]]) -> int:
    """Apply Golay(23,12) error correction to C0 of an IMBE 7200x4400 frame in-place."""
    out_bits, errs = golay2312(imbe_fr[0][:23])
    imbe_fr[0][:23] = out_bits
    return errs


def demodulate_imbe7200x4400_data(imbe_fr: list[list[int]]) -> None:
    """Demodulate (or modulate) C1..C6 using the C0-seeded PRNG in-place."""
    c0_data = extract_int_msb(reversed(imbe_fr[0][11:23]))
    xor_prng_rows(imbe_fr, c0_data, _IMBE7200_PRNG_ROWS)


modulate_imbe7200x4400_data = demodulate_imbe7200x4400_data


def ecc_imbe7200x4400_data(imbe_fr: list[list[int]]) -> tuple[list[int], int]:
    """Extract 88-bit `imbe_d` from `imbe_fr[8][23]`, applying Golay(23,12) and Hamming(15,11)."""
    errs = 0
    imbe_d = [b & 1 for b in reversed(imbe_fr[0][11:23])]

    for i in range(1, 4):
        gout, g_errs = golay2312(imbe_fr[i][:23])
        errs += g_errs
        imbe_d.extend(reversed(gout[11:23]))

    for i in range(4, 7):
        hout, h_errs = hamming1511(imbe_fr[i][:15])
        errs += h_errs
        imbe_d.extend(reversed(hout[4:15]))

    imbe_d.extend(b & 1 for b in reversed(imbe_fr[7][:7]))
    return imbe_d, errs


def pack_imbe7200x4400_frame(imbe_d: Sequence[int]) -> list[list[int]]:
    """Channel-encode 88-bit `imbe_d` into an IMBE 7200x4400 `imbe_fr[8][23]` frame."""
    if len(imbe_d) != IMBE_DATA_BITS:
        raise ValueError(f"Expected {IMBE_DATA_BITS} bits in imbe_d, got {len(imbe_d)}")

    imbe_fr = [[0] * 23 for _ in range(8)]
    for i in range(4):
        imbe_fr[i][:] = golay2312_encode(imbe_d[i * 12 : (i + 1) * 12])
    for idx, i in enumerate(range(4, 7)):
        imbe_fr[i][:15] = hamming1511_encode(imbe_d[48 + idx * 11 : 48 + (idx + 1) * 11])
    imbe_fr[7][:7] = [b & 1 for b in reversed(imbe_d[81:88])]

    modulate_imbe7200x4400_data(imbe_fr)
    return imbe_fr


def _compute_imbe_residuals(b_vals: list[int], L9: int, L: int) -> list[float]:
    """Decode IMBE spectral gains + HOCs and run precomputed IDCTs into `Tl[1..L]`."""
    g1 = B2[b_vals[2]]
    g2, g3, g4, g5, g6 = (
        ba2 * (b_vals[i] - offset)
        for i, (ba2, offset) in enumerate(_BA_SCALES[L9], start=3)
    )

    ri_vals = [
        g1 * c1 + g2 * c2 + g3 * c3 + g4 * c4 + g5 * c5 + g6 * c6
        for c1, c2, c3, c4, c5, c6 in _IDCT6_COS
    ]

    ji_row = IMBE_JI[L9]
    hoba_row = HOBA[L9]
    hoc_offset = _HOC_OFFSET
    hoc_scale = _HOC_SCALE
    idct_cos = _IDCT_IMBE_COS

    Tl = [0.0] * (L + 1)
    l = 1
    m = 8
    for i in range(6):
        ji = ji_row[i]
        coeffs = [ri_vals[i]]
        for k_idx in range(ji - 1):
            bm_bits = hoba_row[m - 8]
            if bm_bits == 0:
                coeffs.append(0.0)
            else:
                coeffs.append(
                    hoc_scale[bm_bits][k_idx] * (b_vals[m] - hoc_offset[bm_bits])
                )
            m += 1

        for cos_row in idct_cos[ji]:
            val = 0.0
            for cv, rv in zip(coeffs, cos_row, strict=False):
                val += cv * rv
            Tl[l] = val
            l += 1

    return Tl


def decode_imbe4400_parms(
    imbe_d: Sequence[int], cur_mp: MbeParms, prev_mp: MbeParms
) -> int:
    """Decode an 88-bit IMBE-4400 data vector into MBE vocoder parameters.

    Preserves ``prev_mp.log2Ml[0]`` unchanged to match C ``imbe7200x4400.c``.

    Args:
        imbe_d: Unframed bit sequence of length >= 88.
        cur_mp: Destination current-frame :class:`MbeParms` updated in-place.
        prev_mp: Previous-frame :class:`MbeParms` (extended/clamped if needed).

    Returns:
        ``0`` for a valid voice frame, or ``1`` for silence/invalid ``b0``.

    Raises:
        ValueError: If ``len(imbe_d) < 88``.
    """
    if len(imbe_d) < IMBE_DATA_BITS:
        raise ValueError(f"Expected {IMBE_DATA_BITS} bits in imbe_d, got {len(imbe_d)}")

    cur_mp.repeat = prev_mp.repeat

    entry = _B0_PARAMS[extract_bits(imbe_d, _B0_BITS)]
    if entry is None:
        return 1

    w0, L, K = entry
    cur_mp.w0 = w0
    cur_mp.L = L
    cur_mp.K = K
    L9 = L - 9

    b_vals = [0] * 58
    for bit, (b_idx, mask) in zip(imbe_d[6:85], _BO_MASKS[L9], strict=False):
        if bit & 1:
            b_vals[b_idx] |= mask

    b1 = b_vals[1]
    cur_Vl = cur_mp.Vl
    k = K - 1
    band_pos = 1
    for i in range(1, L + 1):
        cur_Vl[i] = (b1 >> k) & 1
        if band_pos == 3:
            band_pos = 1
            if k > 0:
                k -= 1
        else:
            band_pos += 1

    Tl = _compute_imbe_residuals(b_vals, L9, L)

    rho = _RHO_BY_L[L]
    interp, sum77_raw = interpolate_prev_log2_ml(cur_mp, prev_mp, copy_zero=False)
    sum77 = (rho / L) * sum77_raw

    cur_log2Ml = cur_mp.log2Ml
    cur_Ml = cur_mp.Ml
    for l in range(1, L + 1):
        log2_ml = Tl[l] + rho * interp[l] - sum77
        cur_log2Ml[l] = log2_ml
        cur_Ml[l] = 2.0 ** log2_ml

    return 0


def process_imbe4400_data_f(
    imbe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedDataFloat:
    """Decode 88-bit `imbe_d` and synthesize 160 float audio samples."""
    err_chars = ["="] * errs2
    bad = decode_imbe4400_parms(imbe_d, cur_mp, prev_mp)

    if bad == 1 or errs2 > 5:
        use_last_mbe_parms(cur_mp, prev_mp)
        cur_mp.repeat += 1
        err_chars.append("R")
    else:
        cur_mp.repeat = 0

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

    return DecodedDataFloat(aout_buf, "".join(err_chars))


def process_imbe4400_data(
    imbe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedData:
    """Decode 88-bit `imbe_d` and synthesize 160 int16 PCM samples."""
    float_buf, status = process_imbe4400_data_f(
        imbe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedData(float_to_short(float_buf), status)


def process_imbe7200x4400_frame_f(
    imbe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrameFloat:
    """Full IMBE 7200x4400 frame processing (C0 ECC -> demod -> C1..C6 ECC -> synthesis)."""
    errs = ecc_imbe7200x4400_c0(imbe_fr)
    demodulate_imbe7200x4400_data(imbe_fr)
    imbe_d, data_errs = ecc_imbe7200x4400_data(imbe_fr)
    errs2 = errs + data_errs
    aout_buf, status = process_imbe4400_data_f(
        imbe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedFrameFloat(aout_buf, imbe_d, errs, errs2, status)


def process_imbe7200x4400_frame(
    imbe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrame:
    """Full IMBE 7200x4400 frame processing returning 160 int16 PCM samples."""
    float_buf, imbe_d, errs, errs2, status = process_imbe7200x4400_frame_f(
        imbe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedFrame(float_to_short(float_buf), imbe_d, errs, errs2, status)


class Imbe7200x4400Decoder(BaseMbeDecoder):
    """Stateful IMBE 7200x4400 (P25 Phase 1) decoder."""

    _frame_processor_f = staticmethod(process_imbe7200x4400_frame_f)
    _data_processor_f = staticmethod(process_imbe4400_data_f)

    # Backward-compatible aliases.
    decode_imbe_d = BaseMbeDecoder.decode_data
    decode_imbe_d_f = BaseMbeDecoder.decode_data_f
