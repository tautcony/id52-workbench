"""Forward error correction (Golay 23/12 and Hamming 15/11) for AMBE-2400 / mbelib."""

from __future__ import annotations

from typing import Sequence

from .ecc_const import (
    GOLAY_GENERATOR,
    GOLAY_MATRIX,
    HAMMING_GENERATOR,
    HAMMING_MATRIX,
    IMBE7100X4400_HAMMING_GENERATOR,
)


def check_golay_block(block: int) -> int:
    """Decode and error-correct a 23-bit Golay(23,12) codeword, returning the 12-bit data word."""
    mask = 0x400000
    ecc_expected = 0
    for gen in GOLAY_GENERATOR:
        if block & mask:
            ecc_expected ^= gen
        mask >>= 1

    ecc_bits = block & 0x7FF
    syndrome = ecc_expected ^ ecc_bits
    data_bits = (block >> 11) ^ GOLAY_MATRIX[syndrome]
    return data_bits & 0xFFF


def golay2312(in_bits: Sequence[int]) -> tuple[list[int], int]:
    """Decode a 23-bit Golay(23,12) bit array (LSB-indexed, matching mbelib).

    Args:
        in_bits: Sequence of 23 bits (0 or 1). Bits 22..11 are the 12 data bits
            (bit 22 is MSB), and bits 10..0 are the 11 parity bits.

    Returns:
        Tuple of (corrected_23_bits, num_corrected_data_bit_errors).
    """
    if len(in_bits) < 23:
        raise ValueError(f"Expected at least 23 bits, got {len(in_bits)}")

    block = 0
    for i in range(22, -1, -1):
        block = (block << 1) + (in_bits[i] & 1)

    corrected_data = check_golay_block(block)

    out = [0] * 23
    tmp = corrected_data
    for i in range(22, 10, -1):
        out[i] = (tmp & 2048) >> 11
        tmp <<= 1
    for i in range(10, -1, -1):
        out[i] = in_bits[i] & 1

    errs = 0
    for i in range(22, 10, -1):
        if out[i] != (in_bits[i] & 1):
            errs += 1

    return out, errs


def golay2312_encode(data_bits: Sequence[int]) -> list[int]:
    """Encode 12 data bits (MSB-first: data_bits[0] -> bit 22) into a 23-bit Golay(23,12) codeword.

    Returns a 23-element list in mbelib's LSB-indexed bit order (out[22..11] = data, out[10..0] = parity).
    """
    if len(data_bits) != 12:
        raise ValueError(f"Expected 12 data bits, got {len(data_bits)}")

    data_val = 0
    parity = 0
    for i in range(12):
        bit = data_bits[i] & 1
        data_val = (data_val << 1) | bit
        if bit:
            parity ^= GOLAY_GENERATOR[i]

    block = (data_val << 11) | (parity & 0x7FF)
    return [(block >> i) & 1 for i in range(23)]


def golay2412_encode(data_bits: Sequence[int]) -> list[int]:
    """Encode 12 data bits into a 24-bit extended Golay(24,12) codeword (mbelib C0 layout).

    out[1..23] is the Golay(23,12) codeword and out[0] is the overall even parity bit.
    """
    g23 = golay2312_encode(data_bits)
    parity_bit = sum(g23) & 1
    return [parity_bit] + g23


def _hamming1511_with_generator(
    in_bits: Sequence[int], generator: Sequence[int]
) -> tuple[list[int], int]:
    if len(in_bits) < 15:
        raise ValueError(f"Expected at least 15 bits, got {len(in_bits)}")

    errs = 0
    block = 0
    for i in range(14, -1, -1):
        block = (block << 1) | (in_bits[i] & 1)

    syndrome = 0
    for i in range(4):
        syndrome <<= 1
        stmp = block & generator[i]
        parity = stmp.bit_count() & 1
        syndrome |= parity

    if syndrome > 0:
        errs += 1
        block ^= HAMMING_MATRIX[syndrome]

    out = [0] * 15
    tmp = block
    for i in range(14, -1, -1):
        out[i] = (tmp & 0x4000) >> 14
        tmp <<= 1

    return out, errs


def hamming1511(in_bits: Sequence[int]) -> tuple[list[int], int]:
    """Decode a 15-bit Hamming(15,11) codeword."""
    return _hamming1511_with_generator(in_bits, HAMMING_GENERATOR)


def imbe7100x4400_hamming1511(in_bits: Sequence[int]) -> tuple[list[int], int]:
    """Decode a 15-bit Hamming(15,11) codeword for IMBE 7100x4400."""
    return _hamming1511_with_generator(in_bits, IMBE7100X4400_HAMMING_GENERATOR)
