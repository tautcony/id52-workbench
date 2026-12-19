"""IMBE 7100x4400 (ProVoice) pure-Python codec."""

from __future__ import annotations

from collections.abc import Sequence
import random

from .common import (
    BaseMbeDecoder,
    DecodedData,
    DecodedDataFloat,
    DecodedFrame,
    DecodedFrameFloat,
    extract_bits,
    extract_int_msb,
    xor_prng_rows,
)
from .ecc import (
    golay2312,
    golay2312_encode,
    golay2412_encode,
    imbe7100x4400_hamming1511,
    imbe7100x4400_hamming1511_encode,
)
from .imbe7200x4400 import IMBE_DATA_BITS, process_imbe4400_data_f
from .mbe import MbeParms, float_to_short

_B0_7100_BITS = (1, 2, 3, 4, 5, 6, 86, 87)
_IMBE7100_PRNG_ROWS = ((1, 24), (2, 23), (3, 23), (4, 15), (5, 15))

# Precomputed K(b0) for bit rearrangement in convert_imbe7100_to_7200 (0..255).
_K_BY_B0: tuple[int, ...] = tuple(
    (L + 2) // 3 if L < 37 else 12
    for L in (
        int(0.9254 * int(((b0 + 39.5) / 4.0) + 0.25)) for b0 in range(256)
    )
)


def ecc_imbe7100x4400_c0(imbe_fr: list[list[int]]) -> int:
    """Apply shortened Golay(23,12) error correction to C0 of an IMBE 7100x4400 frame in-place."""
    out_bits, errs = golay2312([*(b & 1 for b in imbe_fr[0][1:19]), 0, 0, 0, 0, 0])
    imbe_fr[0][1:19] = out_bits[:18]
    return errs


def demodulate_imbe7100x4400_data(imbe_fr: list[list[int]]) -> None:
    """Demodulate (or modulate) C1..C5 using the 7-bit C0-seeded PRNG in-place."""
    seed = extract_int_msb(reversed(imbe_fr[0][12:19]))
    xor_prng_rows(imbe_fr, seed, _IMBE7100_PRNG_ROWS)


modulate_imbe7100x4400_data = demodulate_imbe7100x4400_data


def ecc_imbe7100x4400_data(imbe_fr: list[list[int]]) -> tuple[list[int], int]:
    """Extract 88-bit `imbe_d` from `imbe_fr[7][24]` (ProVoice layout)."""
    imbe_d = [b & 1 for b in reversed(imbe_fr[0][12:19])]

    gout, errs = golay2312(imbe_fr[1][1:24])
    imbe_d.extend(reversed(gout[11:23]))

    for i in range(2, 4):
        gout, g_errs = golay2312(imbe_fr[i][:23])
        errs += g_errs
        imbe_d.extend(reversed(gout[11:23]))

    for i in range(4, 6):
        hout, h_errs = imbe7100x4400_hamming1511(imbe_fr[i][:15])
        errs += h_errs
        imbe_d.extend(reversed(hout[4:15]))

    imbe_d.extend(b & 1 for b in reversed(imbe_fr[6][:23]))
    return imbe_d, errs


def convert_imbe7100_to_7200(imbe_d: list[int]) -> list[int]:
    """Rearrange an 88-bit IMBE 7100x4400 vector into IMBE 7200x4400 layout in-place.

    Args:
        imbe_d: Mutable list containing at least 88 IMBE-7100 data bits.

    Returns:
        The same ``imbe_d`` list updated in-place with IMBE-7200 bit order.

    Raises:
        ValueError: If ``len(imbe_d) < 88``.
    """
    if len(imbe_d) < IMBE_DATA_BITS:
        raise ValueError(f"Expected {IMBE_DATA_BITS} bits in imbe_d, got {len(imbe_d)}")

    K = _K_BY_B0[extract_bits(imbe_d, _B0_7100_BITS)]

    src = [b & 1 for b in imbe_d[:IMBE_DATA_BITS]]
    imbe_d[:IMBE_DATA_BITS] = [
        *src[1:42],
        *src[44 + K : 51 + K],
        *src[44 : 44 + K],
        src[42],
        src[43],
        *src[51 + K : 88],
        src[0],
    ]
    return imbe_d


def pack_imbe7100x4400_frame(imbe_d: Sequence[int]) -> list[list[int]]:
    """Channel-encode 88-bit IMBE 7100x4400 `imbe_d` into `imbe_fr[7][24]`."""
    if len(imbe_d) != IMBE_DATA_BITS:
        raise ValueError(f"Expected {IMBE_DATA_BITS} bits in imbe_d, got {len(imbe_d)}")

    imbe_fr = [[0] * 24 for _ in range(7)]

    c0_g23 = golay2312_encode([0, 0, 0, 0, 0, *(b & 1 for b in imbe_d[0:7])])
    imbe_fr[0][0] = sum(c0_g23[:18]) & 1
    imbe_fr[0][1:19] = c0_g23[:18]

    imbe_fr[1][:] = golay2412_encode(imbe_d[7:19])

    for idx, i in enumerate(range(2, 4)):
        imbe_fr[i][:23] = golay2312_encode(imbe_d[19 + idx * 12 : 19 + (idx + 1) * 12])

    for idx, i in enumerate(range(4, 6)):
        imbe_fr[i][:15] = imbe7100x4400_hamming1511_encode(
            imbe_d[43 + idx * 11 : 43 + (idx + 1) * 11]
        )

    imbe_fr[6][:23] = [b & 1 for b in reversed(imbe_d[65:88])]
    modulate_imbe7100x4400_data(imbe_fr)
    return imbe_fr


def process_imbe7100x4400_frame_f(
    imbe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrameFloat:
    """Full IMBE 7100x4400 frame processing (C0 ECC -> demod -> C1..C5 ECC -> 7100->7200 -> synthesis)."""
    errs = ecc_imbe7100x4400_c0(imbe_fr)
    demodulate_imbe7100x4400_data(imbe_fr)
    imbe_d, data_errs = ecc_imbe7100x4400_data(imbe_fr)
    errs2 = errs + data_errs
    convert_imbe7100_to_7200(imbe_d)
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


def process_imbe7100x4400_frame(
    imbe_fr: list[list[int]],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedFrame:
    """Full IMBE 7100x4400 frame processing returning 160 int16 PCM samples."""
    float_buf, imbe_d, errs, errs2, status = process_imbe7100x4400_frame_f(
        imbe_fr,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        uvquality=uvquality,
        rng=rng,
    )
    return DecodedFrame(float_to_short(float_buf), imbe_d, errs, errs2, status)


def process_imbe7100_data_f(
    imbe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedDataFloat:
    """Decode unframed 88-bit IMBE 7100x4400 `imbe_d` into 160 float samples."""
    data_copy = list(imbe_d)
    convert_imbe7100_to_7200(data_copy)
    return process_imbe4400_data_f(
        data_copy,
        cur_mp,
        prev_mp,
        prev_mp_enhanced,
        errs=errs,
        errs2=errs2,
        uvquality=uvquality,
        rng=rng,
    )


def process_imbe7100_data(
    imbe_d: Sequence[int],
    cur_mp: MbeParms,
    prev_mp: MbeParms,
    prev_mp_enhanced: MbeParms,
    errs: int = 0,
    errs2: int = 0,
    uvquality: int = 3,
    rng: random.Random | None = None,
) -> DecodedData:
    """Decode unframed 88-bit IMBE 7100x4400 `imbe_d` into 160 int16 PCM samples."""
    float_buf, status = process_imbe7100_data_f(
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


class Imbe7100x4400Decoder(BaseMbeDecoder):
    """Stateful IMBE 7100x4400 (ProVoice) decoder."""

    _frame_processor_f = staticmethod(process_imbe7100x4400_frame_f)
    _data_processor_f = staticmethod(process_imbe7100_data_f)

    # Backward-compatible aliases matching Imbe7200x4400Decoder.
    decode_imbe_d = BaseMbeDecoder.decode_data
    decode_imbe_d_f = BaseMbeDecoder.decode_data_f
