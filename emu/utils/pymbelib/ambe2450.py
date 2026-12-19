"""AMBE-2450 / AMBE-3600x2450 (AMBE+2: DMR, P25 Phase 2, NXDN, YSF) pure-Python codec."""

from __future__ import annotations

from collections.abc import Sequence
import math
import random

from ._ambe_common import (
    AMBE_DATA_BITS,
    compute_ambe_spectral_residuals,
    demodulate_ambe3600_data,
    ecc_ambe3600_c0,
    ecc_ambe3600_data,
    pack_ambe3600_frame,
    process_ambe_data_f,
    process_ambe_frame,
    process_ambe_frame_f,
    update_ambe_log2_amplitudes,
)
from .ambe2450_const import (
    AMBE_DG,
    AMBE_HOC_B5,
    AMBE_HOC_B6,
    AMBE_HOC_B7,
    AMBE_HOC_B8,
    AMBE_L_TABLE,
    AMBE_LMPRBL,
    AMBE_PRBA24,
    AMBE_PRBA58,
    AMBE_VUV,
    AMBE_W0_TABLE,
)
from .common import (
    BaseMbeDecoder,
    DecodedData,
    DecodedDataFloat,
    DecodedFrame,
    DecodedFrameFloat,
    FrameStatus,
    build_idct_cos_table,
    extract_bits,
)
from .mbe import MbeParms, float_to_short

# Declarative bit-index tables for AMBE-2450 49-bit `ambe_d` vectors (MSB-first).
_B0_BITS = (0, 1, 2, 3, 37, 38, 39)
_B1_BITS = (4, 5, 6, 7, 35)
_B2_BITS = (8, 9, 10, 11, 36)
_B3_BITS = (12, 13, 14, 15, 16, 17, 18, 19, 40)
_B4_BITS = (20, 21, 22, 23, 41, 42, 43)
_B5_BITS = (24, 25, 26, 27, 44)
_B6_BITS = (28, 29, 30, 45)
_B7_BITS = (31, 32, 33, 46)
_B8_BITS = (34, 47, 48)

# Precomputed block IDCT cosine tables for AMBE-2450 Ci,k -> Tl (k > 6 is always 0.0).
_IDCT_BLOCK_COS: dict[int, tuple[tuple[float, ...], ...]] = {
    ji: build_idct_cos_table(ji, max_k=6)
    for ji in {v for row in AMBE_LMPRBL for v in row if v > 0}
}

# Re-export shared AMBE-3600 framing helpers under their historical names.
ecc_ambe3600x2450_c0 = ecc_ambe3600_c0
demodulate_ambe3600x2450_data = demodulate_ambe3600_data
modulate_ambe3600x2450_data = demodulate_ambe3600_data
ecc_ambe3600x2450_data = ecc_ambe3600_data
pack_ambe3600x2450_frame = pack_ambe3600_frame


def decode_ambe2450_parms(
    ambe_d: Sequence[int], cur_mp: MbeParms, prev_mp: MbeParms
) -> FrameStatus:
    """Decode a 49-bit AMBE-2450 (AMBE+2) data vector into MBE vocoder parameters.

    Args:
        ambe_d: Unframed bit sequence of length >= 49.
        cur_mp: Destination current-frame :class:`MbeParms` updated in-place.
        prev_mp: Previous-frame :class:`MbeParms` (extended/clamped if needed).

    Returns:
        :class:`FrameStatus.VOICE`, :class:`FrameStatus.ERROR` (``b0`` in
        ``120..123``), or :class:`FrameStatus.TONE` (``b0`` in ``126..127``).

    Raises:
        ValueError: If ``len(ambe_d) < 49``.
    """
    if len(ambe_d) < AMBE_DATA_BITS:
        raise ValueError(f"Expected {AMBE_DATA_BITS} bits in ambe_d, got {len(ambe_d)}")

    cur_mp.repeat = prev_mp.repeat
    b0 = extract_bits(ambe_d, _B0_BITS)

    if 120 <= b0 <= 123:
        return FrameStatus.ERROR
    if b0 in (126, 127):
        return FrameStatus.TONE

    if b0 in (124, 125):
        w0 = (2.0 * math.pi) / 32.0
        L = 14
        cur_mp.w0 = w0
        cur_mp.L = L
        cur_mp.Vl[1:15] = [0] * 14
    else:
        f0 = AMBE_W0_TABLE[b0]
        w0 = f0 * (2.0 * math.pi)
        L = AMBE_L_TABLE[b0]
        cur_mp.w0 = w0
        cur_mp.L = L

        vuv_row = AMBE_VUV[extract_bits(ambe_d, _B1_BITS)]
        cur_Vl = cur_mp.Vl
        scale_f0 = 16.0 * f0
        for l in range(1, L + 1):
            cur_Vl[l] = vuv_row[int(l * scale_f0)]

    unvc = 0.2046 / math.sqrt(w0)
    cur_mp.gamma = AMBE_DG[extract_bits(ambe_d, _B2_BITS)] + (0.5 * prev_mp.gamma)

    hocs = (
        AMBE_HOC_B5[extract_bits(ambe_d, _B5_BITS)],
        AMBE_HOC_B6[extract_bits(ambe_d, _B6_BITS)],
        AMBE_HOC_B7[extract_bits(ambe_d, _B7_BITS)],
        AMBE_HOC_B8[extract_bits(ambe_d, _B8_BITS)],
    )
    Tl, sum42 = compute_ambe_spectral_residuals(
        AMBE_PRBA24[extract_bits(ambe_d, _B3_BITS)],
        AMBE_PRBA58[extract_bits(ambe_d, _B4_BITS)],
        hocs,
        AMBE_LMPRBL[L],
        _IDCT_BLOCK_COS,
        L,
    )
    update_ambe_log2_amplitudes(cur_mp, prev_mp, Tl, sum42, unvc)
    return FrameStatus.VOICE


def process_ambe2450_data_f(
    ambe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedDataFloat:
    """Decode 49-bit `ambe_d` and synthesize 160 float audio samples."""
    return process_ambe_data_f(
        ambe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        decode_ambe2450_parms,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )


def process_ambe2450_data(
    ambe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedData:
    """Decode 49-bit `ambe_d` and synthesize 160 int16 PCM samples."""
    float_buf, status = process_ambe2450_data_f(
        ambe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedData(float_to_short(float_buf), status)


def process_ambe3600x2450_frame_f(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrameFloat:
    """Full AMBE-3600x2450 frame processing (C0 ECC -> demod -> C1 ECC -> synthesis)."""
    return process_ambe_frame_f(
        ambe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        decode_ambe2450_parms,
        uvquality=uvquality,
        rng=rng,
    )


def process_ambe3600x2450_frame(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrame:
    """Full AMBE-3600x2450 frame processing returning 160 int16 PCM samples."""
    return process_ambe_frame(
        ambe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        decode_ambe2450_parms,
        uvquality=uvquality,
        rng=rng,
    )


class Ambe2450Decoder(BaseMbeDecoder):
    """Stateful AMBE-2450 / AMBE-3600x2450 (AMBE+2) decoder."""

    _frame_processor_f = staticmethod(process_ambe3600x2450_frame_f)
    _data_processor_f = staticmethod(process_ambe2450_data_f)

    # Backward-compatible aliases.
    decode_ambe_d = BaseMbeDecoder.decode_data
    decode_ambe_d_f = BaseMbeDecoder.decode_data_f
