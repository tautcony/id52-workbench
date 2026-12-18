"""Forward error correction (Golay 23/12 and Hamming 15/11) for AMBE-2400."""

from __future__ import annotations

from collections.abc import Sequence

from .ecc_const import (
    GOLAY_GENERATOR,
    GOLAY_MATRIX,
    HAMMING_GENERATOR,
    HAMMING_MATRIX,
    IMBE7100X4400_HAMMING_GENERATOR,
)

_GOLAY_DATA_BITS = 12
_GOLAY_PARITY_BITS = 11
_GOLAY_CODEWORD_BITS = _GOLAY_DATA_BITS + _GOLAY_PARITY_BITS
_GOLAY_PARITY_MASK = (1 << _GOLAY_PARITY_BITS) - 1
_GOLAY_DATA_MASK = (1 << _GOLAY_DATA_BITS) - 1
_HAMMING_CODEWORD_BITS = 15


def _pack_lsb_bits(bits: Sequence[int], width: int) -> int:
    """Pack an LSB-indexed bit sequence (`bits[0]` = LSB) into an integer."""
    value = 0
    for i in range(width - 1, -1, -1):
        value = (value << 1) | (bits[i] & 1)
    return value


def _unpack_lsb_bits(value: int, width: int) -> list[int]:
    """Unpack an integer into an LSB-indexed bit list (`out[0]` = LSB)."""
    return [(value >> i) & 1 for i in range(width)]


def check_golay_block(block: int) -> int:
    """Decode and error-correct a 23-bit Golay(23,12) codeword, returning 12 data bits."""
    expected_parity = 0
    for offset, gen in enumerate(GOLAY_GENERATOR):
        if block & (1 << (_GOLAY_CODEWORD_BITS - 1 - offset)):
            expected_parity ^= gen

    syndrome = expected_parity ^ (block & _GOLAY_PARITY_MASK)
    return ((block >> _GOLAY_PARITY_BITS) ^ GOLAY_MATRIX[syndrome]) & _GOLAY_DATA_MASK


def golay2312(in_bits: Sequence[int]) -> tuple[list[int], int]:
    """Decode a 23-bit LSB-indexed Golay(23,12) codeword.

    `in_bits[22..11]` holds the 12 data bits (bit 22 is MSB) and `in_bits[10..0]`
    holds the 11 parity bits. Returns `(corrected_bits, data_bit_errors)`.
    """
    if len(in_bits) < _GOLAY_CODEWORD_BITS:
        raise ValueError(
            f"Expected at least {_GOLAY_CODEWORD_BITS} bits, got {len(in_bits)}"
        )

    block = _pack_lsb_bits(in_bits, _GOLAY_CODEWORD_BITS)
    original_data = (block >> _GOLAY_PARITY_BITS) & _GOLAY_DATA_MASK
    corrected_data = check_golay_block(block)

    corrected_block = (corrected_data << _GOLAY_PARITY_BITS) | (
        block & _GOLAY_PARITY_MASK
    )
    errors = (original_data ^ corrected_data).bit_count()
    return _unpack_lsb_bits(corrected_block, _GOLAY_CODEWORD_BITS), errors


def golay2312_encode(data_bits: Sequence[int]) -> list[int]:
    """Encode 12 MSB-first data bits into a 23-bit LSB-indexed Golay(23,12) codeword."""
    if len(data_bits) != _GOLAY_DATA_BITS:
        raise ValueError(
            f"Expected {_GOLAY_DATA_BITS} data bits, got {len(data_bits)}"
        )

    data_val = 0
    parity = 0
    for raw_bit, gen in zip(data_bits, GOLAY_GENERATOR):
        bit = raw_bit & 1
        data_val = (data_val << 1) | bit
        if bit:
            parity ^= gen

    block = (data_val << _GOLAY_PARITY_BITS) | (parity & _GOLAY_PARITY_MASK)
    return _unpack_lsb_bits(block, _GOLAY_CODEWORD_BITS)


def golay2412_encode(data_bits: Sequence[int]) -> list[int]:
    """Encode 12 data bits into a 24-bit extended Golay(24,12) codeword (C0 layout).

    `out[1..23]` is the Golay(23,12) codeword and `out[0]` is overall even parity.
    """
    codeword = golay2312_encode(data_bits)
    return [sum(codeword) & 1, *codeword]


def _decode_hamming1511(
    in_bits: Sequence[int], generator: Sequence[int]
) -> tuple[list[int], int]:
    if len(in_bits) < _HAMMING_CODEWORD_BITS:
        raise ValueError(
            f"Expected at least {_HAMMING_CODEWORD_BITS} bits, got {len(in_bits)}"
        )

    block = _pack_lsb_bits(in_bits, _HAMMING_CODEWORD_BITS)
    syndrome = 0
    for mask in generator:
        syndrome = (syndrome << 1) | ((block & mask).bit_count() & 1)

    errors = 0
    if syndrome:
        errors = 1
        block ^= HAMMING_MATRIX[syndrome]

    return _unpack_lsb_bits(block, _HAMMING_CODEWORD_BITS), errors


def hamming1511(in_bits: Sequence[int]) -> tuple[list[int], int]:
    """Decode a 15-bit Hamming(15,11) codeword."""
    return _decode_hamming1511(in_bits, HAMMING_GENERATOR)


def imbe7100x4400_hamming1511(in_bits: Sequence[int]) -> tuple[list[int], int]:
    """Decode a 15-bit Hamming(15,11) codeword for IMBE 7100x4400."""
    return _decode_hamming1511(in_bits, IMBE7100X4400_HAMMING_GENERATOR)
