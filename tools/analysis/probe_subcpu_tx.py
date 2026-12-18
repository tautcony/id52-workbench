"""记录主 CPU 发往 Sub-CPU 的 TX 帧，比较空闲与 PTT 按住时的差异（1.27）。

用法：uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_subcpu_tx
"""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable

from emu.runtime.session import EmuSession
from tools.analysis.paths import DEFAULT_EEPROM
from tools.analysis.probe_hw import create_session


def capture(session, action, ticks):
    frames: list[bytes] = []
    orig = session.subcpu._process_tx_frame

    def hook(frame):
        frames.append(bytes(frame))
        orig(frame)

    session.subcpu._process_tx_frame = hook
    try:
        if action:
            action(session)
        session._advance_ticks(ticks)
    finally:
        session.subcpu._process_tx_frame = orig
    return Counter(frames)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fw", default="127")
    ap.add_argument("--eeprom", default=str(DEFAULT_EEPROM))
    ap.add_argument("--boot-ticks", type=int, default=6500)
    ap.add_argument("--ticks", type=int, default=600)
    ap.add_argument("--keys", default="PTT")
    args = ap.parse_args()
    session = create_session(args.fw, args.eeprom, args.boot_ticks)
    state = session.save_snapshot()
    runs: dict[str, Callable[[EmuSession], None] | None] = {"idle": None}
    for k in args.keys.split(","):
        runs[k] = lambda s, k=k: s.begin_hold({"key": k})
    base = None
    for name, act in runs.items():
        session.load_snapshot(state)
        c = capture(session, act, args.ticks)
        if base is None:
            base = c
        print(f"== {name}: {sum(c.values())} frames, {len(c)} unique")
        for f, n in sorted(c.items()):
            tag = "" if f in base else "  [NEW vs idle]"
            print(f"  x{n} {f.hex()}{tag}")


if __name__ == "__main__":
    main()
