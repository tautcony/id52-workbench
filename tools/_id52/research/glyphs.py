"""Run the firmware pixel writer on the RX emulator."""

from pathlib import Path

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus

SENTINEL = 0x0000B000
STACK_TOP = 0x00038000
FB_BASE = 0x0000B8DC
FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280


def render_glyphs(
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


def render_frame(rom: Path, flash: bytes, spec: Path, out: Path, reference: Path | None) -> int:
    fb, steps = render_glyphs(rom.read_bytes(), flash, spec.read_text())
    if reference is not None and out.resolve() == reference.resolve():
        raise SystemExit("Output and reference must be different files")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(fb)
    print(f"render-glyphs: {steps} steps, fb_non_zero={len(fb) - fb.count(0)} bytes -> {out}")

    if reference is not None:
        # RX writes big-endian RGB565. Ghidra's reference stores little-endian words.
        fb_le16 = bytearray(len(fb))
        fb_le16[0::2] = fb[1::2]
        fb_le16[1::2] = fb[0::2]
        if fb_le16 != reference.read_bytes():
            raise SystemExit(f"Pixel mismatch against {reference}")
        print(f"render-glyphs: exact 16-bit pixel match with {reference}")
    return 0
