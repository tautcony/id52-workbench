"""Compare the native 2048 move routine with a Python reference on a private CPU."""

from __future__ import annotations

import argparse
from itertools import product
from pathlib import Path
from random import Random

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools._id52 import dat
from tools.analysis import game_2048 as game


def reference(board: list[int], direction: int) -> tuple[list[int], int]:
    result = board.copy()
    score = 0
    for line in range(4):
        if direction == 0:
            indices = [line * 4 + i for i in range(4)]
        elif direction == 1:
            indices = [line * 4 + 3 - i for i in range(4)]
        elif direction == 2:
            indices = [i * 4 + line for i in range(4)]
        else:
            indices = [(3 - i) * 4 + line for i in range(4)]
        values = [board[i] for i in indices if board[i]]
        merged = []
        i = 0
        while i < len(values):
            value = values[i]
            if i + 1 < len(values) and values[i + 1] == value:
                value += 1
                score += 1 << value
                i += 1
            merged.append(value)
            i += 1
        for index, value in zip(indices, merged + [0] * (4 - len(merged))):
            result[index] = value
    return result, score


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dat", type=Path, help="Built game2048.dat")
    args = parser.parse_args()
    components, _ = dat.unpack(args.dat.read_bytes())
    rom = components[0][1]
    info = game.install(bytearray(dat.word_swap(rom)), code_off=game.GAME_CODE, sprite_va=0)
    mem = MemoryBus(rom)
    stop = 0xFFF00000
    cases = 0
    failures = []
    lines = list(product(range(4), repeat=4)) + [(11, 11, 0, 0), (1, 1, 1, 1), (10, 10, 11, 11)]
    rng = Random(2048)
    boards = []
    for n, line in enumerate(lines):
        boards.append((line, n % 4))
    full_boards = [
        [1, 2, 1, 2, 2, 1, 2, 1, 1, 2, 1, 2, 2, 1, 2, 1],
        [1] * 16,
        [1, 1, 1, 1] * 4,
        [0] * 16,
    ] + [[rng.randrange(0, 8) for _ in range(16)] for _ in range(100)]
    for direction in range(4):
        inputs = []
        for line, lane in boards:
            board = [0] * 16
            for i, value in enumerate(line):
                index = lane * 4 + i if direction < 2 else i * 4 + lane
                board[index] = value
            inputs.append((line, board))
        inputs.extend((tuple(board), board) for board in full_boards)
        for label, board in inputs:
            expected, delta = reference(board, direction)
            mem.write_bytes(game.BOARD, bytes(board))
            initial_score = 1234
            mem.write_u32(game.SCORE, initial_score)
            mem.write_u8(game.SEQ, 0)
            mem.write_u32(game.RNG, 0x13572468)
            cpu = RxCpu(mem)
            cpu.pc = game.BASE + info["move_pc"]
            cpu.r[0] = 0x5E000
            cpu.r[1] = direction
            mem.write_u32(cpu.r[0], stop)
            cpu.breakpoints.add(stop)
            status = cpu.run(100000)
            actual = list(mem.read_bytes(game.BOARD, 16))
            score = mem.read_u32(game.SCORE)
            seq = mem.read_u8(game.SEQ)
            changed = expected != board
            if changed:
                diffs = [(a, b) for a, b in zip(expected, actual) if a != b]
                # An entirely empty board cannot change; every changed board has room for a spawn.
                board_ok = len(diffs) == 1 and diffs[0][0] == 0 and diffs[0][1] in (1, 2)
            else:
                board_ok = actual == expected
            cases += 1
            if status != "breakpoint" or not board_ok or score != initial_score + delta or seq != int(changed):
                failures.append((direction, label, status, expected, actual, delta, score, seq))
    print(f"Cases: {cases}; passed: {cases - len(failures)}; failed: {len(failures)}")
    for failure in failures[:10]:
        print("FAIL", failure)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
