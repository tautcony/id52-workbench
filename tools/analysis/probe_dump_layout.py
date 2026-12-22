"""Observe stock RX startup with the device's EEPROM and opening-picture partition."""

from pathlib import Path

from tools.analysis.probe_hw import create_session


def probe(path):
    s = create_session("127", path, 0)
    tail = Path("Dump/NOR_P0.BIN").read_bytes()[0xFC0000:]
    s.mem.ext_flash[0xFC0000:0x1000000] = tail
    seen = set()
    mirror = []
    shown = []

    def observe(cpu, mem):
        pc = cpu.pc
        a, b, n = cpu.r[1:4]
        if pc in (0xFFF01A80, 0xFFF019ED):
            key = (pc, a, n)
            if key not in seen:
                seen.add(key)
                if pc == 0xFFF01A80 and b - a == 0xC94:
                    mirror.append((a, n))
                elif n >= 0x400:
                    print("R" if pc == 0xFFF01A80 else "W", f"{a:05X} {a + n:05X} {n:04X} {b:06X}", s.ticks)
        else:
            print("PC", hex(pc), s.ticks, hex(a), hex(b), hex(n))
            if pc == 0xFFF2D0E2:
                print("picture match", mem.read_bytes(0xB8DC, 0x2BC00) == tail[:0x2BC00])
        return False

    for pc in (0xFFF01A80, 0xFFF019ED, 0xFFE8D7B9, 0xFFF2D0E0, 0xFFF2D0E2, 0xFFE65603):
        assert pc not in s.hooks._hooks
        s.hooks.register(pc, observe)
    for tick in range(500, 6501, 100):
        s._advance_ticks(tick - s.ticks)
        if s.frame_raw() == tail[:0x2BC00]:
            shown.append(tick)
    assert mirror == [(i, min(32, 0x3E4B3 - i)) for i in range(0x3AF40, 0x3E4B3, 32)]
    print("mirror reads", len(mirror), "bytes", sum(n for _, n in mirror), "LCD matches", shown)
    for size in (2, 12, 16, 20, 24, 28, 100):
        starts = sorted(a for pc, a, n in seen if pc == 0xFFF019ED and n == size)
        if not starts:
            continue
        first = last = starts[0]
        for next_addr in starts[1:] + [0x100000]:
            if next_addr != last + size:
                if last - first >= size * 3:
                    print("write run", hex(first), hex(last + size), size, (last - first) // size + 1)
                first = next_addr
            last = next_addr


if __name__ == "__main__":
    for path in ("Dump/EEPROM.BIN", "build/tests/fixtures/eeprom.bin"):
        print(path)
        probe(path)
