"""Trace stock 1.27 calibration loading. All changes are confined to guest memory."""

import re
from pathlib import Path
from struct import iter_unpack

from tools._id52.dat import word_swap
from tools.analysis.probe_hw import create_session

START, END = 0x3FA80, 0x3FDFC
CACHE, ACTIVE = 0x42810, 0x41BF0
READ, WRITE = 0xFFF01A80, 0xFFF019ED
COPY, AFTER = 0xFFF00D5D, 0xFFF00D5F


def flash_references(rom):
    """Candidates only. Check instruction boundaries and indirect calls separately."""
    rx = word_swap(rom)
    targets = (0xFFEC9DA2, 0xFFEC9DA6, 0xFFEC9E4C, 0xFFEC9F39, 0xFFE6CB3A)
    for match in re.finditer(rb"[\x04\x05\x38\x39]", rx):
        i = match.start()
        size = 3 if rx[i] >= 0x38 else 4
        pc = 0xFFE00000 + i
        target = pc + int.from_bytes(rx[i + 1 : i + size], "little", signed=True)
        if target in targets:
            print("branch", hex(pc), hex(target))
    for target in targets:
        print("raw BE pointer", hex(target), rom.count(target.to_bytes(4, "big")))


def probe(case, rom):
    session = create_session("127", "Dump/EEPROM.BIN", 0)
    chip = session.chips["rx-data"]
    if case != "blank-df":
        chip.data[:] = Path("Dump/DATAFLSH.BIN").read_bytes()
    eeprom = session.eeprom
    if case == "marker":
        eeprom[0x3FA00] ^= 1
    if case == "item87":
        eeprom[START + 0x183] += 1
    if case == "item154":
        eeprom[START + 0x270] ^= 1
    expected = bytes(eeprom[START:END]) if case != "marker" else rom[0x38D18:0x39094]
    print(case, "header equal", eeprom[0x3FA00:START] == rom[0x3372:0x33F2])
    seen = set()
    writes = []
    decoded = []

    def observe(cpu, mem):
        a, b, n = cpu.r[1:4]
        pc = cpu.pc
        if pc in (0xFFEFDD95, 0xFFEFDD98) and a != ACTIVE + 0x270:
            return False
        if pc in (READ, WRITE):
            if a < END and a + n > START:
                if pc == WRITE:
                    writes.append((a, b, n))
                print(
                    session.ticks,
                    "read" if pc == READ else "write",
                    hex(a),
                    hex(b),
                    hex(n),
                    hex(mem.read_u32(cpu.r[0])),
                )
        elif pc == AFTER and COPY not in seen:
            return False
        elif pc not in seen:
            seen.add(pc)
            if pc == 0xFFEFDD95:
                print("coefficient", hex(a), hex(mem.read_u8(a)))
            if pc == 0xFFEFDD98:
                decoded.append(cpu.r[5])
                print("decoded", hex(cpu.r[5]))
            if pc == 0xFFEFE00C:
                print("points", mem.read_bytes(b, 6).hex())
            print(
                session.ticks,
                hex(pc),
                hex(a),
                hex(b),
                hex(n),
                mem.read_bytes(CACHE, len(expected)) == expected,
                mem.read_bytes(ACTIVE, len(expected)) == expected,
            )
        return False

    for pc in (READ, WRITE, COPY, AFTER, 0xFFEFDF57, 0xFFEFDD95, 0xFFEFDD98, 0xFFEFE00C, 0xFFECA29A, 0xFFE6CB3A):
        assert pc not in session.hooks._hooks
        session.hooks.register(pc, observe)
    session._advance_ticks(6500)
    assert {COPY, AFTER, 0xFFEFE00C} <= seen
    assert writes == ([(START, 0xFFE38D18, END - START)] if case == "marker" else [])
    assert decoded == [expected[0x270] ^ 0x80]
    assert eeprom[START:END] == expected
    assert all(session.mem.read_bytes(addr, len(expected)) == expected for addr in (CACHE, ACTIVE))
    print(
        "DF read/written",
        chip.reads,
        chip.written,
        "EEPROM/cache/active match",
        eeprom[START:END] == expected,
        *[session.mem.read_bytes(addr, len(expected)) == expected for addr in (CACHE, ACTIVE)],
    )


def main():
    rom = Path("build/tests/fixtures/127/component1.bin").read_bytes()
    flash_references(rom)
    real = Path("Dump/EEPROM.BIN").read_bytes()[START:END]
    default = rom[0x38D18:0x39094]
    table = list(iter_unpack(">4I", rom[0x391E8:0x39D98]))
    print("different bytes", sum(x != y for x, y in zip(real, default)))
    for col in range(3):
        values = [r[col] for r in table if r[col]]
        print(col, len(values), hex(min(values)), hex(max(values)), sum(CACHE <= v < CACHE + len(real) for v in values))
    for case in ("real", "blank-df", "item87", "item154", "marker"):
        probe(case, rom)


if __name__ == "__main__":
    main()
