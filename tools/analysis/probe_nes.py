"""Boot the 1.27 sd_loader-only test bundle and drive the original NES test cartridge."""

import argparse
from pathlib import Path

from tools.analysis.probe_hw import FIXTURES, EmuSession, load_eeprom_file
from tools.apps import app_hub, fw_resolve, nes, sd_loader
from tools.apps.nes.cpu import FAULT, HIGH, OAM, PATTERNS, PRG
from tools.apps.nes.demo import demo_rom
from tools.apps.nes.video import PRESENTED
from tools.apps.sd_loader.sd_app_tui import write_fat16_apps_image

ROOT = Path("build/probes/127/nes")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rom", type=Path, help="test a local cartridge instead of the controller demo")
    args = parser.parse_args()
    rom = args.rom.read_bytes() if args.rom else demo_rom()
    out = ROOT / ("rom" if args.rom else "demo")
    out.mkdir(parents=True, exist_ok=True)
    bundle = ROOT / "test.dat"
    loader = next(a for a in app_hub.inspect_dat(bundle) if a.slug == "sd_loader")
    state = loader.ram_state_addr
    profile = fw_resolve.resolve_profile((FIXTURES / "127/component1.bin").read_bytes())
    app, meta = nes.build_nes_app()
    bss = meta["bss_va"]
    image = write_fat16_apps_image([("NES.APP", app), ("GAME.NES", rom)], out / "sd.img")
    parts, _ = app_hub.dat.unpack(bundle.read_bytes())
    session = EmuSession(
        parts[0][1],
        parts[3][1],
        dsp_rom=parts[2][1],
        eeprom=load_eeprom_file(FIXTURES / "eeprom.bin"),
        sd_image=bytearray(image.read_bytes()),
    )
    mem = session.mem

    def press(key, settle=250):
        session.handle_action({"type": "key", "key": key, "ticks": 100})
        session._advance_ticks(settle)
        print(
            session.ticks, key, "state", mem.read_u8(state), "files", mem.read_u8(state + sd_loader.OFF_S_ACTIVE_FILES)
        )

    session._advance_ticks(6500)
    press("MENU")
    press("LEFT")
    assert mem.read_u16(profile.ram_menu_idx) == 10
    press("ENT")
    assert mem.read_u8(state) == sd_loader.ST_BROWSE
    press("ENT", 900)
    assert mem.read_u8(state) == sd_loader.ST_RUNNING
    assert mem.read_u32(bss + FAULT) == 0

    assert mem.read_u8(state + sd_loader.OFF_S_ACTIVE_FILES) == 0

    def check_rom():
        assert mem.read_bytes(bss + PRG, 16384) == rom[16:16400]
        if rom[4] == 2:
            assert mem.read_bytes(HIGH, 16384) == rom[16400:32784]
        start = 16 + rom[4] * 16384
        assert mem.read_bytes(PATTERNS, 8192) == rom[start : start + 8192]

    check_rom()

    def capture(frame, name):
        for _ in range(640):
            assert mem.read_u32(bss + FAULT) == 0
            if mem.read_u32(bss + nes.FRAMES) >= frame:
                print(
                    name,
                    session.ticks,
                    mem.read_u32(bss + nes.FRAMES),
                    mem.read_u32(bss + PRESENTED),
                    mem.read_bytes(OAM, 16).hex(),
                )
                (out / name).write_bytes(session.frame_png())
                return
            session._advance_ticks(50)
        raise AssertionError(f"did not reach frame {frame}")

    if args.rom:
        capture(40, "title.png")
        before = session.frame_raw()
        press("MENU")
        capture(65, "start.png")
        assert session.frame_raw() != before
        capture(225, "play.png")
        session.begin_hold({"key": "RIGHT"})
        capture(275, "held.png")
        capture(315, "right.png")
        session.end_hold()
        session._advance_ticks(300)
        press("MAIN")
        capture(mem.read_u32(bss + nes.FRAMES) + 5, "jump.png")
    else:
        assert mem.read_u8(OAM + 3) == 124
        before = session.frame_raw()
        (out / "start.png").write_bytes(session.frame_png())
        press("RIGHT", 750)
        assert mem.read_u8(OAM + 3) > 124
        assert session.frame_raw() != before
        (out / "right.png").write_bytes(session.frame_png())
    check_rom()
    press("V_MHZ", 1800)
    assert mem.read_u8(state) == sd_loader.ST_BROWSE
    assert mem.read_u16(state + sd_loader.OFF_S_ACTIVE_FILES) == 0


if __name__ == "__main__":
    main()
