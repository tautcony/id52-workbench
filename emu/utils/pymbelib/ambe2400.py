"""AMBE-2400 / AMBE-3600x2400 (D-STAR) pure-Python codec."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
import random
from typing import Literal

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
from .mbe import MbeParms, float_to_short

DSTAR_FRAME_BYTES = 9

# Tone index lookup tables for bits 5-7 of AMBE-2400 tone frames.
_T7_TAB = (1, 0, 0, 0, 0, 1, 1, 1)
_T6_TAB = (0, 0, 0, 1, 1, 1, 1, 0)
_T5_TAB = (0, 0, 1, 0, 1, 1, 0, 1)

# Declarative bit-index tables for AMBE-2400 49-bit `ambe_d` vectors (MSB-first).
_B0_BITS = (0, 1, 2, 3, 4, 5, 48)
_B1_BITS = (38, 39, 40, 41)
_B2_BITS = (6, 7, 8, 9, 42, 43)
_B3_BITS = (10, 11, 12, 13, 14, 15, 16, 44, 45)
_B4_BITS = (17, 18, 19, 20, 21, 46, 47)
_B5_BITS = (22, 23, 25, 26)
_B6_BITS = (27, 28, 29, 30)
_B7_BITS = (31, 32, 33, 34)
_B8_BITS = (35, 36, 37)

_TONE_DEF_BITS = (6, 7, 8)
_TONE_B1_LOW_BITS = (9, 42, 43, 10, 11)
_TONE_B2_BITS = (12, 13, 14, 15, 16, 44, 45, 17)

# Canonical 72-bit D-STAR air-interface interleaving map: bit_pos -> (row, col).
_DSTAR_BIT_MAP: tuple[tuple[int, int], ...] = tuple(
    coord
    for j in range(23, -1, -1)
    for coord in (
        ((0, j),)
        + (((1, j - 1),) if j > 0 else ())
        + (
            ((2, j - 13),)
            if j >= 13
            else (((3, j),) if j >= 1 else ((3, 13), (3, 0)))
        )
    )
)

# Precomputed block IDCT cosine tables for AMBE-2400 Ci,k -> Tl (k > 6 is always 0.0).
_IDCT_BLOCK_COS: dict[int, tuple[tuple[float, ...], ...]] = {
    ji: build_idct_cos_table(ji, max_k=6)
    for ji in {v for row in AMBE_PLUS_LMPRBL for v in row if v > 0}
}

# Re-export shared AMBE-3600 framing helpers under their historical names.
ecc_ambe3600x2400_c0 = ecc_ambe3600_c0
demodulate_ambe3600x2400_data = demodulate_ambe3600_data
modulate_ambe3600x2400_data = demodulate_ambe3600_data
ecc_ambe3600x2400_data = ecc_ambe3600_data
pack_ambe3600x2400_frame = pack_ambe3600_frame


@dataclass(frozen=True, slots=True)
class ToneInfo:
    """Decoded AMBE-2400 tone frame metadata."""

    index: int
    volume: int
    kind: Literal["single", "dual", "invalid"]
    frequency_hz: float | None = None


def unpack_dstar_bytes(frame_bytes: bytes) -> list[list[int]]:
    """Unpack a 9-byte (72-bit) D-STAR AMBE-3600x2400 frame into ``ambe_fr[4][24]``.

    Args:
        frame_bytes: Raw 9-byte air-interface frame.

    Returns:
        Deinterleaved ``4x24`` bit matrix.

    Raises:
        ValueError: If ``len(frame_bytes) != 9``.
    """
    if len(frame_bytes) != DSTAR_FRAME_BYTES:
        raise ValueError(
            f"D-STAR AMBE frame must be {DSTAR_FRAME_BYTES} bytes (72 bits), got {len(frame_bytes)}"
        )

    ambe_fr = [[0] * 24 for _ in range(4)]
    bits = ((byte >> shift) & 1 for byte in frame_bytes for shift in range(7, -1, -1))
    for bit, (row, col) in zip(bits, _DSTAR_BIT_MAP, strict=False):
        ambe_fr[row][col] = bit
    return ambe_fr


def pack_dstar_bytes(ambe_fr: Sequence[Sequence[int]]) -> bytes:
    """Pack ``ambe_fr[4][24]`` into a 9-byte (72-bit) D-STAR AMBE-3600x2400 frame.

    Args:
        ambe_fr: Interleaved ``4x24`` bit matrix.

    Returns:
        Packed 9-byte air-interface frame.
    """
    bits = [ambe_fr[row][col] & 1 for row, col in _DSTAR_BIT_MAP]
    out = bytearray(DSTAR_FRAME_BYTES)
    for byte_idx in range(DSTAR_FRAME_BYTES):
        val = 0
        offset = byte_idx * 8
        for bit in bits[offset : offset + 8]:
            val = (val << 1) | bit
        out[byte_idx] = val
    return bytes(out)


def decode_tone_info(ambe_d: Sequence[int]) -> ToneInfo:
    """Parse tone index, volume, and kind from a 49-bit AMBE-2400 tone frame.

    Args:
        ambe_d: Unframed 49-bit AMBE-2400 data vector.

    Returns:
        :class:`ToneInfo` with ``kind`` in ``{"single", "dual", "invalid"}``
        and ``frequency_hz`` populated for single tones.
    """
    def_idx = extract_bits(ambe_d, _TONE_DEF_BITS)
    b1 = (
        (_T7_TAB[def_idx] << 7)
        | (_T6_TAB[def_idx] << 6)
        | (_T5_TAB[def_idx] << 5)
        | extract_bits(ambe_d, _TONE_B1_LOW_BITS)
    )
    b2 = extract_bits(ambe_d, _TONE_B2_BITS)
    if 5 <= b1 <= 122:
        return ToneInfo(index=b1, volume=b2, kind="single", frequency_hz=b1 * 31.25)
    if 128 <= b1 <= 163:
        return ToneInfo(index=b1, volume=b2, kind="dual")
    return ToneInfo(index=b1, volume=b2, kind="invalid")


def decode_ambe2400_parms(
    ambe_d: Sequence[int], cur_mp: MbeParms, prev_mp: MbeParms
) -> FrameStatus:
    """Decode a 49-bit AMBE-2400 data vector into MBE vocoder parameters.

    Args:
        ambe_d: Unframed bit sequence of length >= 49.
        cur_mp: Destination current-frame :class:`MbeParms` updated in-place.
        prev_mp: Previous-frame :class:`MbeParms` (extended/clamped if needed).

    Returns:
        :class:`FrameStatus.VOICE` or :class:`FrameStatus.TONE`.

    Raises:
        ValueError: If ``len(ambe_d) < 49``.
    """
    if len(ambe_d) < AMBE_DATA_BITS:
        raise ValueError(f"Expected {AMBE_DATA_BITS} bits in ambe_d, got {len(ambe_d)}")

    cur_mp.repeat = prev_mp.repeat
    b0 = extract_bits(ambe_d, _B0_BITS)

    if (b0 & 0x7E) == 0x7E:
        if decode_tone_info(ambe_d).kind == "invalid":
            cur_mp.w0 = (2.0 * math.pi) / 32.0
            cur_mp.L = 14
            cur_mp.Vl[1:15] = [0] * 14
        return FrameStatus.TONE

    f0 = 2.0 ** (-4.311767578125 - (2.1336e-2 * (b0 + 0.5)))
    w0 = f0 * (2.0 * math.pi)
    cur_mp.w0 = w0
    unvc = 0.2046 / math.sqrt(w0)

    L = AMBE_PLUS_L_TABLE[b0]
    cur_mp.L = L

    vuv_row = AMBE_PLUS_VUV[extract_bits(ambe_d, _B1_BITS)]
    cur_Vl = cur_mp.Vl
    scale_f0 = 16.0 * f0
    for l in range(1, L + 1):
        cur_Vl[l] = vuv_row[int(l * scale_f0)]

    cur_mp.gamma = AMBE_PLUS_DG[extract_bits(ambe_d, _B2_BITS)] + (0.5 * prev_mp.gamma)

    hocs = (
        AMBE_PLUS_HOC_B5[extract_bits(ambe_d, _B5_BITS)],
        AMBE_PLUS_HOC_B6[extract_bits(ambe_d, _B6_BITS)],
        AMBE_PLUS_HOC_B7[extract_bits(ambe_d, _B7_BITS)],
        AMBE_PLUS_HOC_B8[extract_bits(ambe_d, _B8_BITS) << 1],
    )
    Tl, sum42 = compute_ambe_spectral_residuals(
        AMBE_PLUS_PRBA24[extract_bits(ambe_d, _B3_BITS)],
        AMBE_PLUS_PRBA58[extract_bits(ambe_d, _B4_BITS)],
        hocs,
        AMBE_PLUS_LMPRBL[L],
        _IDCT_BLOCK_COS,
        L,
    )
    update_ambe_log2_amplitudes(cur_mp, prev_mp, Tl, sum42, unvc)
    return FrameStatus.VOICE


def process_ambe2400_data_f(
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
        decode_ambe2400_parms,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )


def process_ambe2400_data(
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
    float_buf, status = process_ambe2400_data_f(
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


def process_ambe3600x2400_frame_f(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrameFloat:
    """Full AMBE-3600x2400 frame processing (C0 ECC -> demod -> C1 ECC -> synthesis)."""
    return process_ambe_frame_f(
        ambe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        decode_ambe2400_parms,
        uvquality=uvquality,
        rng=rng,
    )


def process_ambe3600x2400_frame(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrame:
    """Full AMBE-3600x2400 frame processing returning 160 int16 PCM samples."""
    return process_ambe_frame(
        ambe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        decode_ambe2400_parms,
        uvquality=uvquality,
        rng=rng,
    )


class Ambe2400Decoder(BaseMbeDecoder):
    """Stateful AMBE-2400 / AMBE-3600x2400 (D-STAR) decoder."""

    _frame_processor_f = staticmethod(process_ambe3600x2400_frame_f)
    _data_processor_f = staticmethod(process_ambe2400_data_f)

    # Backward-compatible aliases.
    decode_ambe_d = BaseMbeDecoder.decode_data
    decode_ambe_d_f = BaseMbeDecoder.decode_data_f

    def decode_dstar_bytes(self, frame_bytes: bytes) -> DecodedFrame:
        """Decode a 9-byte (72-bit) D-STAR AMBE frame into 160 int16 PCM samples."""
        return self.decode_frame(unpack_dstar_bytes(frame_bytes))
