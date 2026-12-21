"""Compare stock PLUS and App Hub sweeps, starting each case from a cold-boot snapshot."""

import argparse
import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import iter_unpack
from unittest.mock import patch

from PIL import Image

from emu.core.storage import Mounts
from emu.hardware.board import rf
from emu.runtime.models import ID52_PLUS_MODEL
from emu.runtime.session import EmuSession
from emu.utils.icf import load_eeprom_file
from tools._id52.dat import unpack
from tools.apps.memory_scope import OUT, SCOPE, SLOTS, STATE
from tools.apps.memory_scope.extract_assets import PLUS_SHA256
from tools.analysis.paths import DEFAULT_EEPROM, PROBES, FIXTURES
from tools.apps.fw_resolve import BASE, resolve_profile


def main():
    parser = argparse.ArgumentParser()
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--plus", action="store_true", help="Run the unmodified ID-52 PLUS 1.13 reference")
    parser.add_argument("--extended", action="store_true", help="Exercise Stop, OFF, CALL, 41 slots and single-band MR")
    parser.add_argument("--out", type=Path, help="Directory for screenshots and sweep observations")
    target.add_argument("--bundle", choices=("122", "123", "125", "126", "127"))
    parser.add_argument("--dat", type=Path, help="Bundle DAT from a custom probe_bundle --out directory")
    parser.add_argument("--squelch-ticks", type=int, help="Override simulated squelch delay for this probe only")
    args = parser.parse_args()
    if args.squelch_ticks is not None and args.squelch_ticks < 0:
        parser.error("--squelch-ticks must be nonnegative")
    if args.dat and not args.bundle:
        parser.error("--dat requires --bundle to select the stock profile")
    if args.squelch_ticks is None:
        run(args)
    else:
        with patch.object(rf, "SQUELCH_TICKS", args.squelch_ticks):
            run(args)


def run(args):
    fw = args.bundle
    if args.plus:
        path = Path("52PLUSE113.dat")
        captures = args.out or PROBES / "plus113/scope"
    else:
        path = args.dat or (PROBES / fw / "bundle/id52-bundle.dat" if fw else OUT / "memory-scope.dat")
        captures = args.out or path.parent / "rf"
    captures.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if args.plus and digest != PLUS_SHA256:
        raise ValueError("The PLUS observation points require stock 52PLUSE113.dat")
    parts, _ = unpack(raw)
    rom, sub, dsp, flash = [d for _, d in parts]
    if args.plus:
        # Match the physical RX reset vector and the Sub-CPU version reported to the firmware.
        sub_path = captures / "component2.bin"
        sub_path.write_bytes(sub)
        eeprom = load_eeprom_file(Path("52P_USA_240527.icf"))
        s = EmuSession(rom.rjust(0x200000, b"\xff"), flash, dsp_rom=dsp, eeprom=eeprom,
                       model=ID52_PLUS_MODEL, mounts=Mounts(inputs={"sub-code": sub_path}), diagnostics=False)
        sweep_pc = 0xFFF19989  # Return from the main-band frequency resolver at 0xFFEC58AE.
        cursor, stride, state, flags = 0x3FA38, 0xF8, 0x3FA38, 0x3D7B2
    else:
        profile = resolve_profile((FIXTURES / (fw or "127") / "component1.bin").read_bytes())
        eeprom = DEFAULT_EEPROM.read_bytes()
        s = EmuSession(rom, flash, dsp_rom=dsp, eeprom=eeprom, diagnostics=False)
        sweep_pc = BASE + profile.scope_disp1 + 4
        cursor = profile.settings_base + (SCOPE - 0x3BBD4)
        stride, state, flags = 76, STATE, profile.settings_base + 0x1B64
    report = {
        "dat_sha256": digest,
        "eeprom_sha256": sha256(eeprom).hexdigest(),
        "squelch_ticks": rf.SQUELCH_TICKS,
        "sweeps": {},
        "frames": {},
    }
    s._advance_ticks(6500)
    s.handle_action({"type": "rf", "signals": [
        {"frequency_hz": 145970000, "bandwidth_hz": 20000, "strength": 30},
        {"frequency_hz": 146010000, "bandwidth_hz": 4000, "strength": 55},
        {"frequency_hz": 146035000, "bandwidth_hz": 10000, "strength": 100},
        {"frequency_hz": 440000000, "bandwidth_hz": 12500, "strength": 100},
    ]})
    boot = s.save_snapshot()
    if not fw and not args.plus:
        assert s.mem.read_u32(0x9694) == STATE + 2 * STRIDE

    def press(key, wait=550):
        s.handle_action({"type": "key", "key": key, "ticks": 100})
        s._advance_ticks(wait)

    def sample(name):
        png = s.render_png()
        (captures / f"{name}.png").write_bytes(png)
        with Image.open(BytesIO(png)) as image:
            rgb = image.convert("RGB")
        frame = {"tick": s.ticks, "flags": s.mem.read_u8(flags) & 7}
        if name in ("active", "vfo_active", "controls", "selected", "quick", "call_active", "band_quick", "band_controls"):
            frame["menu_sha256"] = sha256(rgb.crop((12, 22, 295, 221)).tobytes()).hexdigest()
        else:
            # Ignore the moving orange cursor and clock. Measure the light-theme blue trace only.
            bottom = 190 if name.startswith("single_band_") else 182
            scope = rgb.crop((18, 144, 315, bottom))
            pixels = scope.load()
            mask = bytes(pixels[x, y] == (57, 109, 148) for y in range(scope.height) for x in range(scope.width))
            frame.update(blue_pixels=sum(mask), blue_sha256=sha256(mask).hexdigest())
        report["frames"][name] = frame
        print(name, s.ticks, s.mem.read_bytes(flags, 6).hex(), flush=True)

    def valid_slots(count):
        # PLUS leaves the padding byte FF, the plugin initializes it to 00.
        slots = s.mem.read_bytes(state + SLOTS, count * 4)
        return [(i, bank, ch) for i, (bank, ch) in enumerate(iter_unpack(">BxH", slots)) if ch != 0xFFFF]

    hits = []

    def observe(cpu, mem):
        band = cpu.r[8]
        hits.append((mem.read_u8(cursor + stride * band + 2), cpu.r[1]))
        return False

    def record(name):
        report["sweeps"][name] = sorted(set(hits))

    for case in ("vfo", "mr"):
        s.load_snapshot(boot)
        s.hooks.register(sweep_pc, observe)
        hits.clear()
        if case == "mr":
            press("M_CALL")
        for key in ["MENU", "DOWN", "ENT"]:
            press(key)
        s._advance_ticks(2200)
        sample(case)
        record(case)
        print(case, sorted(set(hits))[:4], len(set(hits)), flush=True)
        if case == "vfo":
            assert set(hits) == {(i, 145935000 + 5000 * i) for i in range(31)}, sorted(set(hits))
            press("QUICK", 1200)
            sample("vfo_active")
        else:
            assert set(hits) == {(15, 146010000), (16, 440000000)}
            valid = valid_slots(31)
            assert valid == [(15, 0, 0), (16, 0, 1)], valid
            s.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 1, "ticks": 200})
            s._advance_ticks(1400)
            hits.clear()
            s._advance_ticks(2200)
            record("dial")
            print("dial", sorted(set(hits)), flush=True)
            assert set(hits) == {(14, 146010000), (15, 440000000)}
            sample("dial")
            press("QUICK", 1800)
            sample("active")
            if args.extended:
                active = s.save_snapshot()
                for name, downs, expected in (("stop", 2, 4), ("off", 0, 0)):
                    s.load_snapshot(active)
                    s.hooks.register(sweep_pc, observe)
                    for _ in range(downs):
                        press("DOWN")
                    sample(name + "_selected")
                    press("ENT", 1200)
                    hits.clear()
                    s._advance_ticks(2000)
                    sample(name)
                    record(name)
                    assert not hits, (name, sorted(set(hits)))
                    assert s.mem.read_u8(flags) & 4 == expected, name
    s.load_snapshot(boot)
    press("M_CALL")
    press("QUICK", 1600)
    for _ in range(15):
        press("DOWN")
    s._advance_ticks(1100)
    sample("quick")
    press("ENT", 1500)
    sample("controls")
    s.hooks.register(sweep_pc, observe)
    controls = s.save_snapshot()
    for single in (True, False):
        s.load_snapshot(controls)
        s.hooks.register(sweep_pc, observe)
        hits.clear()
        if not single:
            press("DOWN", 1600)
            sample("selected")
        press("ENT", 1600)
        record("single_start" if single else "continuous_start")
        print("started", sorted(set(hits)), flush=True)
        assert set(hits) == {(15, 146010000), (16, 440000000)}
        hits.clear()
        s._advance_ticks(2000)
        record("single" if single else "continuous")
        sample("single" if single else "continuous")
        assert set(hits) == (set() if single else {(15, 146010000), (16, 440000000)})

    if args.extended:
        s.load_snapshot(boot)
        press("QUICK", 1200)
        for _ in range(12):
            press("DOWN")
        sample("band_quick")
        press("ENT", 1200)
        sample("band_controls")
        s.load_snapshot(boot)
        s.handle_action({"type": "key_hold", "key": "V_MHZ"})
        s._advance_ticks(1400)
        s.handle_action({"type": "key_release"})
        s._advance_ticks(700)
        sample("call")
        for key in ("MENU", "DOWN", "ENT", "QUICK"):
            press(key, 700)
        sample("call_active")
        s.load_snapshot(boot)
        for key in ("MENU", "RIGHT", "RIGHT", "DOWN", "DOWN", "ENT", "DOWN", "DOWN", "ENT"):
            press(key, 700)
        sample("settings")
        press("ENT", 700)
        sample("editor")
        press("DOWN")
        press("ENT", 1000)
        sample("fix_selected")
        mode = 0x3D792 if args.plus else profile.settings_base + 6981
        assert s.mem.read_u8(mode) == 1
        # Displayed Steps is independent of Scope Mode. Choose +/-20 in the next editor.
        press("DOWN")
        press("ENT", 700)
        sample("steps_editor")
        press("DOWN")
        press("ENT", 1000)
        assert s.mem.read_u8(mode + 2) == 1
        press("MENU", 1000)
        press("M_CALL")
        press("MENU", 1000)
        # The cursor is still on SET, not on the first icon.
        for key in ("LEFT", "LEFT", "UP", "ENT"):
            press(key)
        s.hooks.register(sweep_pc, observe)
        for name, center in (("fix", 20), ("fix_dial", 19)):
            if name == "fix_dial":
                s.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 1, "ticks": 200})
                s._advance_ticks(1400)
            hits.clear()
            s._advance_ticks(2200)
            sample(name)
            record(name)
            valid = valid_slots(41)
            assert valid == [(center, 0, 0), (center + 1, 0, 1)], valid
            assert set(hits) == {(center, 146010000), (center + 1, 440000000)}, sorted(set(hits))

        # The foreground S-meter can be full even if the other receiver misses every slot.
        s.load_snapshot(boot)
        s.handle_action({"type": "key", "key": "MAIN", "ticks": 1300})
        s._advance_ticks(650)
        press("M_CALL")
        s.handle_action({"type": "rf", "signals": [
            {"frequency_hz": 146010000, "bandwidth_hz": 4000, "strength": 100}
        ]})
        s._advance_ticks(1200)
        for key in ("MENU", "DOWN", "ENT"):
            press(key)
        s._advance_ticks(2200)
        sample("single_band_mr")
        s.handle_action({"type": "rf", "signals": []})
        s._advance_ticks(1200)
        sample("single_band_clear")
        if args.squelch_ticks is None:
            assert report["frames"]["single_band_mr"]["blue_pixels"] > 0
            assert report["frames"]["single_band_clear"]["blue_pixels"] == 0
    (captures / "sweeps.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
