"""Capture stock ID-50/ID-52 PLL writes and ADC reads around Band Scope."""

import argparse
from pathlib import Path

from emu.hardware.onchip.gpio import PORTA, PORTF
from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.analysis.probe_hw import create_runtime_session, create_session


def main(fw, mode=None, out=None):
    default_dir = PROBES / Path(fw).resolve().name / "rf"
    out = out or default_dir
    out.mkdir(parents=True, exist_ok=True)
    direct = fw == "50J105"
    s = create_runtime_session(default_dir / "device", 6500) if direct else create_session(fw, str(DEFAULT_EEPROM), 6500)
    boot = s.save_snapshot()
    events = []

    def record(regs):
        events.append((s.ticks, "pll", *s.rf.tuned, regs[12:].hex()))

    last = s.rf.tuned.copy()
    if direct:
        def latch(port, pin, old, new):
            if new and last != s.rf.tuned:
                last[:] = s.rf.tuned
                events.append((s.ticks, "pll", *last, pin))
        for pin in (2, 3):
            s.gpio.watch_pin(PORTA, pin, latch)
    else:
        assert s.subcpu is not None
        s.subcpu.watch_tx_range(8, 14, record)
    s.gpio.watch_pin(PORTF, 5, lambda *args: events.append((s.ticks, "busy", *args)))
    read = s.adc.get_channel

    def observe(unit, channel):
        value = read(unit, channel)
        if unit == 0 and channel in (6, 7):
            events.append((s.ticks, "adc", channel, s.rf.tuned[channel - 6], value))
        return value

    if mode == "receive":
        s.rf.configure([dict(frequency_hz=s.rf.tuned[0], bandwidth_hz=4000, strength=100)])
        s._advance_ticks(1200)
        print(s.rf.state(), s.busy_led_on())
        (out / "receive.png").write_bytes(s.render_png())
        assert s.rf.activity(0) == "receiving" and s.busy_led_on()
        return

    if mode == "ptt":
        s.begin_hold({"key": "PTT"})
        for duration in (300, 900, 600):
            if duration == 600:
                s.end_hold()
            s._advance_ticks(duration)
            print(s.ticks, s.tx_led_on(), s.subcpu.tx_regs[20:22].hex() if s.subcpu else "-", events, flush=True)
            events.clear()
        return

    s.adc.get_channel = observe  # type: ignore[method-assign]
    for case, keys in [
        ("air", ["MAIN_LONG", "QUICK", "ENT", "RIGHT", "ENT", "V_MHZ", "-6", "V_MHZ", "-10", "-10"]),
        ("single", ["MAIN_LONG"]),
        ("dual", []),
        ("dual_b", ["MAIN"]),
        ("single_b", ["MAIN", "MAIN_LONG"]),
    ]:
        if direct and case == "air":
            keys = keys[:5]
        if mode and case != mode:
            continue
        s.load_snapshot(boot)
        events.clear()
        menu = ["MENU", "DOWN", "RIGHT", "ENT"] if direct else ["MENU", "DOWN", "ENT"]
        step = 25000 if case == "air" else 20000
        offset = 2 * step if direct else 25000
        idle = s.rf.tuned.copy()
        for key in keys + ["idle", *menu, "scope"]:
            if key not in ("idle", "scope"):
                if key.startswith("-"):
                    s.handle_action(dict(type="encoder", encoder="DIAL", delta=int(key), ticks=200))
                else:
                    s.handle_action(dict(type="key", key="MAIN" if key == "MAIN_LONG" else key,
                                         ticks=1300 if key == "MAIN_LONG" else 100))
                s._advance_ticks(650)
                continue
            if key == "idle":
                idle = s.rf.tuned.copy()
                s.rf.configure([dict(frequency_hz=hz + offset, bandwidth_hz=4000, strength=100)
                                for hz in s.rf.tuned if hz])
                if direct:
                    last[:] = idle
                events.clear()
            s._advance_ticks(2000)
            (out / f"{case}-{key}.png").write_bytes(s.render_png())
            (out / f"{case}-{key}.txt").write_text("\n".join(map(str, events)))
            writes = [row for row in events if row[1] == "pll"]
            print(case, key, s.rf.state()["activity"], s.subcpu.tx_regs[20:22].hex() if s.subcpu else "-",
                  s.mem.read_u8(0x4BDFC) if fw == "127" else "-",
                  [len({row[i] for row in writes}) for i in (2, 3)], flush=True)
            print("BUSY", s.busy_led_on(), [e for e in events if e[1] == "busy"][:5], flush=True)
            if key == "scope":
                band = int(case in ("single", "dual_b"))
                assert s.rf.activity(band) == "scanning"
                if case.startswith("single"):
                    assert not any(e[1] == "busy" for e in events)
                elif not direct:
                    # A self-sweep can open squelch briefly on an injected signal.
                    # Each rising edge must follow an in-band PLL write within one dwell.
                    for e in events:
                        if e[1] == "busy" and e[-1]:
                            assert any(0 <= e[0] - w[0] <= 50 and w[2 + band] == idle[band] + offset
                                       for w in writes), e
                target = idle[1] if case.endswith("_b") else idle[0]
                if direct:
                    # Waking the idle PLL briefly restores its previous channel before slot zero.
                    start = next(i for i, e in enumerate(events) if e[1] == "pll" and e[2 + band] == target - 15 * step)
                    events = events[start:]
                    writes = [e for e in events if e[1] == "pll"]
                    assert {row[2 + band] for row in writes} == {target + i * step for i in range(-15, 16)}
                assert len({row[2 + band] for row in writes}) == 31
                assert {row[3 - band] for row in writes} == {idle[1 - band]}
                if fw == "127":
                    assert s.mem.read_u8(0x4BDFC) == int(case.startswith("single"))
                assert {e[2:] for e in events if e[1] == "adc" and e[-1]} == {
                    (6 + band, target + offset, (344 if direct else 350) if case == "air" else 328)
                }
                indices = [i for i, e in enumerate(events) if e[1] == "pll"]
                delays = []
                sampled = set()
                missed = []
                for start, stop in zip(indices, indices[1:]):
                    reads = [e for e in events[start + 1:stop] if e[1:3] == ("adc", 6 + band)]
                    hz = events[start][2 + band]
                    if direct and not reads:
                        missed.append((events[start][0], hz, events[stop][0] - events[start][0]))
                        continue
                    assert reads and reads[0][3] == hz
                    sampled.add(hz)
                    delays.append(reads[0][0] - events[start][0])
                if direct:
                    print("Unsampled dwells (tick, Hz, duration)", missed, flush=True)
                    assert sampled == {row[2 + band] for row in writes}
                print("ADC delays", len(delays), min(delays), max(delays), flush=True)
            events.clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fw")
    parser.add_argument("mode", nargs="?", choices=("receive", "ptt", "air", "single", "dual", "dual_b", "single_b"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    main(args.fw, args.mode, args.out)
