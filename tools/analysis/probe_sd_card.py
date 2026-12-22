"""Trace 1.27 SD cache writers and verify CMD8 with synthetic register responses."""
import argparse
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from emu.core.memory import MemoryBus
from emu.runtime.session import KEY_RELEASE_TICKS
from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.analysis.probe_hw import create_session

OUT = PROBES / "127/sd-status"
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
        if 0x8AC00 <= addr < 0x8AE00 or self.current_pc == 0xFFF79CF1:
            self.record("write32", addr, val)
        self.written(addr, 4)

    def read_u8(self, addr):
        value = super().read_u8(addr)
        if self.current_pc in (0xFFEF0E82, 0xFFEAB003, 0xFFEAB01C):
            self.record("read8", addr, value)
        return value

    def read_u32(self, addr):
        value = super().read_u32(addr)
        if 0x8AC00 <= addr < 0x8AE00 or self.current_pc == 0xFFF789B1:
            self.record("read32", addr, value)
        return value

    def report(self):
        for key, count in self.events.items():
            phase, pc, op, addr, value = key
            print(f"{phase} first={self.first[key]} pc={pc:#010x} {op} {addr:#x}={value:#x} n={count}")


def baseline(out: Path = OUT):
    s = create_session("127", str(DEFAULT_EEPROM), 6500)
    mem = s.mem
    assert isinstance(mem, TraceBus)

    def press(key, ticks):
        s.handle_action({"type": "key", "key": key, "ticks": 100})
        s._advance_ticks(ticks)

    def sample():
        print(f"{mem.phase} t={s.ticks} cb/cc={mem.ram_low[0x4F9CB:0x4F9CD].hex()} "
              f"descriptor={mem.read_u32(0x3F4BC)} index={mem.read_u16(0xFF8942)}")
        (out / f"{mem.phase}.png").write_bytes(s.render_png())

    mem.phase = "ready"
    # Fresh ICF starts on VOICE, then DUP/TONE in SET.
    for key in ["MENU", "DOWN", "DOWN", "RIGHT", "RIGHT", "ENT"] + ["DOWN"] * 13 + ["ENT"] + ["DOWN"] * 5:
        press(key, 500)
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


class CommandProbe:
    """Complete CMD0 and optionally CMD8, leaving later commands pending."""

    def __init__(self, mem, cd, response):
        self.cd = cd
        self.response = response
        self.status = cd
        self.argument = 0
        self.reply = 0
        self.commands = []
        mem.bind_register(0x8AC00, 4, lambda: 0, self.command)
        mem.bind_register(0x8AC08, 4, lambda: self.argument, self.set_argument)
        mem.bind_register(0x8AC18, 4, lambda: self.reply)
        mem.bind_register(0x8AC38, 4, lambda: self.status, self.clear)

    def set_argument(self, value):
        self.argument = value

    def command(self, value):
        self.commands.append((value, self.argument))
        self.status = self.cd
        self.reply = 0
        if value == 0x300:
            self.status |= 1
        elif value == 0x408 and self.response is not None:
            self.reply = self.response
            self.status |= 1

    def clear(self, value):
        self.status &= self.cd | (value & 1)


class SyntheticTraceBus(TraceBus):
    """Leave SDHI register slots free for the historical response injection."""

    def bind_register(self, base, width, get, set_=None, **kwargs):
        if kwargs.get("name", "").startswith("sdhi:"):
            return
        super().bind_register(base, width, get, set_, **kwargs)


def controller(cd, ready, complete_first=False, response=None):
    # This experiment replaces the SDHI register interface. It does not test
    # the installed controller or card protocol implementation.
    with patch("emu.runtime.machine.MemoryBus", SyntheticTraceBus):
        s = create_session("127", str(DEFAULT_EEPROM), 0)
    mem = s.mem
    assert isinstance(mem, TraceBus)
    mem.phase = f"cd={cd:#x},ready={ready:#x}"
    probe: CommandProbe | None = None
    if complete_first:
        mem.phase += ",complete-first" if response is None else f",cmd8={response:#x}"
        probe = CommandProbe(mem, cd, response)
    else:
        mem.bind_register(0x8AC38, 4, lambda: cd)
    mem.bind_register(0x8AC3C, 4, lambda: ready)
    s._advance_ticks(5500)
    mem.report()
    if probe is not None:
        print(mem.phase, "commands", " ".join(f"{cmd:#x}({arg:#x})" for cmd, arg in probe.commands))
        return probe.commands, mem.events
    return [], mem.events


def verify_cmd8():
    for response, next_command in [(None, None), (0, 0x437), (0x1AB, 0x437), (0x101AA, 0x437), (0x1AA, 0x705)]:
        commands, events = controller(0x20, 0x2000, complete_first=True, response=response)
        expected = [(0x300, 0), (0x408, 0x1AA)]
        if next_command is not None:
            expected.append((next_command, 0))
        if commands != expected:
            raise AssertionError(f"CMD8 response {response}: {commands} != {expected}")
        for pc, op, addr in [(0xFFF79CF1, "read32", 0x8AC18), (0xFFF79CF1, "write32", 0x70881D8),
                             (0xFFF789B1, "read32", 0x70881D8)]:
            observed = Counter({value: count for (_, site, kind, target, value), count in events.items()
                                if (site, kind, target) == (pc, op, addr)})
            expected_values = Counter() if response is None else Counter([response])
            if observed != expected_values:
                raise AssertionError(f"{pc:#x} {op} {addr:#x}: {observed} != {expected_values}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cmd8", action="store_true", help="Only run CMD8 controls through tick 5500")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    with patch("emu.runtime.machine.MemoryBus", TraceBus):
        if args.cmd8:
            verify_cmd8()
        else:
            for cd, ready in [(0, 0x2000), (0x20, 0), (0x20, 0x2000)]:
                controller(cd, ready)
            controller(0x20, 0x2000, complete_first=True)
            args.out.mkdir(parents=True, exist_ok=True)
            baseline(args.out)
