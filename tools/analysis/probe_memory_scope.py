"""Run a VFO control and an MR sweep from the same 1.27 cold boot."""

from emu.runtime.session import EmuSession
from tools._id52.dat import unpack
from tools.analysis.memory_scope import OUT, SCOPE, SLOTS, STATE, STRIDE
from tools.analysis.paths import DEFAULT_EEPROM


def main():
    parts, _ = unpack((OUT / "memory-scope.dat").read_bytes())
    rom, _, dsp, flash = [d for _, d in parts]
    s = EmuSession(rom, flash, dsp_rom=dsp, eeprom=DEFAULT_EEPROM.read_bytes(), diagnostics=False)
    s._advance_ticks(6500)
    s.handle_action({"type": "rf", "signals": [
        {"frequency_hz": 145970000, "bandwidth_hz": 20000, "strength": 30},
        {"frequency_hz": 146010000, "bandwidth_hz": 4000, "strength": 55},
        {"frequency_hz": 146035000, "bandwidth_hz": 10000, "strength": 100},
        {"frequency_hz": 440000000, "bandwidth_hz": 12500, "strength": 100},
    ]})
    captures = OUT / "rf"
    captures.mkdir(exist_ok=True)
    boot = s.save_snapshot()
    assert s.mem.read_u32(0x9694) == STATE + 2 * STRIDE

    def press(key, wait=550):
        s.handle_action({"type": "key", "key": key, "ticks": 100})
        s._advance_ticks(wait)

    def sample(name):
        (captures / f"{name}.png").write_bytes(s.render_png())
        print(name, s.ticks, s.mem.read_bytes(0x3D738, 6).hex(), flush=True)

    hits = []

    def observe(cpu, mem):
        band = cpu.r[8]
        hits.append((mem.read_u8(SCOPE + 76 * band + 2), cpu.r[1], cpu.r[11]))
        return False

    for case in ("vfo", "mr"):
        s.load_snapshot(boot)
        s.hooks.register(0xFFF009AB, observe)
        hits.clear()
        if case == "mr":
            press("M_CALL")
        for key in ["MENU", "DOWN", "ENT"]:
            press(key)
        s._advance_ticks(2200)
        sample(case)
        print(case, sorted(set(hits))[:4], len(set(hits)), flush=True)
        if case == "vfo":
            assert {hit[:2] for hit in hits} == {(i, 145935000 + 5000 * i) for i in range(31)}
        else:
            assert {hit[:2] for hit in hits} == {(15, 146010000), (16, 440000000)}
            assert s.mem.read_bytes(STATE + SLOTS + 60, 8) == bytes.fromhex("00000000 00000001")
            s.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 1, "ticks": 200})
            s._advance_ticks(1400)
            hits.clear()
            s._advance_ticks(2200)
            print("dial", sorted(set(hits)), flush=True)
            assert {hit[:2] for hit in hits} == {(14, 146010000), (15, 440000000)}
            sample("dial")
            press("QUICK", 1800)
            sample("active")
    s.load_snapshot(boot)
    press("M_CALL")
    press("QUICK", 1600)
    for _ in range(15):
        press("DOWN")
    s._advance_ticks(1100)
    sample("quick")
    press("ENT", 1500)
    sample("controls")
    s.hooks.register(0xFFF009AB, observe)
    controls = s.save_snapshot()
    for single in (True, False):
        s.load_snapshot(controls)
        s.hooks.register(0xFFF009AB, observe)
        hits.clear()
        if not single:
            press("DOWN", 1600)
            sample("selected")
        press("ENT", 1600)
        print("started", sorted(set(hits)), flush=True)
        assert {hit[:2] for hit in hits} == {(15, 146010000), (16, 440000000)}
        hits.clear()
        s._advance_ticks(2000)
        sample("single" if single else "continuous")
        assert {hit[:2] for hit in hits} == (set() if single else {(15, 146010000), (16, 440000000)})


if __name__ == "__main__":
    main()
