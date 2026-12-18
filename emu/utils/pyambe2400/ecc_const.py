"""ECC generator polynomials and syndrome lookup tables for Golay(23,12) and Hamming."""

from __future__ import annotations

from itertools import combinations

HAMMING_GENERATOR: tuple[int, ...] = (0x7F08, 0x78E4, 0x66D2, 0x55B1)
IMBE7100X4400_HAMMING_GENERATOR: tuple[int, ...] = (0x7AC8, 0x3D64, 0x1EB2, 0x7591)

HAMMING_MATRIX: tuple[int, ...] = (0, *(1 << i for i in range(15)))

GOLAY_GENERATOR: tuple[int, ...] = (
    0x63A,
    0x31D,
    0x7B4,
    0x3DA,
    0x1ED,
    0x6CC,
    0x366,
    0x1B3,
    0x6E3,
    0x54B,
    0x49F,
    0x475,
)


def _build_golay_matrix(generator: tuple[int, ...]) -> tuple[int, ...]:
    """Derive the 11-bit syndrome -> 12-bit data-error table for Golay(23,12).

    Because Golay(23,12) is a perfect code, every 11-bit syndrome maps uniquely
    to one error pattern of Hamming weight <= 3 across the 23 codeword bits.
    """
    table = [0] * (1 << 11)
    for weight in range(4):
        for bit_positions in combinations(range(23), weight):
            syndrome = 0
            data_err = 0
            for pos in bit_positions:
                if pos < 11:
                    syndrome ^= 1 << pos
                else:
                    data_idx = pos - 11
                    data_err |= 1 << (11 - data_idx)
                    syndrome ^= generator[data_idx]
            if table[syndrome] == 0:
                table[syndrome] = data_err
    return tuple(table)


GOLAY_MATRIX: tuple[int, ...] = _build_golay_matrix(GOLAY_GENERATOR)
