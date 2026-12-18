"""AMBE-2400 / AMBE-3600x2400 (D-STAR) pure-Python codec."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
import math
import random
from typing import Literal, NamedTuple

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

AMBE_DATA_BITS = 49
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


class FrameStatus(IntEnum):
    """Parameter-decoding classification compatible with mbelib return codes."""

    VOICE = 0
    ERROR = 2
    TONE = 3


class DecodedData(NamedTuple):
    """Decoded 160-sample audio frame and status string (tuple-unpackable)."""

    samples: list[int]
    status: str


class DecodedDataFloat(NamedTuple):
    """Decoded 160-sample float audio frame and status string (tuple-unpackable)."""

    samples: list[float]
    status: str


class DecodedFrame(NamedTuple):
    """Full AMBE-3600x2400 decode result (tuple-unpackable)."""

    samples: list[int]
    bits: list[int]
    c0_errors: int
    total_errors: int
    status: str


class DecodedFrameFloat(NamedTuple):
    """Full AMBE-3600x2400 float decode result (tuple-unpackable)."""

    samples: list[float]
    bits: list[int]
    c0_errors: int
    total_errors: int
    status: str


@dataclass(frozen=True, slots=True)
class ToneInfo:
    """Decoded AMBE-2400 tone frame metadata."""

    index: int
    volume: int
    kind: Literal["single", "dual", "invalid"]
    frequency_hz: float | None = None


def _extract_bits(bits: Sequence[int], indices: tuple[int, ...]) -> int:
    """Gather bits at `indices` (MSB-first) into an unsigned integer."""
    value = 0
    for idx in indices:
        value = (value << 1) | (bits[idx] & 1)
    return value


def ecc_ambe3600x2400_c0(ambe_fr: list[list[int]]) -> int:
    """Apply Golay(23,12) error correction to C0 of an AMBE-3600x2400 frame in-place."""
    out_bits, errs = golay2312(ambe_fr[0][1:24])
    ambe_fr[0][1:24] = out_bits
    return errs


def demodulate_ambe3600x2400_data(ambe_fr: list[list[int]]) -> None:
    """Demodulate (or modulate, as XOR is involutive) C1 using the C0-seeded PRNG."""
    c0_data = 0
    for bit in reversed(ambe_fr[0][12:24]):
        c0_data = (c0_data << 1) | (bit & 1)

    state = (16 * c0_data) & 0xFFFF
    c1 = ambe_fr[1]
    for j in range(22, -1, -1):
        state = (173 * state + 13849) & 0xFFFF
        c1[j] = (c1[j] & 1) ^ (state >> 15)


# XOR modulation is identical to demodulation.
modulate_ambe3600x2400_data = demodulate_ambe3600x2400_data


def ecc_ambe3600x2400_data(ambe_fr: list[list[int]]) -> tuple[list[int], int]:
    """Extract 49-bit `ambe_d` from `ambe_fr[4][24]`, applying Golay(23,12) to C1."""
    c0_bits = [b & 1 for b in reversed(ambe_fr[0][12:24])]
    gout, errs = golay2312(ambe_fr[1][:23])
    c1_bits = list(reversed(gout[11:23]))
    c2_bits = [b & 1 for b in reversed(ambe_fr[2][:11])]
    c3_bits = [b & 1 for b in reversed(ambe_fr[3][:14])]
    return [*c0_bits, *c1_bits, *c2_bits, *c3_bits], errs


def pack_ambe3600x2400_frame(ambe_d: Sequence[int]) -> list[list[int]]:
    """Channel-encode 49-bit `ambe_d` into an AMBE-3600x2400 `ambe_fr[4][24]` frame."""
    if len(ambe_d) != AMBE_DATA_BITS:
        raise ValueError(f"Expected {AMBE_DATA_BITS} bits in ambe_d, got {len(ambe_d)}")

    ambe_fr = [[0] * 24 for _ in range(4)]
    ambe_fr[0][:] = golay2412_encode(ambe_d[0:12])
    ambe_fr[1][:23] = golay2312_encode(ambe_d[12:24])
    modulate_ambe3600x2400_data(ambe_fr)
    ambe_fr[2][:11] = [b & 1 for b in reversed(ambe_d[24:35])]
    ambe_fr[3][:14] = [b & 1 for b in reversed(ambe_d[35:49])]
    return ambe_fr


def unpack_dstar_bytes(frame_bytes: bytes) -> list[list[int]]:
    """Unpack a 9-byte (72-bit) D-STAR AMBE-3600x2400 frame into `ambe_fr[4][24]`."""
    if len(frame_bytes) != DSTAR_FRAME_BYTES:
        raise ValueError(
            f"D-STAR AMBE frame must be {DSTAR_FRAME_BYTES} bytes (72 bits), got {len(frame_bytes)}"
        )

    ambe_fr = [[0] * 24 for _ in range(4)]
    bits = ((byte >> shift) & 1 for byte in frame_bytes for shift in range(7, -1, -1))
    for bit, (row, col) in zip(bits, _DSTAR_BIT_MAP):
        ambe_fr[row][col] = bit
    return ambe_fr


def pack_dstar_bytes(ambe_fr: Sequence[Sequence[int]]) -> bytes:
    """Pack `ambe_fr[4][24]` into a 9-byte (72-bit) D-STAR AMBE-3600x2400 frame."""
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
    """Parse tone index and volume from a 49-bit AMBE-2400 tone frame."""
    def_idx = _extract_bits(ambe_d, _TONE_DEF_BITS)
    b1 = (
        (_T7_TAB[def_idx] << 7)
        | (_T6_TAB[def_idx] << 6)
        | (_T5_TAB[def_idx] << 5)
        | _extract_bits(ambe_d, _TONE_B1_LOW_BITS)
    )
    b2 = _extract_bits(ambe_d, _TONE_B2_BITS)
    if 5 <= b1 <= 122:
        return ToneInfo(index=b1, volume=b2, kind="single", frequency_hz=b1 * 31.25)
    if 128 <= b1 <= 163:
        return ToneInfo(index=b1, volume=b2, kind="dual")
    return ToneInfo(index=b1, volume=b2, kind="invalid")


def _compute_spectral_residuals(
    ambe_d: Sequence[int], L: int
) -> tuple[list[float], float]:
    """Decode PRBA/HOC vectors and run precomputed IDCTs to produce `Tl[1..L]` and its sum."""
    g2, g3, g4 = AMBE_PLUS_PRBA24[_extract_bits(ambe_d, _B3_BITS)]
    g5, g6, g7, g8 = AMBE_PLUS_PRBA58[_extract_bits(ambe_d, _B4_BITS)]

    # 8-point IDCT (Gm[1] == 0.0)
    r1, r2, r3, r4, r5, r6, r7, r8 = (
        g2 * c2 + g3 * c3 + g4 * c4 + g5 * c5 + g6 * c6 + g7 * c7 + g8 * c8
        for c2, c3, c4, c5, c6, c7, c8 in _IDCT8_COS
    )

    b5 = _extract_bits(ambe_d, _B5_BITS)
    b6 = _extract_bits(ambe_d, _B6_BITS)
    b7 = _extract_bits(ambe_d, _B7_BITS)
    b8 = _extract_bits(ambe_d, _B8_BITS) << 1

    rconst = _RCONST
    blocks = (
        (0.5 * (r1 + r2), rconst * (r1 - r2), AMBE_PLUS_HOC_B5[b5]),
        (0.5 * (r3 + r4), rconst * (r3 - r4), AMBE_PLUS_HOC_B6[b6]),
        (0.5 * (r5 + r6), rconst * (r5 - r6), AMBE_PLUS_HOC_B7[b7]),
        (0.5 * (r7 + r8), rconst * (r7 - r8), AMBE_PLUS_HOC_B8[b8]),
    )

    # Block IDCTs (k > 6 is always 0.0)
    Tl = [0.0] * (L + 1)
    l = 1
    sum42 = 0.0
    idct_block_cos = _IDCT_BLOCK_COS
    for ji, (c1_val, c2_val, hoc) in zip(AMBE_PLUS_LMPRBL[L], blocks):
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
                for cv, rv in zip(coeffs, row):
                    val += cv * rv
                Tl[l] = val
                sum42 += val
                l += 1

    return Tl, sum42


def _update_log2_amplitudes(
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    Tl: list[float],
    sum42: float,
    unvc: float,
) -> None:
    """Interpolate previous `log2Ml` and apply spectral residuals `Tl` into `cur_mp`."""
    L = cur_mp.L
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
    cur_Vl = cur_mp.Vl
    exp = math.exp
    for l in range(1, L + 1):
        log2_ml = Tl[l] + 0.65 * interp[l] + big_gamma
        cur_log2Ml[l] = log2_ml
        amp = exp(0.693 * log2_ml)
        cur_Ml[l] = amp if cur_Vl[l] == 1 else (unvc * amp)


def decode_ambe2400_parms(
    ambe_d: Sequence[int], cur_mp: MbeParms, prev_mp: MbeParms
) -> FrameStatus:
    """Decode 49-bit `ambe_d` into MBE parameters."""
    if len(ambe_d) < AMBE_DATA_BITS:
        raise ValueError(f"Expected {AMBE_DATA_BITS} bits in ambe_d, got {len(ambe_d)}")

    cur_mp.repeat = prev_mp.repeat
    b0 = _extract_bits(ambe_d, _B0_BITS)

    if (b0 & 0x7E) == 0x7E:
        if decode_tone_info(ambe_d).kind == "invalid":
            cur_mp.w0 = (2.0 * math.pi) / 32.0
            cur_mp.L = 14
            cur_mp.Vl[1:15] = [0] * 14
        return FrameStatus.TONE

    # Fundamental frequency f0, angular frequency w0, and harmonic count L
    f0 = 2.0 ** (-4.311767578125 - (2.1336e-2 * (b0 + 0.5)))
    w0 = f0 * (2.0 * math.pi)
    cur_mp.w0 = w0
    unvc = 0.2046 / math.sqrt(w0)

    L = AMBE_PLUS_L_TABLE[b0]
    cur_mp.L = L

    # Voiced / unvoiced band decisions
    vuv_row = AMBE_PLUS_VUV[_extract_bits(ambe_d, _B1_BITS)]
    cur_Vl = cur_mp.Vl
    scale_f0 = 16.0 * f0
    for l in range(1, L + 1):
        cur_Vl[l] = vuv_row[int(l * scale_f0)]

    # Gain vector
    cur_mp.gamma = AMBE_PLUS_DG[_extract_bits(ambe_d, _B2_BITS)] + (0.5 * prev_mp.gamma)

    # Spectral envelope IDCT + previous-frame log2 amplitude interpolation
    Tl, sum42 = _compute_spectral_residuals(ambe_d, L)
    _update_log2_amplitudes(cur_mp, prev_mp, Tl, sum42, unvc)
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
    err_chars = ["="] * errs2
    status = decode_ambe2400_parms(ambe_d, cur_mp, prev_mp)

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
    errs = ecc_ambe3600x2400_c0(ambe_fr)
    demodulate_ambe3600x2400_data(ambe_fr)
    ambe_d, c1_errs = ecc_ambe3600x2400_data(ambe_fr)
    errs2 = errs + c1_errs
    aout_buf, status = process_ambe2400_data_f(
        ambe_d,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedFrameFloat(aout_buf, ambe_d, errs, errs2, status)


def process_ambe3600x2400_frame(
    ambe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrame:
    """Full AMBE-3600x2400 frame processing returning 160 int16 PCM samples."""
    float_buf, ambe_d, errs, errs2, status = process_ambe3600x2400_frame_f(
        ambe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedFrame(float_to_short(float_buf), ambe_d, errs, errs2, status)


class Ambe2400Decoder:
    """Stateful AMBE-2400 / AMBE-3600x2400 (D-STAR) decoder."""

    def __init__(self, uvquality: int = 3, seed: int | None = None) -> None:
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
    ) -> DecodedDataFloat:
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
    ) -> DecodedData:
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
    ) -> DecodedFrameFloat:
        """Decode an `ambe_fr[4][24]` frame (non-destructively) into 160 float samples."""
        fr_copy = [list(row) for row in ambe_fr]
        return process_ambe3600x2400_frame_f(
            fr_copy,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_frame(self, ambe_fr: Sequence[Sequence[int]]) -> DecodedFrame:
        """Decode an `ambe_fr[4][24]` frame (non-destructively) into 160 int16 samples."""
        fr_copy = [list(row) for row in ambe_fr]
        return process_ambe3600x2400_frame(
            fr_copy,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_dstar_bytes(self, frame_bytes: bytes) -> DecodedFrame:
        """Decode a 9-byte (72-bit) D-STAR AMBE frame into 160 int16 PCM samples."""
        return self.decode_frame(unpack_dstar_bytes(frame_bytes))
