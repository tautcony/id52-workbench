"""ECC lookup tables ported from mbelib ecc_const.h."""

import itertools

HAMMING_GENERATOR: tuple[int, ...] = (0x7f08, 0x78e4, 0x66d2, 0x55b1)

IMBE7100X4400_HAMMING_GENERATOR: tuple[int, ...] = (0x7ac8, 0x3d64, 0x1eb2, 0x7591)

HAMMING_MATRIX: tuple[int, ...] = (0, *(1 << i for i in range(15)))

GOLAY_GENERATOR: tuple[int, ...] = (
    0x63a, 0x31d, 0x7b4, 0x3da, 0x1ed, 0x6cc,
    0x366, 0x1b3, 0x6e3, 0x54b, 0x49f, 0x475,
)


def _build_golay_matrix(generator: tuple[int, ...]) -> tuple[int, ...]:
    """Derive the 2048-entry Golay(23,12) syndrome -> data-error lookup table.

    Because Golay(23,12) is a perfect code, every 11-bit syndrome uniquely maps
    to one 23-bit error pattern of Hamming weight <= 3:
    C(23,0) + C(23,1) + C(23,2) + C(23,3) = 2048.
    Only the 12-bit data portion (error >> 11) is stored.
    """
    syndrome_bits = tuple(1 << i for i in range(11)) + tuple(reversed(generator))
    table = [0] * (1 << 11)
    for weight in range(1, 4):
        for positions in itertools.combinations(range(23), weight):
            syndrome = 0
            error = 0
            for pos in positions:
                syndrome ^= syndrome_bits[pos]
                error |= 1 << pos
            table[syndrome] = error >> 11
    return tuple(table)


GOLAY_MATRIX: tuple[int, ...] = _build_golay_matrix(GOLAY_GENERATOR)
