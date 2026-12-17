"""Trace 1.27 SD cache writers and isolate the first controller command."""
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from emu.core.memory import MemoryBus
from emu.runtime.session import KEY_RELEASE_TICKS
from tools.analysis.probe_hw import create_session

OUT = Path("build/127/sd-status")
WATCH = (0x4F9CB, 0x4F9CC, 0x4FAD3, 0x7087F24, 0x3F4BF, 0xFF8943)


class TraceBus(MemoryBus):
    phase = "boot"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.events = Counter()
        self.first = {}

    def record(self, op, addr, value):
        key = self.phase, self.current_pc, op, addr, value
        self.first.setdefault(key, self.current_tick)
        self.events[key] += 1

    def written(self, addr, size):
        for target in WATCH:
            if addr <= target < addr + size:
                self.record("write", target, super().read_u8(target))

    def write_bytes(self, addr, data):
        super().write_bytes(addr, data)
        self.written(addr, len(data))

    def write_u8(self, addr, val):
        super().write_u8(addr, val)
        if addr in WATCH:
            self.record("write", addr, val & 255)

    def write_u16(self, addr, val):
        super().write_u16(addr, val)
        self.written(addr, 2)

    def write_u32(self, addr, val):
        super().write_u32(addr, val)
        if 0x8AC00 <= addr < 0x8AE00:
            self.record("write32", addr, val)
        self.written(addr, 4)

    def read_u8(self, addr):
        value = super().read_u8(addr)
        if self.current_pc in (0xFFEF0E82, 0xFFEAB003, 0xFFEAB01C):
            self.record("read8", addr, value)
        return value

    def read_u32(self, addr):
        value = super().read_u32(addr)
        if 0x8AC00 <= addr < 0x8AE00:
            self.record("read32", addr, value)
        return value

    def report(self):
        for key, count in self.events.items():
            phase, pc, op, addr, value = key
            print(f"{phase} first={self.first[key]} pc={pc:#010x} {op} {addr:#x}={value:#x} n={count}")


def baseline():
    s = create_session("127", "52_eeprom.bin", 6500)
    mem = s.mem

    def press(key, ticks):
        s.handle_action({"type": "key", "key": key, "ticks": 100})
        s._advance_ticks(ticks)

    def sample():
        print(f"{mem.phase} t={s.ticks} cb/cc={mem.ram_low[0x4F9CB:0x4F9CD].hex()} "
              f"descriptor={mem.read_u32(0x3F4BC)} index={mem.read_u16(0xFF8942)}")
        (OUT / f"{mem.phase}.png").write_bytes(s.render_png())

    mem.phase = "ready"
    for key, ticks in [("MENU", 450), ("ENT", 600), ("UP", 450), ("ENT", 600)] + [("DOWN", 400)] * 5:
        press(key, ticks)
    sample()
    state = s.save_snapshot()
    for phase in ("idle", "ent"):
        s.load_snapshot(state)
        mem.phase = phase
        if phase == "ent":
            press("ENT", 500)
        else:
            s._advance_ticks(100 + KEY_RELEASE_TICKS + 500)
        sample()
    mem.report()


def controller(cd, ready, complete_first=False):
    s = create_session("127", "52_eeprom.bin", 0)
    mem = s.mem
    mem.phase = f"cd={cd:#x},ready={ready:#x}"
    if complete_first:
        mem.phase += ",complete-first"
        first = True
        status = cd

        def command(value):
            nonlocal status, first
            status = cd | int(first)
            first = False

        def clear(value):
            nonlocal status
            status &= cd | (value & 1)

        mem.bind_register(0x8AC00, 4, lambda: 0, command)
        mem.bind_register(0x8AC38, 4, lambda: status, clear)
    else:
        mem.bind_register(0x8AC38, 4, lambda: cd)
    mem.bind_register(0x8AC3C, 4, lambda: ready)
    s._advance_ticks(1500)
    mem.report()


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    with patch("emu.runtime.session.MemoryBus", TraceBus):
        for cd, ready in [(0, 0x2000), (0x20, 0), (0x20, 0x2000)]:
            controller(cd, ready)
        controller(0x20, 0x2000, complete_first=True)
        baseline()
