"""Sample the main emulator thread during boot and idle on Unix."""
import argparse
import signal
import time
from collections import Counter, defaultdict
from datetime import datetime
from functools import partial
from hashlib import sha256
from html import escape
from pathlib import Path

from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.analysis.probe_hw import create_session


def sample(session, phase, ticks, *, output, fw):
    stacks = Counter()
    lines = Counter()
    start_tick = session.ticks

    def capture(signum, frame):
        lines[frame.f_code.co_filename, frame.f_lineno] += 1
        stack = []
        while frame and frame.f_code is not sample.__code__:
            code = frame.f_code
            stack.append(f"{Path(code.co_filename).stem}.{code.co_qualname}:{code.co_firstlineno}")
            frame = frame.f_back
        stacks[";".join(reversed(stack))] += 1

    previous = signal.signal(signal.SIGPROF, capture)
    start = time.process_time()
    signal.setitimer(signal.ITIMER_PROF, 0.002, 0.002)
    try:
        session._advance_ticks(ticks)
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
        signal.signal(signal.SIGPROF, previous)
    if session.ticks != start_tick + ticks or session.status.startswith("trap"):
        raise RuntimeError((session.ticks, session.status))
    print(phase, session.ticks, session.status, time.process_time() - start, stacks.total(), flush=True)
    output.mkdir(parents=True, exist_ok=True)
    with (output / f"{phase}.folded").open("w") as file:
        for stack, count in stacks.most_common():
            print(stack, count, file=file)

    with (output / f"{phase}.lines").open("w") as file:
        for (name, line), count in lines.most_common():
            print(f"{count / stacks.total():.2%} {Path(name).name}:{line}", file=file)
    if stacks:
        render(output / f"{phase}.folded", fw=fw)


def render(path, *, fw):
    counts = Counter()
    leaf = Counter()
    inclusive = Counter()
    for line in path.read_text().splitlines():
        stack, value = line.rsplit(" ", 1)
        frames = tuple(stack.split(";"))
        n = int(value)
        leaf[frames[-1]] += n
        for name in set(frames):
            inclusive[name] += n
        for depth in range(1, len(frames) + 1):
            counts[frames[:depth]] += n

    total = leaf.total()
    for metric, data in (("self", leaf), ("inclusive", inclusive)):
        print(path.stem, metric)
        for name, count in data.most_common(12):
            print(f"{count / total:6.2%} {name}")

    height = 88 + 25 * max(map(len, counts))
    offsets = defaultdict(float)
    with path.with_suffix(".svg").open("w") as out:
        print(f'<svg xmlns="http://www.w3.org/2000/svg" width="1500" height="{height}" '
              f'viewBox="0 0 1500 {height}" font-family="monospace" font-size="12">', file=out)
        print('<style>g:hover rect{fill:#ffed85}text{pointer-events:none}</style>'
              '<rect width="100%" height="100%" fill="#faf8f4"/>'
              f'<text x="20" y="30" font-size="20">ID-52  /  {escape(fw)}  /  {escape(path.stem.upper())}</text>'
              f'<text x="20" y="54">CPU samples  {total:,}    |    Width = inclusive share    |    Hover for details</text>', file=out)
        for stack, count in sorted(counts.items()):
            x = offsets[stack[:-1]]
            offsets[stack] = x
            width = 1460 * count / total
            offsets[stack[:-1]] += width
            y = height - 18 - 25 * len(stack)
            name = stack[-1]
            color = 105 + sum(map(ord, name)) % 100
            print(f'<g><title>{escape(name)}  {count} ({count / total:.2%})</title>'
                  f'<rect x="{20+x:.3f}" y="{y}" width="{width:.3f}" height="24" '
                  f'fill="rgb(250,{color},92)" stroke="#fff" stroke-width=".35"/>', file=out)
            if width > 36:
                label = name.split(":")[0].split(".")[-1]
                if width > 8 * (len(label) + 10):
                    label += f" {count / total:.1%}"
                print(f'<text x="{24+x:.2f}" y="{y+16}">{escape(label[:int((width-8)/8)])}</text>', file=out)
            print("</g>", file=out)
        print("</svg>", file=out)


def guest(session, phase, ticks, watches, *, output):
    """Count actual step dispatches and their immediate successors."""
    import csv
    from contextlib import ExitStack
    from unittest.mock import patch

    cpu = session.cpu
    step = cpu.step
    pcs = Counter()
    edges = Counter()
    batches = Counter()
    observed = Counter()

    def counted_step():
        pc = cpu.pc
        if pc in watches:
            reg = watches[pc]
            observed[pc, reg, cpu.r[reg]] += 1
        step()
        pcs[pc] += 1
        edges[pc, cpu.pc] += 1

    def counted_batch(method):
        def count(pc, remaining):
            skipped = method(pc, remaining)
            if skipped:
                batches[method.__name__, pc] += skipped
            return skipped
        return count

    start = cpu.steps
    start_tick = session.ticks
    with ExitStack() as stack:
        stack.enter_context(patch.object(cpu, "step", counted_step))
        for method in (cpu._batch_startup_wait, cpu._batch_byte_compare, cpu._batch_display_blit, cpu._batch_poll):
            stack.enter_context(patch.object(cpu, method.__name__, counted_batch(method)))
        session._advance_ticks(ticks)
    if session.ticks != start_tick + ticks or session.status.startswith("trap"):
        raise RuntimeError((session.ticks, session.status))
    output.mkdir(parents=True, exist_ok=True)
    with (output / f"{phase}-pc.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["pc", "dispatches"])
        for pc, n in pcs.most_common():
            writer.writerow([hex(pc), n])
    with (output / f"{phase}-edges.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["source", "target", "count"])
        for (src, dst), n in edges.most_common():
            writer.writerow([hex(src), hex(dst), n])
    print(phase, session.ticks, cpu.steps, hex(cpu.pc), sha256(session.mem.ram_low + session.mem.ram_high).hexdigest())
    print("dispatches", pcs.total(), "unique", len(pcs), "batch steps", batches.total(),
          "other steps", cpu.steps - start - pcs.total() - batches.total())
    for (name, pc), n in batches.most_common():
        print(name, hex(pc), n)
    for (pc, reg, value), n in observed.most_common(20):
        print(hex(pc), f"R{reg}", hex(value), n)
    for pc, n in pcs.most_common(12):
        print(hex(pc), n, f"{n / pcs.total():.2%}")
    print("Backward or self transfers within 256 bytes (includes calls and returns)")
    for (src, dst), n in Counter({k: v for k, v in edges.items() if 0 <= k[0] - k[1] <= 256}).most_common(20):
        print(hex(src), hex(dst), n)


def benchmark_batches():
    """Compare equal step budgets in a synthetic LCD row and two polling loops."""
    from statistics import median

    from emu.core.cpu import RxCpu
    from emu.core.memory import MemoryBus
    from emu.hardware.board.lcd import LcdController
    from tools.analysis.profile_cpu_insns import word_swap

    cases = (
        ("display_blit", "5f435f7247232414ef526c137612800262144be24b32d02f2ee8", 3840),
        ("poll", "58de610e21fc", 3000),
        ("poll", "f48020fe", 14),
    )
    for name, code, budget in cases:
        mem = MemoryBus(word_swap(bytes.fromhex(code)))
        cpu = RxCpu(mem, disabled_fast_paths=set())
        lcd = LcdController()
        lcd.install(mem)
        mem.write_u16(0x06000000, 0x2C)
        cpu.r[7], cpu.r[14], cpu.r[15] = 319, 0x2000, 0x0601FFFE
        cpu.r[13] = 0x100
        mem.write_u8(0x100, 1)
        cpu.r[8] = 0x8708A
        mem.bind_register(0x8708A, 1, lambda: 0)
        runs = 120000 // budget
        times = {False: [], True: []}
        for pair in range(6):
            for enabled in (bool(pair % 2), not pair % 2):
                cpu.disabled_fast_paths = set() if enabled else {name}
                start = time.process_time()
                for _ in range(runs):
                    cpu.pc = mem.ROM_BASE
                    cpu.r[4] = 0
                    cpu.run(budget)
                elapsed = time.process_time() - start
                if pair:
                    times[enabled].append(elapsed)
        print(name, code[:4], runs * budget, "off/on (ms)",
              *(round(median(t) * 1000, 3) for t in times.values()))


def benchmark(session, phase, ticks):
    start = time.perf_counter()
    session._advance_ticks(ticks)
    elapsed = time.perf_counter() - start
    digest = sha256(session.mem.ram_low + session.mem.ram_high).hexdigest()
    print(phase, session.ticks, session.status, elapsed, session.cpu.steps, hex(session.cpu.pc), digest,
          sha256(session.lcd.frame_bytes()).hexdigest(), session.lcd.generation)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--batches", action="store_true", help="Time LCD and polling kernels without firmware")
    modes.add_argument("--guest", action="store_true", help="Count firmware PCs and control flow edges")
    modes.add_argument("--benchmark", action="store_true", help="Time fixed-RTC runs without sampling")
    parser.add_argument("--fw", default="127", help="Firmware directory name under build/tests/fixtures/ (default: 127)")
    parser.add_argument("--eeprom", default=str(DEFAULT_EEPROM), help="EEPROM image path")
    parser.add_argument("--output", type=Path, help="Output directory (default: build/probes/<fw>/profile)")
    parser.add_argument("--watch-reg", action="append", default=[], metavar="PC:REG",
                        help="Count pre-step register values with --guest (firmware-specific PC, one register per PC)")
    args = parser.parse_args()
    if args.watch_reg and not args.guest:
        parser.error("--watch-reg requires --guest")
    if args.batches:
        benchmark_batches()
        raise SystemExit
    watches = {}
    for spec in args.watch_reg:
        try:
            address, register = spec.split(":")
            pc, reg = int(address, 0), int(register)
        except ValueError:
            parser.error("expected PC:REG")
        if not 0 <= reg < 16 or pc in watches:
            parser.error("expected one register 0..15 per PC")
        watches[pc] = reg
    output = args.output or PROBES / Path(args.fw).resolve().name / "profile"
    session = create_session(args.fw, args.eeprom, 0)
    if args.benchmark or args.guest:
        session.rtc.start = datetime(2026, 12, 17, 12)
    measure = (partial(guest, watches=watches, output=output) if args.guest
               else benchmark if args.benchmark else partial(sample, output=output, fw=args.fw))
    measure(session, "boot", 6500)
    measure(session, "idle", 5000)
