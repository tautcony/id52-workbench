"""Replay a Display menu selection, first frame, shift and wake from the rebuilt DAT."""

import argparse
from pathlib import Path
from struct import unpack_from

from emu.runtime.session import EmuSession
from tools._id52.dat import unpack
from tools.analysis.paths import DEFAULT_EEPROM, PROBES, input_name
from tools.apps.screensaver import ACTIVE, BASE, IDLE, LOGOS, MODEL, SEED, SETTING, SHIFT, THEME

OUT = PROBES / "127/screensaver"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dark", action="store_true", help="Select Background Color > Black through Display")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--dat", type=Path, help="1.27 screensaver DAT")
    args = parser.parse_args()
    dark = args.dark
    base = OUT / input_name(args.dat) if args.dat else OUT
    output = args.out or (base / "dark" if dark else base)
    output.mkdir(parents=True, exist_ok=True)
    components, _ = unpack((args.dat or OUT / "screensaver.dat").read_bytes())
    rom, _, dsp, flash = [data for _, data in components]
    session = EmuSession(rom, flash, dsp_rom=dsp, eeprom=DEFAULT_EEPROM.read_bytes(), diagnostics=False)
    session._advance_ticks(6500)
    mem = session.mem
    background = mem.read_u8(0x3D686)
    dim = mem.read_u8(0x3D714)

    def press(key, wait=450):
        session.handle_action({"type": "key", "key": key, "ticks": 100})
        session._advance_ticks(wait)

    def sample(name):
        (output / f"{name}.png").write_bytes(session.render_png())
        print(
            name,
            session.ticks,
            "idle",
            mem.read_u16(IDLE),
            "shift",
            mem.read_u16(SHIFT),
            "active",
            mem.read_u8(ACTIVE),
            "seed",
            mem.read_u8(SEED),
            flush=True,
        )
        assert mem.read_u8(0x3D686) == background and mem.read_u8(0x3D714) == dim

    def check_sprite(seed):
        assert mem.read_u8(ACTIVE) == 1 and mem.read_u8(SEED) == seed
        variant = mem.read_u8(MODEL) >> 4
        theme = mem.read_u8(THEME)
        assert theme == int(dark)
        slot = (2, 0, 2, 2, 0, 2, 0, 1)[variant]
        w, h, addr = unpack_from(">HHI", rom, LOGOS + (4 * theme + slot) * 8)
        state = (seed * 1103515245 + 12345) & 0xFFFFFFFF
        x = (state >> 16 & 32767) % (320 - w)
        state = (state * 1103515245 + 12345) & 0xFFFFFFFF
        y = (state >> 16 & 32767) % (280 - h)
        print("variant", variant, "theme", theme, "slot", slot, "at", x, y, flush=True)
        expected = bytearray((b"\0" if theme else b"\xff") * 320 * 280 * 2)
        for line in range(h):
            start = addr - BASE + line * w * 2
            pos = ((y + line) * 320 + x) * 2
            expected[pos : pos + w * 2] = rom[start : start + w * 2]
        assert session.frame_raw() == expected

    assert mem.read_u8(SETTING) == 0
    assert mem.read_u32(0x9694) == 0x5F310
    for key in ["MENU", "DOWN", "DOWN", "RIGHT", "RIGHT", "ENT"] + ["DOWN"] * 10 + ["ENT"] + ["DOWN"] * 6:
        press(key)
    sample("display")
    assert mem.read_bytes(0x47691 + 18, 3) == b"\x02\x01\x37"
    press("ENT")
    sample("options")
    press("DOWN")
    press("ENT")
    if dark:
        press("DOWN")
        press("ENT")
        sample("colors")
        press("UP")
        press("ENT")
        background = 0
        sample("selected")
    press("MENU")
    assert mem.read_u8(SETTING) == 1
    session._advance_ticks(59000)
    sample("before")
    assert mem.read_u8(ACTIVE) == 0
    session._advance_ticks(3000)
    sample("first")
    check_sprite(1)
    session._advance_ticks(46000)
    sample("stationary")
    check_sprite(1)
    session._advance_ticks(4500)
    sample("shifted")
    check_sprite(2)
    press("SQL", 1600)
    sample("wake")
    assert mem.read_u8(ACTIVE) == 0 and mem.read_u16(IDLE) < 12
    assert session.frame_raw().count(b"\x00\x00" if dark else b"\xff\xff") > 10000
    assert session.eeprom[0x3CA88] == 1
    reboot = EmuSession(rom, flash, dsp_rom=dsp, eeprom=bytes(session.eeprom), diagnostics=False)
    reboot._advance_ticks(6500)
    assert reboot.mem.read_u8(SETTING) == 1 and reboot.mem.read_u8(ACTIVE) == 0
    print("Cold boot restored 1min from EEPROM")


if __name__ == "__main__":
    main()
