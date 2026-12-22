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
from tools._id52.dat import pack, unpack, word_swap
from tools.analysis.paths import DEFAULT_EEPROM, FIXTURES, PROBES, input_name
from tools.apps.fw_resolve import BASE, resolve_profile
from tools.apps.memory_scope import FREQ, OUT, SCOPE, SLOTS, STATE, STRIDE
from tools.apps.memory_scope.extract_assets import PLUS_SHA256


def check_mr_samples(samples, *, delayed=False):
    """Default RF fixture, 31 slots. PLUS skips the gate on empty slots."""
    expected = {15: (146010000, 125, 4), 16: (440000000, 215, 8)}
    seen = set()
    for row in samples:
        slot = row["slot"]
        if slot not in expected:
            assert (row["arssi"], row["bar"]) == (0, 0), row
            continue
        seen.add(slot)
        assert (row["freq"], row["arssi"], row["bar"]) == expected[slot], row
        assert (row["sweeping"], row["mode"]) == (1, 0), row
        if not delayed:
            assert row["squelch"] == 1, row
    assert seen == set(expected), seen


def raw_display_dat(raw):
    """Diagnostic A/B only: skip the two display clears without changing audio or RF."""
    parts, meta = unpack(raw)
    images = [data for _, data in parts]
    rx = bytearray(word_swap(images[0]))
    gate = FREQ + 0xB00
    pattern = bytes.fromhex("610e 2106 660d 660c a901 5b19 02")
    if rx.count(pattern, gate, gate + 0x50) != 1:
        raise ValueError("Expected the original Memory Scope display gate")
    pos = rx.index(pattern, gate, gate + 0x50) + 2
    rx[pos] = 0x2E  # BNE.B -> BRA.B to gate_done
    images[0] = word_swap(rx)
    blocks = [raw[c["offset"]:c["offset"] + c["stored_size"]] for c in meta["components"]]
    result = pack(images, meta["header_versions"], preserved=[None, *blocks[1:]])
    if [data for _, data in unpack(result)[0]] != images:
        raise ValueError("Diagnostic DAT readback mismatch")
    return result


def main():
    parser = argparse.ArgumentParser()
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--plus", action="store_true", help="Run the unmodified ID-52 PLUS 1.13 reference")
    parser.add_argument("--extended", action="store_true", help="Exercise Stop, OFF, CALL, 41 slots and single-band MR")
    parser.add_argument("--out", type=Path, help="Directory for screenshots and sweep observations")
    target.add_argument("--bundle", choices=("122", "123", "125", "126", "127"))
    parser.add_argument("--dat", type=Path, help="Bundle DAT from a custom probe_bundle --out directory")
    parser.add_argument("--squelch-ticks", type=int, help="Override simulated squelch delay for this probe only")
    parser.add_argument("--check-bars", action="store_true", help="Require both MR bars even with delayed squelch")
    parser.add_argument("--raw-display", action="store_true", help="Build and probe a display-only diagnostic DAT")
    args = parser.parse_args()
    if args.raw_display and not (args.bundle == "127" and args.dat and args.out):
        parser.error("--raw-display requires --bundle 127, --dat and a separate --out")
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
        captures = args.out or (PROBES / fw / "scope" / input_name(path) if args.dat else path.parent / "rf")
    captures.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes()
    if args.raw_display:
        dest = captures / "scope-raw.dat"
        if dest.resolve() == path.resolve():
            raise ValueError("Refusing to overwrite the source bundle")
        raw = raw_display_dat(raw)
        dest.write_bytes(raw)
    digest = sha256(raw).hexdigest()
    if args.plus and digest != PLUS_SHA256:
        raise ValueError("The PLUS observation points require stock 52PLUSE113.dat")
    parts, _ = unpack(raw)
    rom, sub, dsp, flash = [d for _, d in parts]
    profile = None
    if args.plus:
        # Match the physical RX reset vector and the Sub-CPU version reported to the firmware.
        sub_path = captures / "component2.bin"
        sub_path.write_bytes(sub)
        eeprom = load_eeprom_file(Path("52P_USA_240527.icf"))
        s = EmuSession(rom.rjust(0x200000, b"\xff"), flash, dsp_rom=dsp, eeprom=eeprom,
                       model=ID52_PLUS_MODEL, mounts=Mounts(inputs={"sub-code": sub_path}), diagnostics=False)
        sweep_pc = 0xFFF19989  # Return from the main-band frequency resolver at 0xFFEC58AE.
        clear_pcs = (0xFFEC4291, 0xFFEC42A9)
        cursor, stride, state, flags = 0x3FA38, 0xF8, 0x3FA38, 0x3D7B2
    else:
        profile = resolve_profile((FIXTURES / (fw or "127") / "component1.bin").read_bytes())
        eeprom = DEFAULT_EEPROM.read_bytes()
        s = EmuSession(rom, flash, dsp_rom=dsp, eeprom=eeprom, diagnostics=False)
        sweep_pc = BASE + profile.scope_disp1 + 4
        clear_pcs = (BASE + profile.fn_scope_clear_all - 0x18, BASE + profile.fn_scope_clear_all)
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
            assert pixels is not None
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

    # Capture each sample on both sides of the gate, before the LCD consumes it.
    if args.plus:
        gate_in, gate_out = 0xFFEC51F4, 0xFFEC5213
    else:
        assert profile is not None
        gate_in, gate_out = BASE + profile.scope_gate, BASE + profile.scope_gate + 4
    samples = []
    bar = 10 if args.plus else 13

    def before_gate(cpu, mem):
        band = cpu.r[13 if args.plus else 11]
        if args.plus:
            receiver = cpu.r[11]
            base = 0x42068 + receiver * 0x34
            sq = 0x42068 + receiver * 24 + 1128
            sweeping = mem.read_u8(base + 46)
        else:
            assert profile is not None
            receiver = band ^ int(bool(mem.read_u8(profile.ram_single_band)))
            base = profile.ram_rx_base + receiver * 0x30
            sq = profile.ram_rx_base + receiver * 24 + profile.rx_sq_off
            sweeping = int((mem.read_u8(flags + band) & 5) == 5)
        samples.append(dict(
            tick=s.ticks, band=band, rx=receiver, slot=mem.read_u8(cursor + stride * band + 2),
            freq=mem.read_u32(base), mode=mem.read_u8(base + 9), tone=mem.read_u8(base + (27 if args.plus else 23)),
            swap=mem.read_u8(base + (45 if args.plus else 41)), sweeping=sweeping,
            inhibit=mem.read_u8(base + (36 if args.plus else 32)), squelch=mem.read_u8(sq),
            initial=mem.read_u8(sq + 2), recording_input=mem.read_u8(sq + 3),
            raw=cpu.r[12], bar_before=cpu.r[bar],
        ))
        return False

    def after_gate(cpu, mem):
        # PLUS also jumps directly to the continuation for skipped slots.
        if samples and "bar" not in samples[-1]:
            samples[-1].update(arssi=cpu.r[12], bar=cpu.r[bar])
        return False

    for case in ("vfo", "mr"):
        s.load_snapshot(boot)
        s.hooks.register(sweep_pc, observe)
        hits.clear()
        if case == "mr":
            press("M_CALL")
            s.hooks.register(gate_in, before_gate)
            s.hooks.register(gate_out, after_gate)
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
            s.hooks.unregister(gate_in)
            s.hooks.unregister(gate_out)
            report["mr_samples"] = samples
            (captures / "mr_samples.json").write_text(json.dumps(samples, indent=2) + "\n")
            assert samples and all("bar" in row for row in samples)
            if args.raw_display:
                for row in samples:
                    assert (row["raw"], row["bar_before"]) == (row["arssi"], row["bar"]), row
            if args.squelch_ticks is None or args.check_bars:
                check_mr_samples(samples, delayed=args.squelch_ticks is not None)
            valid = valid_slots(31)
            assert valid == [(15, 0, 0), (16, 0, 1)], valid
            clear_hits = []
            for cpc in clear_pcs:
                s.hooks.register(cpc, lambda cpu, mem, p=cpc: (clear_hits.append((s.ticks, hex(p))), False)[1])
            s.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 1, "ticks": 200})
            s._advance_ticks(1400)
            assert not clear_hits, f"Unexpected scope clear on MR DIAL: {clear_hits}"
            report["mr_dial_clears"] = len(clear_hits)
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
        if single:
            # With sweeping stopped, DIAL +1 must shift the drawn bars instead of wiping the scope.
            s.handle_action({"type": "encoder", "encoder": "DIAL", "delta": 1, "ticks": 200})
            s._advance_ticks(400)
            sample("single_dial")
            assert not hits, f"Unexpected sweep after single_dial: {sorted(set(hits))}"
            assert report["frames"]["single_dial"]["blue_pixels"] > 0
            assert report["frames"]["single_dial"]["blue_sha256"] != report["frames"]["single"]["blue_sha256"]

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
        if args.plus:
            mode = 0x3D792
        else:
            assert profile is not None
            mode = profile.settings_base + 6981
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
            if name == "fix":
                # VFO Scope Mode = FIX must be forced to Center in MR (no green FIX marker line).
                with Image.open(captures / "fix.png") as fix_img:
                    fix_rgb = fix_img.convert("RGB")
                fix_raw = fix_rgb.crop((18, 140, 315, 190)).tobytes()
                green_marker = sum(
                    1
                    for i in range(0, len(fix_raw), 3)
                    if fix_raw[i + 1] > 140 and fix_raw[i] < 60 and fix_raw[i + 2] < 60
                )
                report["fix_mr_green_marker_pixels"] = green_marker
                assert green_marker == 0, f"Spurious green FIX marker in MR scope: {green_marker}"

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
        if not args.plus:
            # Cold boot with Scope already ON in MR + uninitialized Expansion RAM (0x00FF9471).
            cold_eeprom = bytes(s.eeprom)
            s_cold = EmuSession(rom, flash, dsp_rom=dsp, eeprom=cold_eeprom, diagnostics=False)
            for i in range(len(s_cold.mem.ram_high)):
                s_cold.mem.ram_high[i] = ((i * 37 + 13) % 15) + 1
            s_cold._advance_ticks(7500)
            wf_dirty = sum(1 for b in s_cold.mem.ram_high[0x9471 : 0x9471 + 0x1338] if b != 0)
            report["cold_boot_wf_dirty_bytes"] = wf_dirty
            assert wf_dirty == 0, f"Uninitialized waterfall RAM not cleared on cold boot: {wf_dirty}"
    (captures / "sweeps.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
