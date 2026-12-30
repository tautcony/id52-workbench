"""Boot the 1.27 sd_loader-only test bundle and drive the original NES test cartridge."""

import argparse
import hashlib
from pathlib import Path

from tools.analysis.probe_hw import FIXTURES, EmuSession, load_eeprom_file
from tools.apps import app_hub, fw_resolve, nes, sd_loader
from tools.apps.nes.cpu import FAULT, HIGH, OAM, PATTERNS, PRG, RAM
from tools.apps.nes.demo import demo_rom
from tools.apps.nes.video import PRESENTED
from tools.apps.sd_loader.sd_app_tui import write_fat16_apps_image

ROOT = Path("build/probes/127/nes")


def probe_castle(session, bss, out):
    """Isolate the 1-1 finish on the supported cartridge. Never edit the ROM."""
    ram = bss + RAM
    mem = session.mem

    # Bypass obstacles, clear the final staircase, then approach the pole.
    # Stop all RAM intervention before the flag collision.
    for target, height in ((0xBA2, 80), (0xC00, 40), (0xC48, 80)):
        for _ in range(2500):
            position = mem.read_u8(ram + 0x6D) * 256 + mem.read_u8(ram + 0x86)
            if position >= target:
                break
            mem.write_u8(ram + 0xCE, height)
            mem.write_u8(ram + 0x9F, 0)
            session._advance_ticks(20)
        else:
            raise AssertionError(f"did not reach x={target:#x}")
    compare_finish(session, bss, out)


def compare_finish(session, bss, out):
    ram = bss + RAM

    def read(offset):
        return session.mem.read_u8(ram + offset)

    for _ in range(300):
        if read(0x0E) in (4, 5):
            break
        session._advance_ticks(20)
    else:
        raise AssertionError("did not reach flag")
    session.end_hold(key="RIGHT")
    session._advance_ticks(200)
    start = session.save_snapshot()
    for mode in ("normal", "quick"):
        session.load_snapshot(start)
        if mode == "quick":
            session.begin_hold({"key": "QUICK"})
        t0 = session.ticks
        for i in range(600):
            mem = session.mem
            assert mem.read_u32(bss + FAULT) == 0
            if i % 10 == 0:
                print(
                    mode,
                    session.ticks - t0,
                    mem.read_u32(bss + nes.FRAMES),
                    hex(read(0x6D) * 256 + read(0x86)),
                    read(0xCE),
                    read(0x0E),
                    read(0x75C),
                    mem.read_bytes(ram + 0x7F8, 3).hex(),
                    mem.read_u32(bss + PRESENTED),
                )
                (out / f"{mode}{i}.png").write_bytes(session.frame_png())
            if read(0x75C) == 1 and read(0x0E) == 8:
                print(mode, "ready", session.ticks - t0)
                break
            session._advance_ticks(50)
        else:
            raise AssertionError("next level not reached")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--combo", action="store_true", help="also require independent simultaneous keys")
    parser.add_argument("--rom", type=Path, help="test a local cartridge instead of the controller demo")
    parser.add_argument("--timings", action="store_true", help="log transition frames at 5-tick resolution")
    parser.add_argument("--quick", action="store_true", help="hold QUICK from start screen to play")
    parser.add_argument("--castle", action="store_true", help="1-1 diagnostic, position player above obstacles")
    args = parser.parse_args()
    if (args.quick or args.timings or args.castle) and not args.rom:
        parser.error("--quick, --timings and --castle require --rom")
    rom = args.rom.read_bytes() if args.rom else demo_rom()
    if (
        args.castle
        and hashlib.sha256(rom).hexdigest() != "f61548fdf1670cffefcc4f0b7bdcdd9eaba0c226e3b74f8666071496988248de"
    ):
        parser.error("--castle requires the documented 1-1 test cartridge")
    out = ROOT / ("rom" if args.rom else "demo")
    if args.timings:
        out = out / "timings"
    if args.quick:
        out = out / "quick"
    if args.castle:
        out = out / "castle"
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
        if args.quick:
            session.begin_hold({"key": "QUICK"})
        if args.timings:
            last = -1
            for _ in range(2400):
                frame = mem.read_u32(bss + nes.FRAMES)
                if frame != last:
                    print(
                        "frame",
                        frame,
                        session.ticks,
                        mem.read_u32(bss + PRESENTED),
                        mem.read_u32(bss + nes.MASK),
                        mem.read_u32(bss + nes.BATCH),
                        hex(mem.read_u32(bss + nes.REGS)),
                    )
                    last = frame
                if frame >= 225:
                    break
                session._advance_ticks(5)
        capture(225, "play.png")
        if args.quick:
            session.end_hold(key="QUICK")
            session._advance_ticks(150)
        session.begin_hold({"key": "RIGHT"})
        if args.castle:
            probe_castle(session, bss, out)
            return
        capture(275, "held.png")
        capture(315, "right.png")
        session.begin_hold({"key": "SQL"})
        capture(mem.read_u32(bss + nes.FRAMES) + 8, "jump.png")
        assert mem.read_u32(bss + nes.PAD) == 0x81
        session.end_hold(key="SQL")
        session._advance_ticks(150)
        assert mem.read_u32(bss + nes.PAD) == 0x80
        session.end_hold(key="RIGHT")
        session._advance_ticks(300)
        assert mem.read_u32(bss + nes.PAD) == 0
    else:
        assert mem.read_u8(OAM + 3) == 124
        before = session.frame_raw()
        (out / "start.png").write_bytes(session.frame_png())

        def check_pad(expected):
            session._advance_ticks(250)
            actual = mem.read_u32(bss + nes.PAD)
            print(
                session.ticks,
                "PAD",
                hex(actual),
                "x",
                mem.read_u8(OAM + 3),
                "rows",
                mem.read_bytes(mem.read_u32(bss + nes.KEYS), 4).hex(),
            )
            assert actual == expected, (actual, expected)

        session.begin_hold({"key": "RIGHT"})
        check_pad(0x80)
        # Check movement before the 8-bit sprite coordinate can wrap.
        assert mem.read_u8(OAM + 3) > 124
        assert session.frame_raw() != before
        (out / "right.png").write_bytes(session.frame_png())
        session.begin_hold({"key": "SQL"})
        check_pad(0x81)
        session.end_hold(key="SQL")
        check_pad(0x80)
        if args.combo:
            session.begin_hold({"key": "ENT"})
            check_pad(0x81)
            session.end_hold(key="ENT")
            check_pad(0x80)
            session.begin_hold({"key": "MAIN"})
            check_pad(0x81)
            session.end_hold(key="RIGHT")
            check_pad(0x01)
            session.end_hold(key="MAIN")
            check_pad(0)
        else:
            session.end_hold(key="RIGHT")
            check_pad(0)
            session.begin_hold({"key": "SQL"})
            check_pad(1)
            session.begin_hold({"key": "LEFT"})
            check_pad(0x41)
            session.end_hold(key="LEFT")
            check_pad(1)
            session.end_hold(key="SQL")
            check_pad(0)
            for key, pad in (
                ("MENU", 8),
                ("ENT", 1),
                ("MAIN", 1),
                ("MODE", 2),
                ("M_CALL", 4),
                ("UP", 16),
                ("DOWN", 32),
                ("LEFT", 64),
            ):
                print(key)
                session.begin_hold({"key": key})
                check_pad(pad)
                session.end_hold(key=key)
                check_pad(0)
    check_rom()
    press("V_MHZ", 1800)
    assert mem.read_u8(state) == sd_loader.ST_BROWSE
    assert mem.read_u16(state + sd_loader.OFF_S_ACTIVE_FILES) == 0


if __name__ == "__main__":
    main()
