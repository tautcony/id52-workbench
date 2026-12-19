"""Reusable hardware probing CLI and helpers for ID-52 firmware analysis.

Run from repo root with PyPy for speed:
  uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_hw <subcommand>
"""
from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from emu.core.storage import PARTS
from emu.hardware.board.keypad import ALL_KEY_NAMES
from emu.runtime.images import IMAGES, open_directory, require_size
from emu.runtime.session import EmuSession
from emu.utils.icf import load_eeprom_file
from tools.analysis.paths import DEFAULT_EEPROM, FIXTURES

ROM_BASE = 0xFFE00000

# Pins driven by modeled buses/peripherals; skipped by default in scan-gpio.
_BUS_PINS: frozenset[tuple[int, int]] = frozenset({
    (1, 4), (1, 5), (1, 6),          # I2C EEPROM SDA/SCL, SPI Flash CS#
    (2, 5),                          # DSP CS#
    (3, 4),                          # DSP REQ
    (6, 4), (6, 5), (6, 6), (6, 7),  # Sub-CPU CLK/MOSI/REQ, RTC SDA
    (7, 0),                          # RTC SCL
    (12, 5), (12, 6),                # Keypad shift-register CLK/DATA
    (16, 1), (16, 6),                # Sub-CPU ACK/MISO
    (18, 3),                         # Keypad shift-register LATCH
})


def _parse_int(text: str) -> int:
    return int(text, 0)


def parse_ram_specs(specs: list[str]) -> list[tuple[int, int]]:
    """Parse ['0x4BE1E:5', ...] into [(addr, length), ...]."""
    ranges: list[tuple[int, int]] = []
    for spec in specs:
        addr_s, _, len_s = spec.partition(":")
        addr = _parse_int(addr_s)
        size = _parse_int(len_s) if len_s else 16
        ranges.append((addr, size))
    return ranges


def parse_int_list(text: str) -> list[int]:
    """Parse comma-separated ints and inclusive 'a..b' ranges."""
    items: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if ".." in part:
            lo_s, _, hi_s = part.partition("..")
            items.extend(range(_parse_int(lo_s), _parse_int(hi_s) + 1))
        else:
            items.append(_parse_int(part))
    return items


def rom_path(fw: str) -> Path:
    return FIXTURES / fw / "component1.bin"


def create_session(
    fw: str, eeprom_path: str, boot_ticks: int, *, diagnostics: bool = False, sd_image: bytearray | None = None
) -> EmuSession:
    """Create and advance an EmuSession to the target boot tick."""
    base = FIXTURES / fw
    dsp = base / "component3.bin"
    session = EmuSession(
        (base / "component1.bin").read_bytes(),
        (base / "component4.bin").read_bytes(),
        dsp_rom=dsp.read_bytes() if dsp.exists() else b"",
        diagnostics=diagnostics,
        eeprom=load_eeprom_file(Path(eeprom_path)),
        sd_image=sd_image,
    )
    if boot_ticks > 0:
        session._advance_ticks(boot_ticks)
    return session


def create_runtime_session(root: Path, boot_ticks: int, *, diagnostics: bool = False) -> EmuSession:
    """Boot a runtime directory with all persistent storage kept in memory."""
    device = open_directory(root, read_only=True)
    model = getattr(device, "model", "ID-52")
    session = EmuSession(
        b"", b"", eeprom=device.eeprom, sd_image=device.sd_image,
        mounts=device.mounts, diagnostics=diagnostics, model=model,
    )
    if boot_ticks > 0:
        session._advance_ticks(boot_ticks)
    return session


def session_for_args(args: argparse.Namespace, *, diagnostics: bool = False) -> EmuSession:
    if getattr(args, "runtime_dir", None) is not None:
        return create_runtime_session(args.runtime_dir, args.boot_ticks, diagnostics=diagnostics)
    return create_session(args.fw, args.eeprom, args.boot_ticks, diagnostics=diagnostics)


def diff_ram(
    session: EmuSession,
    ranges: list[tuple[int, int]],
    before: list[bytes],
) -> list[tuple[int, int, int]]:
    """Return [(addr, old_byte, new_byte)] across watched RAM ranges."""
    diffs: list[tuple[int, int, int]] = []
    for (addr, size), prev in zip(ranges, before):
        now = session.mem.read_bytes(addr, size)
        for i in range(size):
            if prev[i] != now[i]:
                diffs.append((addr + i, prev[i], now[i]))
    return diffs


def run_probe_from_snapshot(
    session: EmuSession,
    state: bytes | bytearray | Path | str,
    label: str,
    action: Callable[[EmuSession], None],
    ranges: list[tuple[int, int]],
    hold_ticks: int,
    release_ticks: int = 0,
    release_action: Callable[[EmuSession], None] | None = None,
    save_dir: Path | None = None,
    save_all: bool = False,
) -> dict[str, Any]:
    """Restore snapshot, run action + ticks, and return structured diff result."""
    session.load_snapshot(state)
    fb0 = session.lcd.frame_bytes()
    ram0 = [session.mem.read_bytes(a, sz) for a, sz in ranges]
    action(session)
    if hold_ticks > 0:
        session._advance_ticks(hold_ticks)
    if release_action is not None:
        release_action(session)
    if release_ticks > 0:
        session._advance_ticks(release_ticks)
    fb_changed = session.lcd.frame_bytes() != fb0
    diffs = diff_ram(session, ranges, ram0)
    if save_dir is not None and (fb_changed or save_all):
        save_dir.mkdir(parents=True, exist_ok=True)
        safe = label.replace("/", "_").replace("=", "-").replace(" ", "_")
        (save_dir / f"{safe}.png").write_bytes(session.render_png())
    return {
        "label": label,
        "ticks": session.ticks,
        "fb_changed": fb_changed,
        "diffs": [
            {"addr": f"0x{a:05X}", "old": f"0x{b:02X}", "new": f"0x{c:02X}"}
            for a, b, c in diffs
        ],
    }


def _emit_results(results: list[dict[str, Any]], as_json: bool) -> None:
    if as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    for item in results:
        diffs = item.get("diffs", [])
        if item.get("fb_changed") or diffs:
            diff_str = ", ".join(f"{d['addr']}:{d['old']}->{d['new']}" for d in diffs)
            line = f"{item['label']}: fb_changed={item['fb_changed']}"
            if diffs:
                line += f" diffs=[{diff_str}]"
            print(line)


def probe_rom(args: argparse.Namespace, session: EmuSession | None = None) -> bytes:
    if getattr(args, "runtime_dir", None) is None:
        return rom_path(args.fw).read_bytes()
    part = PARTS["rx-code"]
    if session is not None:
        return bytes(session.chips["rx-code"].data[part.offset:])
    path = args.runtime_dir / IMAGES["rx-code"]
    require_size(path, part.size)
    return path.read_bytes()[part.offset:]


def cmd_find_ref(args: argparse.Namespace) -> None:
    rom = probe_rom(args)
    out: dict[str, Any] = {}
    for target_s in args.addrs:
        val = _parse_int(target_s)
        width = 4 if val > 0xFFFFFF else 3
        hits: dict[str, list[str]] = {}
        for endian in ("big", "little"):
            pat = val.to_bytes(width, endian)  # type: ignore[arg-type]
            idx = 0
            found: list[str] = []
            while len(found) < args.limit:
                idx = rom.find(pat, idx)
                if idx == -1:
                    break
                found.append(f"0x{ROM_BASE + idx:08X}")
                idx += 1
            if found:
                hits[endian] = found
        out[f"0x{val:X}"] = hits
    for s in args.strings:
        pat = s.encode("utf-8")
        idx = 0
        found = []
        while len(found) < args.limit:
            idx = rom.find(pat, idx)
            if idx == -1:
                break
            found.append(f"0x{ROM_BASE + idx:08X}")
            idx += 1
        out[f"str:{s}"] = found

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for k, v in out.items():
            print(f"{k}: {v}")


def cmd_trace_io(session: EmuSession, args: argparse.Namespace) -> None:
    ports_filter = set(parse_int_list(args.ports)) if args.ports else None
    gpio_pcs: dict[tuple[int, int], int] = {}
    orig_read_port = session.gpio.read_port

    def hook_read_port(port: int) -> int:
        val = orig_read_port(port)
        if (ports_filter is None or port in ports_filter) and hasattr(session, "cpu"):
            key = (port, session.cpu.pc & 0xFFFFFFFF)
            gpio_pcs[key] = gpio_pcs.get(key, 0) + 1
        return val

    adc_reads: dict[tuple[int, int], int] = {}
    orig_adc_read = session.adc._read_byte

    def hook_adc_read(unit: int, offset: int) -> int:
        if 0x20 <= offset < 0x4A:
            key = (unit, (offset - 0x20) >> 1)
            adc_reads[key] = adc_reads.get(key, 0) + 1
        return orig_adc_read(unit, offset)

    session.gpio.read_port = hook_read_port
    session.adc._read_byte = hook_adc_read
    try:
        session._advance_ticks(args.ticks)
    finally:
        session.gpio.read_port = orig_read_port
        session.adc._read_byte = orig_adc_read

    enabled_irqs = [
        vec - 64
        for vec in range(64, 80)
        if session.icu.ier[vec >> 3] & (1 << (vec & 7))
    ]
    if args.json:
        print(json.dumps({
            "gpio": [{"port": p, "pc": f"0x{pc:08X}", "count": c} for (p, pc), c in sorted(gpio_pcs.items())],
            "adc": [{"unit": u, "ch": ch, "count": c} for (u, ch), c in sorted(adc_reads.items())],
            "enabled_irq": enabled_irqs,
        }, indent=2))
        return
    print(f"=== IO trace ({args.ticks} ticks from tick {session.ticks - args.ticks}) ===")
    for (port, pc), count in sorted(gpio_pcs.items()):
        print(f"  GPIO PORT{port:2d} pc=0x{pc:08X} count={count}")
    for (unit, ch), count in sorted(adc_reads.items()):
        print(f"  S12AD{unit} ch{ch:2d} count={count}")
    print(f"  Enabled IRQ0..15: {enabled_irqs}")


def cmd_trace_pc(session: EmuSession, args: argparse.Namespace) -> None:
    target = _parse_int(args.pc)
    regs = parse_int_list(args.regs)
    for _ in range(args.max_wait):
        if (session.cpu.pc & 0xFFFFFFFF) == target:
            break
        session.cpu.step()
    else:
        raise RuntimeError(f"PC 0x{target:08X} not reached within {args.max_wait} steps")

    rows: list[dict[str, Any]] = []
    for i in range(args.steps):
        pc = session.cpu.pc & 0xFFFFFFFF
        reg_map = {f"R{r}": f"0x{session.cpu.r[r]:X}" for r in regs}
        rows.append({"step": i, "pc": f"0x{pc:08X}", **reg_map})
        if not args.json:
            reg_str = " ".join(f"{k}={v}" for k, v in reg_map.items())
            print(f"{i:3d}: PC=0x{pc:08X} {reg_str}")
        session.cpu.step()
    if args.json:
        print(json.dumps(rows, indent=2))


def cmd_scan_gpio(session: EmuSession, args: argparse.Namespace) -> None:
    ranges = parse_ram_specs(args.ram)
    save_dir = Path(args.save_dir) if args.save_dir else None
    state = session.save_snapshot()
    results: list[dict[str, Any]] = []

    ports: Iterable[int] = [args.port] if args.port is not None else range(20)
    bits = parse_int_list(args.bits)
    for port in ports:
        in_mask = 0xFF if (args.all or args.port is not None) else (~session.gpio.pdr[port]) & (~session.gpio.pmr[port]) & 0xFF
        for bit in bits:
            if not (in_mask & (1 << bit)):
                continue
            if not args.all and (port, bit) in _BUS_PINS:
                continue
            cur = session.gpio.read_pin(port, bit)
            target = (1 - cur) if args.level == "auto" else int(args.level)
            res = run_probe_from_snapshot(
                session, state, f"PORT{port}.bit{bit}={target}",
                lambda s, p=port, b=bit, t=target: s.gpio.set_external_input(p, b, t),
                ranges, args.hold_ticks, save_dir=save_dir, save_all=args.save_all,
            )
            results.append(res)
    _emit_results(results, args.json)


def cmd_scan_subcpu(session: EmuSession, args: argparse.Namespace) -> None:
    subcpu = session.subcpu
    if subcpu is None:
        raise RuntimeError("当前机型不含 Sub-CPU，无法执行 scan-subcpu")
    ranges = parse_ram_specs(args.ram)
    save_dir = Path(args.save_dir) if args.save_dir else None
    state = session.save_snapshot()
    results: list[dict[str, Any]] = []

    orig_build = subcpu.build_status_payload
    if args.offset is not None:
        base_val = orig_build()[args.offset]
        probes = [(f"payload[{args.offset}].bit{b}", {args.offset: base_val ^ (1 << b)}) for b in parse_int_list(args.bits)]
    else:
        base_payload = orig_build()
        probes = [(f"payload[{idx}]=0x{base_payload[idx] ^ 0xFF:02X}", {idx: base_payload[idx] ^ 0xFF}) for idx in parse_int_list(args.range)]

    for label, mod in probes:
        def set_mod(s: EmuSession, m: dict[int, int] = mod) -> None:
            def patched_build() -> bytes:
                buf = bytearray(orig_build())
                for k, v in m.items():
                    buf[k] = v & 0xFF
                return bytes(buf)
            assert s.subcpu is not None
            s.subcpu.build_status_payload = patched_build

        try:
            res = run_probe_from_snapshot(
                session, state, label, set_mod, ranges,
                args.hold_ticks, save_dir=save_dir, save_all=args.save_all,
            )
            results.append(res)
        finally:
            subcpu.build_status_payload = orig_build
    _emit_results(results, args.json)


def cmd_scan_adc(session: EmuSession, args: argparse.Namespace) -> None:
    ranges = parse_ram_specs(args.ram)
    save_dir = Path(args.save_dir) if args.save_dir else None
    state = session.save_snapshot()
    results: list[dict[str, Any]] = []

    for ch in parse_int_list(args.channels):
        for val in parse_int_list(args.values):
            res = run_probe_from_snapshot(
                session, state, f"ADC({args.unit},{ch})=0x{val:03X}",
                lambda s, u=args.unit, c=ch, v=val: s.adc.set_channel(u, c, v),
                ranges, args.hold_ticks, save_dir=save_dir, save_all=args.save_all,
            )
            results.append(res)
    _emit_results(results, args.json)


def cmd_press_key(session: EmuSession, args: argparse.Namespace) -> None:
    ranges = parse_ram_specs(args.ram)
    save_dir = Path(args.save_dir) if args.save_dir else None
    state = session.save_snapshot()
    keys = sorted(ALL_KEY_NAMES) if args.keys == "all" else [k.strip() for k in args.keys.split(",") if k.strip()]
    results: list[dict[str, Any]] = []
    for key in keys:
        res = run_probe_from_snapshot(
            session, state, f"KEY={key}",
            lambda s, k=key: s.begin_hold({"key": k}),
            ranges, args.hold_ticks,
            release_ticks=args.release_ticks,
            release_action=lambda s: s.end_hold(),
            save_dir=save_dir, save_all=args.save_all,
        )
        results.append(res)
    _emit_results(results, args.json)


def cmd_call_fn(session: EmuSession | None, args: argparse.Namespace) -> None:
    rom = probe_rom(args, session)
    mem = MemoryBus(rom)
    if session is not None:
        for addr, size in parse_ram_specs(args.copy):
            mem.write_bytes(addr, session.mem.read_bytes(addr, size))
    cpu = RxCpu(mem)
    cpu.pc = _parse_int(args.pc)
    cpu.r[0] = _parse_int(args.sp)
    for bp in parse_int_list(args.bp):
        cpu.breakpoints.add(bp)
    status = cpu.run(args.steps)
    out = {
        "status": status,
        "pc": f"0x{cpu.pc & 0xFFFFFFFF:08X}",
        "r1": f"0x{cpu.r[1]:X}",
        "r2": f"0x{cpu.r[2]:X}",
    }
    print(json.dumps(out, indent=2) if args.json else f"status={status} PC={out['pc']} R1={out['r1']} R2={out['r2']}")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--fw", default="127", help="Firmware build directory under build/tests/fixtures/ (default: 127)")
    common.add_argument("--runtime-dir", type=Path, default=argparse.SUPPRESS,
                        help="Probe a full runtime directory in memory instead of --fw and --eeprom")
    common.add_argument("--eeprom", default=str(DEFAULT_EEPROM), help="EEPROM or ICF path (default: build/tests/fixtures/eeprom.bin)")
    common.add_argument("--boot-ticks", type=int, default=6500, help="Ticks to advance before probing (default: 6500)")
    common.add_argument("--ram", action="append", default=["0x4BE1E:5", "0x4B24C:3", "0x47665:4"],
                        help="RAM range ADDR:LEN to diff (repeatable)")
    common.add_argument("--save-dir", default=None, help="Optional directory under build/ to save LCD PNGs")
    common.add_argument("--save-all", action="store_true", help="Save PNGs even when LCD is unchanged")
    common.add_argument("--json", action="store_true", help="Emit JSON output")

    parser = argparse.ArgumentParser(
        parents=[common],
        description="Reusable hardware probing CLI for ID-52 firmware.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ref = sub.add_parser("find-ref", parents=[common], help="Search ROM for BE/LE addresses or strings (no boot)")
    p_ref.add_argument("addrs", nargs="*", help="Addresses to search (e.g. 0x4BE1E 0x8C043)")
    p_ref.add_argument("--str", dest="strings", action="append", default=[], help="ASCII/UTF-8 string to search")
    p_ref.add_argument("--limit", type=int, default=20, help="Max hits per pattern (default: 20)")

    audit = sub.add_parser("peripheral-audit", parents=[common], help="Audit MMIO coverage and compare held keys to idle")
    audit.add_argument("--ticks", type=int, default=3000, help="Ticks per post-boot window")
    audit.add_argument("--include-boot", action="store_true", help="Report reset through boot separately")
    audit.add_argument("--key", action="append", choices=sorted(ALL_KEY_NAMES), default=[],
                       help="Hold one key per snapshot comparison (repeatable)")

    p_trace = sub.add_parser("trace-io", parents=[common], help="Log GPIO port reads, ADC channels, and enabled IRQs")
    p_trace.add_argument("--ticks", type=int, default=50, help="Ticks to trace (default: 50)")
    p_trace.add_argument("--ports", default=None, help="Comma/range list of ports to trace (default: all)")

    p_pc = sub.add_parser("trace-pc", parents=[common], help="Single-step from target PC and print registers")
    p_pc.add_argument("--pc", required=True, help="Target PC address (e.g. 0xFFEBB2D9)")
    p_pc.add_argument("--steps", type=int, default=40, help="Instructions to trace (default: 40)")
    p_pc.add_argument("--regs", default="1..6", help="Registers to print (default: 1..6)")
    p_pc.add_argument("--max-wait", type=int, default=200000, help="Max steps waiting for PC (default: 200000)")

    p_gpio = sub.add_parser("scan-gpio", parents=[common], help="Toggle GPIO pins from snapshot and report RAM/LCD changes")
    p_gpio.add_argument("--port", type=int, default=None, help="Specific port number (default: all 0..19)")
    p_gpio.add_argument("--bits", default="0..7", help="Bit indices to probe (default: 0..7)")
    p_gpio.add_argument("--level", choices=("auto", "0", "1"), default="auto", help="Drive level (default: auto)")
    p_gpio.add_argument("--all", action="store_true", help="Include bus/PMR pins normally skipped")
    p_gpio.add_argument("--hold-ticks", type=int, default=150, help="Ticks to hold pin (default: 150)")

    p_sub = sub.add_parser("scan-subcpu", parents=[common], help="Flip Sub-CPU status payload bits/bytes from snapshot")
    p_sub.add_argument("--offset", type=int, default=None, help="Single payload offset to flip bit-by-bit (e.g. 51)")
    p_sub.add_argument("--bits", default="0..7", help="Bit indices when --offset is set (default: 0..7)")
    p_sub.add_argument("--range", default="12..52", help="Byte offsets when --offset is unset (default: 12..52)")
    p_sub.add_argument("--hold-ticks", type=int, default=150, help="Ticks to hold payload (default: 150)")

    p_adc = sub.add_parser("scan-adc", parents=[common], help="Sweep S12AD channel levels from snapshot")
    p_adc.add_argument("--unit", type=int, default=0, choices=(0, 1), help="ADC unit 0 or 1 (default: 0)")
    p_adc.add_argument("--channels", default="6,7", help="Channel list (default: 6,7)")
    p_adc.add_argument("--values", default="0x000,0x600,0x800,0xA00,0xFFF", help="12-bit values to sweep")
    p_adc.add_argument("--hold-ticks", type=int, default=100, help="Ticks to hold value (default: 100)")

    p_key = sub.add_parser("press-key", parents=[common], help="Press/hold physical keys from snapshot")
    p_key.add_argument("--keys", default="PTT,PWR,SQL,MENU", help="Comma-separated key names or 'all'")
    p_key.add_argument("--hold-ticks", type=int, default=300, help="Ticks to hold key (default: 300)")
    p_key.add_argument("--release-ticks", type=int, default=300, help="Ticks after release (default: 300)")

    p_call = sub.add_parser("call-fn", parents=[common], help="Run a ROM function on a private RxCpu + MemoryBus")
    p_call.add_argument("--pc", required=True, help="Entry PC address")
    p_call.add_argument("--bp", required=True, help="Comma-separated stop breakpoint PCs")
    p_call.add_argument("--copy", action="append", default=[], help="ADDR:LEN to copy from booted session")
    p_call.add_argument("--sp", default="0x1000", help="Initial stack pointer R0 (default: 0x1000)")
    p_call.add_argument("--steps", type=int, default=200, help="Max CPU steps (default: 200)")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "runtime_dir"):
        args.runtime_dir = None
    if args.cmd == "peripheral-audit":
        from tools.analysis.peripheral_audit import run_audit

        if args.boot_ticks < 0 or args.ticks < 1:
            parser.error("--boot-ticks must be nonnegative and --ticks must be positive")
        session = session_for_args(args, diagnostics=args.include_boot)
        run_audit(session, args)
        return 0
    if args.cmd == "find-ref":
        cmd_find_ref(args)
        return 0
    if args.cmd == "call-fn" and not args.copy:
        cmd_call_fn(None, args)
        return 0

    session = session_for_args(args)
    if args.cmd == "trace-io":
        cmd_trace_io(session, args)
    elif args.cmd == "trace-pc":
        cmd_trace_pc(session, args)
    elif args.cmd == "scan-gpio":
        cmd_scan_gpio(session, args)
    elif args.cmd == "scan-subcpu":
        cmd_scan_subcpu(session, args)
    elif args.cmd == "scan-adc":
        cmd_scan_adc(session, args)
    elif args.cmd == "press-key":
        cmd_press_key(session, args)
    elif args.cmd == "call-fn":
        cmd_call_fn(session, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
