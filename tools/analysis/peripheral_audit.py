"""Windowed reports from MemoryBus diagnostics, without re-reading devices."""
from __future__ import annotations

import json
from argparse import Namespace
from typing import Any

from emu.core.memory import MemoryBus
from emu.runtime.session import EmuSession


def start_window(mem: MemoryBus) -> None:
    mem.mmio_stats.clear()
    mem.unimplemented_mmio.clear()
    mem.poll_warnings.clear()
    mem._poll_state.clear()
    mem.diagnostics_enabled = True


def binding_name(mem: MemoryBus, addr: int) -> str:
    if addr in mem.mmio_reads or addr in mem.mmio_writes:
        return "callback"
    register = mem._register_at.get(addr)
    if register:
        return register[0].name or "register"
    region = mem._region_at(addr)
    return (region.name or "region") if region else "unknown"


def report(mem: MemoryBus, scenario: str, idle: dict | None = None) -> dict:
    polls = {warning.address for warning in mem.poll_warnings}
    rows = []
    for addr, stat in mem.mmio_stats.items():
        row = stat.as_dict()
        row.update(peripheral=binding_name(mem, addr), bound=mem.is_mmio_bound(addr),
                   unhandled=addr in mem.unimplemented_mmio, poll=addr in polls)
        if idle is not None:
            base = idle.get(row["address"], {})
            row.update(new=not base, delta_reads=stat.reads - base.get("reads", 0),
                       delta_writes=stat.writes - base.get("writes", 0),
                       last_value_changed=bool(base) and base["last_value"] != stat.last_value)
        rows.append(row)
    rows.sort(key=lambda r: (not r["unhandled"], -(r["reads"] + r["writes"]), r["address"]))
    return {"scenario": scenario, "addresses": len(rows),
            "unhandled_addresses": len(mem.unimplemented_mmio),
            "poll_warnings": [w.as_dict() for w in mem.poll_warnings], "rows": rows}


def run_audit(session: EmuSession, args: Namespace) -> None:
    windows = []
    if args.include_boot:
        windows.append(report(session.mem, "boot"))
    state = session.save_snapshot() if args.key else None
    idle: dict[int, dict[str, Any]] | None = None
    for key in [None, *args.key]:
        if state is not None:
            session.load_snapshot(state)
        start_window(session.mem)
        if key:
            session.begin_hold({"key": key})
        session._advance_ticks(args.ticks)
        window = report(session.mem, f"KEY={key}" if key else "idle", idle)
        windows.append(window)
        if key is None:
            idle = {r["address"]: r for r in window["rows"]}
        elif idle is not None:
            window["idle_only"] = sorted(idle.keys() - {r["address"] for r in window["rows"]})

    if args.json:
        source = ({"runtime_dir": str(args.runtime_dir)} if args.runtime_dir is not None
                  else {"fw": args.fw, "eeprom": args.eeprom})
        print(json.dumps({**source, "boot_ticks": args.boot_ticks,
                          "ticks": args.ticks, "windows": windows}, indent=2))
        return
    for window in windows:
        print(f'{window["scenario"]}: {window["addresses"]} addresses, '
              f'{window["unhandled_addresses"]} unhandled, {len(window["poll_warnings"])} poll warnings')
        print("Address    Binding                  Reads   Writes First PC   Last PC    Last value Flags")
        for r in window["rows"]:
            flags = [k for k in ("unhandled", "poll", "new", "last_value_changed") if r.get(k)]
            if "delta_reads" in r:
                flags.append(f'ΔR={r["delta_reads"]:+d} ΔW={r["delta_writes"]:+d}')
            print(f'{r["address"]} {r["peripheral"]:22} {r["reads"]:8} {r["writes"]:8} '
                  f'{r["first_pc"] or "-":10} {r["last_pc"] or "-":10} {r["last_value"]:#010x} {" ".join(flags)}')
        if window.get("idle_only"):
            print("Idle only:", *window["idle_only"])
