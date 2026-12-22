"""Compare side keys and ADC levels from the same firmware 1.27 boot."""
import argparse
from pathlib import Path

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from emu.runtime.session import EmuSession
from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.analysis.probe_hw import create_session


def check_ptt(rom: bytes, session: EmuSession) -> int:
    """Run diagnostic key slot 0 on a private copy of the sampled inputs."""
    mem = MemoryBus(rom)
    label = mem.read_u32(0xFFE23C78)
    if mem.read_bytes(label, 5) != b"P-PTT":
        raise ValueError("Unexpected firmware key table")
    for addr, size in ((0x4BE1E, 5), (0x4B24D, 1)):
        mem.write_bytes(addr, session.mem.read_bytes(addr, size))
    cpu = RxCpu(mem)
    cpu.pc = mem.read_u32(0xFFE1B8AC)
    cpu.r[0] = 0x1000
    cpu.breakpoints.add(0xFFE650E5)
    cpu.breakpoints.add(0xFFE650E8)
    if cpu.run(100) != "breakpoint":
        raise RuntimeError("PTT checker did not reach RTS")
    return cpu.r[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PROBES / "127/side-keys")
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    session = create_session("127", str(DEFAULT_EEPROM), 6500)
    state = session.save_snapshot()
    for case in ("idle", "PTT", "PWR", "SQL", 6, 7):
        session.load_snapshot(state)
        if isinstance(case, int):
            session.adc.set_channel(0, case, 0x600)
        elif case != "idle":
            session.begin_hold({"key": case})
        for duration in (300, 900):
            session._advance_ticks(duration)
            detected = check_ptt(session.rom, session)
            values = [session.mem.read_u8(a) for a in (0x4BE1E, 0x4B24D, 0x47665)]
            print(case, session.ticks, session.status, bytes(values).hex(), "P-PTT", detected, flush=True)
            assert detected == (case == "PTT")
            assert bool(values[2] & 0x80) == (case == "PTT")
            (out / f"{case}-{session.ticks}.png").write_bytes(session.render_png())
        if case == "PTT":
            session.end_hold()
            session._advance_ticks(600)
            assert check_ptt(session.rom, session) == 0
            assert session.mem.read_u8(0x47665) & 0x80 == 0
            (out / "released.png").write_bytes(session.render_png())


if __name__ == "__main__":
    main()
