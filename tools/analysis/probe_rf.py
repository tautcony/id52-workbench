"""Capture stock ID-52 PLL writes and ADC reads around Band Scope."""

import sys
from pathlib import Path

from emu.hardware.onchip.gpio import PORTF
from tools.analysis.paths import DEFAULT_EEPROM
from tools.analysis.probe_hw import create_session


def main(fw):
    out = Path("build/probes") / fw / "rf"
    out.mkdir(parents=True, exist_ok=True)
    s = create_session(fw, str(DEFAULT_EEPROM), 6500)
    boot = s.save_snapshot()
    events = []

    def record(regs):
        events.append((s.ticks, "pll", *s.rf.tuned, regs[12:].hex()))

    s.subcpu.watch_tx_range(8, 14, record)
    s.gpio.watch_pin(PORTF, 5, lambda *args: events.append((s.ticks, "busy", *args)))
    read = s.adc.get_channel

    def observe(unit, channel):
        value = read(unit, channel)
        if unit == 0 and channel in (6, 7):
            events.append((s.ticks, "adc", channel, s.rf.tuned[channel - 6], value))
        return value

    if sys.argv[2:] == ["receive"]:
        s.rf.configure([dict(frequency_hz=s.rf.tuned[0], bandwidth_hz=4000, strength=100)])
        s._advance_ticks(1200)
        print(s.rf.state(), s.busy_led_on())
        (out / "receive.png").write_bytes(s.render_png())
        assert s.rf.activity(0) == "receiving" and s.busy_led_on()
        return

    if sys.argv[2:] == ["ptt"]:
        s.begin_hold({"key": "PTT"})
        for duration in (300, 900, 600):
            if duration == 600:
                s.end_hold()
            s._advance_ticks(duration)
            print(s.ticks, s.tx_led_on(), s.subcpu.tx_regs[20:22].hex(), events, flush=True)
            events.clear()
        return

    s.adc.get_channel = observe
    for case, keys in [
        ("air", ["MAIN_LONG", "QUICK", "ENT", "RIGHT", "ENT", "V_MHZ", "-6", "V_MHZ", "-10", "-10"]),
        ("single", ["MAIN_LONG"]),
        ("dual", []),
        ("dual_b", ["MAIN"]),
        ("single_b", ["MAIN", "MAIN_LONG"]),
    ]:
        if len(sys.argv) > 2 and case != sys.argv[2]:
            continue
        s.load_snapshot(boot)
        events.clear()
        for key in keys + ["idle", "MENU", "DOWN", "ENT", "scope"]:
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
                s.rf.configure([dict(frequency_hz=hz + 25000, bandwidth_hz=4000, strength=100)
                                for hz in s.rf.tuned if hz])
                events.clear()
            s._advance_ticks(2000)
            (out / f"{case}-{key}.png").write_bytes(s.render_png())
            (out / f"{case}-{key}.txt").write_text("\n".join(map(str, events)))
            writes = [row for row in events if row[1] == "pll"]
            print(case, key, s.rf.state()["activity"], s.subcpu.tx_regs[20:22].hex(),
                  s.mem.read_u8(0x4BDFC) if fw == "127" else "-",
                  [len({row[i] for row in writes}) for i in (2, 3)], flush=True)
            print("BUSY", s.busy_led_on(), [e for e in events if e[1] == "busy"][:5], flush=True)
            if key == "scope":
                band = int(case in ("single", "dual_b"))
                assert s.rf.activity(band) == "scanning"
                assert not any(e[1] == "busy" for e in events)
                assert len({row[2 + band] for row in writes}) == 31
                assert {row[3 - band] for row in writes} == {idle[1 - band]}
                if fw == "127":
                    assert s.mem.read_u8(0x4BDFC) == int(case.startswith("single"))
                target = max(idle) if case.endswith("_b") else idle[0]
                assert {e[2:] for e in events if e[1] == "adc" and e[-1]} == {
                    (6 + band, target + 25000, 350 if case == "air" else 328)
                }
                indices = [i for i, e in enumerate(events) if e[1] == "pll"]
                delays = []
                for start, stop in zip(indices, indices[1:]):
                    reads = [e for e in events[start + 1:stop] if e[1:3] == ("adc", 6 + band)]
                    assert reads and reads[0][3] == events[start][2 + band]
                    delays.append(reads[0][0] - events[start][0])
                print("ADC delays", len(delays), min(delays), max(delays), flush=True)
            events.clear()


if __name__ == "__main__":
    main(sys.argv[1])
