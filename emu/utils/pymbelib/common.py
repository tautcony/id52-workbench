"""Shared types, bit/PRNG helpers, IDCT builders, and base decoder for MBE codecs."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from enum import IntEnum
import math
import random
from typing import NamedTuple

from .mbe import MbeParms, float_to_short, init_mbe_parms


class FrameStatus(IntEnum):
    """Parameter-decoding classification compatible with mbelib return codes."""

    VOICE = 0
    ERROR = 2
    TONE = 3


class DecodedData(NamedTuple):
    """Decoded 160-sample int16 audio frame and status string (tuple-unpackable)."""

    samples: list[int]
    status: str


class DecodedDataFloat(NamedTuple):
    """Decoded 160-sample float audio frame and status string (tuple-unpackable)."""

    samples: list[float]
    status: str


class DecodedFrame(NamedTuple):
    """Full frame decode result returning int16 PCM samples (tuple-unpackable)."""

    samples: list[int]
    bits: list[int]
    c0_errors: int
    total_errors: int
    status: str


class DecodedFrameFloat(NamedTuple):
    """Full frame decode result returning float PCM samples (tuple-unpackable)."""

    samples: list[float]
    bits: list[int]
    c0_errors: int
    total_errors: int
    status: str


def extract_bits(bits: Sequence[int], indices: tuple[int, ...]) -> int:
    """Gather bits at `indices` (MSB-first) into an unsigned integer."""
    value = 0
    for idx in indices:
        value = (value << 1) | (bits[idx] & 1)
    return value


def extract_int_msb(bits: Iterable[int]) -> int:
    """Pack a sequence of bits (MSB-first) into an unsigned integer."""
    value = 0
    for bit in bits:
        value = (value << 1) | (bit & 1)
    return value


def xor_prng_rows(
    frame: list[list[int]],
    seed: int,
    row_widths: tuple[tuple[int, int], ...],
) -> None:
    """XOR rows of `frame` in-place with the mbelib LCG pseudo-random bit stream.

    Each entry in `row_widths` is `(row_index, bit_count)` scanned from MSB to LSB.
    """
    state = (16 * seed) & 0xFFFF
    for row_idx, width in row_widths:
        row = frame[row_idx]
        for j in range(width - 1, -1, -1):
            state = (173 * state + 13849) & 0xFFFF
            row[j] = (row[j] & 1) ^ (state >> 15)


def build_idct_cos_table(
    size: int,
    *,
    start_k: int = 1,
    max_k: int | None = None,
) -> tuple[tuple[float, ...], ...]:
    """Precompute scaled IDCT cosine rows for transform length `size`."""
    end_k = size if max_k is None else min(size, max_k)
    return tuple(
        tuple(
            (1.0 if k == 1 else 2.0)
            * math.cos((math.pi * (k - 1) * (j - 0.5)) / size)
            for k in range(start_k, end_k + 1)
        )
        for j in range(1, size + 1)
    )


def interpolate_prev_log2_ml(
    cur_mp: MbeParms, prev_mp: MbeParms, *, copy_zero: bool = True
) -> tuple[list[float], float]:
    """Extend `prev_mp` when `L > prev_L` and linearly interpolate `prev_mp.log2Ml`.

    Returns `(interp, sum_interp)` where `interp[1..L]` holds the interpolated
    values and `sum_interp` is their sum. Set `copy_zero=False` for IMBE, which
    keeps `prev_mp.log2Ml[0]` unchanged (matching C `imbe7200x4400.c`).
    """
    L = cur_mp.L
    prev_L = prev_mp.L
    prev_Ml = prev_mp.Ml
    prev_log2Ml = prev_mp.log2Ml

    if prev_L < L:
        last_m = prev_Ml[prev_L]
        last_log2m = prev_log2Ml[prev_L]
        for l in range(prev_L + 1, L + 1):
            prev_Ml[l] = last_m
            prev_log2Ml[l] = last_log2m
    if copy_zero:
        prev_log2Ml[0] = prev_log2Ml[1]
        prev_Ml[0] = prev_Ml[1]

    interp = [0.0] * (L + 1)
    sum_interp = 0.0
    ratio_l = prev_L / L
    max_k = len(prev_log2Ml) - 1
    for l in range(1, L + 1):
        flok = ratio_l * l
        intk = int(flok)
        delta = flok - intk
        next_k = intk + 1 if intk < max_k else max_k
        v = ((1.0 - delta) * prev_log2Ml[intk]) + (delta * prev_log2Ml[next_k])
        interp[l] = v
        sum_interp += v

    return interp, sum_interp


class BaseMbeDecoder:
    """Unified stateful decoder interface shared by all AMBE and IMBE codecs.

    Subclasses bind ``_frame_processor_f`` and ``_data_processor_f`` to the
    corresponding codec implementations while maintaining three internal
    :class:`MbeParms` state buffers across frames.
    """

    _frame_processor_f: Callable[..., DecodedFrameFloat]
    _data_processor_f: Callable[..., DecodedDataFloat]

    def __init__(self, uvquality: int = 3, seed: int | None = None) -> None:
        """Initialize decoder state.

        Args:
            uvquality: Unvoiced synthesis quality factor (valid range ``1..64``;
                out-of-range values fall back to ``3``).
            seed: Optional RNG seed for reproducible unvoiced noise synthesis.
        """
        self.uvquality = uvquality
        self.rng = random.Random(seed) if seed is not None else None
        self.cur_mp = MbeParms()
        self.prev_mp = MbeParms()
        self.prev_mp_enhanced = MbeParms()
        self.reset()

    def reset(self) -> None:
        """Reset all internal vocoder parameter states to initial defaults."""
        init_mbe_parms(self.cur_mp, self.prev_mp, self.prev_mp_enhanced)

    def decode_data_f(
        self, data_bits: Sequence[int], errs: int = 0, errs2: int = 0
    ) -> DecodedDataFloat:
        """Decode unframed data bits into 160 float PCM samples (20 ms @ 8 kHz).

        Args:
            data_bits: Unframed codec bits (49 bits for AMBE, 88 bits for IMBE).
            errs: Header/C0 bit-error count reported by channel ECC.
            errs2: Total bit-error count reported by channel ECC.

        Returns:
            :class:`DecodedDataFloat` containing ``(samples, status)``.
        """
        return self._data_processor_f(
            data_bits,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            errs=errs,
            errs2=errs2,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_data(
        self, data_bits: Sequence[int], errs: int = 0, errs2: int = 0
    ) -> DecodedData:
        """Decode unframed data bits into 160 signed 16-bit PCM samples.

        Args:
            data_bits: Unframed codec bits (49 bits for AMBE, 88 bits for IMBE).
            errs: Header/C0 bit-error count reported by channel ECC.
            errs2: Total bit-error count reported by channel ECC.

        Returns:
            :class:`DecodedData` containing ``(samples, status)``.
        """
        float_buf, status = self.decode_data_f(data_bits, errs=errs, errs2=errs2)
        return DecodedData(float_to_short(float_buf), status)

    def decode_frame_f(
        self, frame: Sequence[Sequence[int]]
    ) -> DecodedFrameFloat:
        """Decode a channel-encoded frame (non-destructively) into float PCM samples.

        Args:
            frame: 2D bit matrix representing the channel frame
                (``4x24`` for AMBE, ``8x23`` for IMBE-7200, ``7x24`` for IMBE-7100).

        Returns:
            :class:`DecodedFrameFloat` containing
            ``(samples, bits, c0_errors, total_errors, status)``.
        """
        fr_copy = [list(row) for row in frame]
        return self._frame_processor_f(
            fr_copy,
            self.cur_mp,
            self.prev_mp,
            self.prev_mp_enhanced,
            uvquality=self.uvquality,
            rng=self.rng,
        )

    def decode_frame(self, frame: Sequence[Sequence[int]]) -> DecodedFrame:
        """Decode a channel-encoded frame (non-destructively) into int16 PCM samples.

        Args:
            frame: 2D bit matrix representing the channel frame
                (``4x24`` for AMBE, ``8x23`` for IMBE-7200, ``7x24`` for IMBE-7100).

        Returns:
            :class:`DecodedFrame` containing
            ``(samples, bits, c0_errors, total_errors, status)``.
        """
        float_buf, bits, c0_errs, total_errs, status = self.decode_frame_f(frame)
        return DecodedFrame(float_to_short(float_buf), bits, c0_errs, total_errs, status)
