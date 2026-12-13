"""CLI helpers for the Python ID-52 UI Emulator."""

from __future__ import annotations

import argparse
from pathlib import Path

from .cpu import RxCpu
from .memory import MemoryBus

ROOT = Path(__file__).resolve().parents[3]
SENTINEL = 0x0000B000
STACK_TOP = 0x00038000
FB_BASE = 0x0000B8DC
FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280


def run_p1_spec(
    rom: bytes,
    ext_flash: bytes,
    spec_text: str,
) -> tuple[bytes, int]:
    """Execute firmware pixel_writer (0xFFF11063) for every glyph in ``spec_text``."""
    mem = MemoryBus(rom, ext_flash)
    cpu = RxCpu(mem)
    mem.write_u8(0x00FFA7C3, 0)
    cpu.breakpoints.add(SENTINEL)

    for item in spec_text.strip().split(";"):
        if not item:
            continue
        off, w, h, stride, top, x, ramp = (int(v, 0) for v in item.split(","))
        cpu.r[1] = 0x05000000 + off
        cpu.r[2] = ramp
        cpu.r[3] = 1
        cpu.r[4] = STACK_TOP + 0x40
        mem.write_u16(STACK_TOP + 0x40, x)
        mem.write_u16(STACK_TOP + 0x42, top)
        mem.write_u16(STACK_TOP + 0x00, w)
        mem.write_u16(STACK_TOP + 0x02, h)
        mem.write_u16(STACK_TOP + 0x04, stride)
        mem.write_u32(STACK_TOP - 4, SENTINEL)
        cpu.r[0] = STACK_TOP - 4
        cpu.pc = 0xFFF11063
        reason = cpu.run(max_steps=500_000)
        if reason != "breakpoint":
            raise RuntimeError(f"pixel_writer stopped with {reason} at 0x{cpu.pc:08X}")

    return mem.read_bytes(FB_BASE, FB_STRIDE * FB_HEIGHT), cpu.steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用纯 Python RX 模拟器执行 P1 字形绘制")
    parser.add_argument("--rom", type=Path, default=ROOT / "build/127/component1.bin")
    parser.add_argument("--ext", type=Path, default=ROOT / "build/zh/component4.patched.bin")
    parser.add_argument("--spec", type=Path, default=ROOT / "build/p1_render/spec.txt")
    parser.add_argument("--out", type=Path, default=ROOT / "build/p1_render/emu_text.bin")
    parser.add_argument("--compare", type=Path, default=ROOT / "build/p1_render/text.bin")
    args = parser.parse_args(argv)

    fb, steps = run_p1_spec(args.rom.read_bytes(), args.ext.read_bytes(), args.spec.read_text())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(fb)
    nz = sum(1 for b in fb if b != 0)
    print(f"emu-p1: {steps} steps, fb_non_zero={nz} bytes -> {args.out}")

    if args.compare.exists():
        ref = args.compare.read_bytes()
        fb_le16 = bytearray(len(fb))
        fb_le16[0::2] = fb[1::2]
        fb_le16[1::2] = fb[0::2]
        if bytes(fb_le16) != ref:
            raise SystemExit(f"Pixel mismatch against {args.compare}")
        print(f"emu-p1: exact 16-bit pixel match with {args.compare}")
    return 0
