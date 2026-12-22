#!/usr/bin/env python3
"""Microbenchmark & profiler for every hardware abstraction in ``emu/``.

Evaluates MemoryBus (RAM, ROM, MMIO dispatch, diagnostics), ICU, TimerUnit,
GpioController, LcdController, KeypadMatrix, SubCpuDevice, Eeprom24xxDevice,
ScifaSpiFlash, DspSerial, S12AdController, SystemController, CalendarClock,
AudioSink, and full EmuSession tick breakdown (diagnostics on vs off).

Examples:
    .venv/bin/python tools/analysis/profile_hw_peripherals.py --iterations 20000 --sort ns
    uv run --locked --isolated --python pypy3.11 python tools/analysis/profile_hw_peripherals.py --warmup 10000 --iterations 100000 --sort ns
    .venv/bin/python tools/analysis/profile_hw_peripherals.py --filter "MemoryBus|Gpio|Timer" --cprofile
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emu.core.cpu import RxCpu
from emu.core.hooks import HookManager
from emu.core.memory import MemoryBus
from emu.hardware.board.audio import AudioSink
from emu.hardware.board.dsp_id52 import DspSerial
from emu.hardware.board.eeprom import Eeprom24xxDevice
from emu.hardware.board.keypad_id52 import KeypadMatrix
from emu.hardware.board.lcd import LcdController
from emu.hardware.board.rtc import CalendarClock
from emu.hardware.board.spiflash import ScifaSpiFlash
from emu.hardware.onchip.adc import S12AdController
from emu.hardware.onchip.gpio import GPIO_BASE, PORT3, GpioController
from emu.hardware.onchip.icu import Icu
from emu.hardware.onchip.sdhi import SdCard
from emu.hardware.onchip.system import SystemController
from emu.hardware.onchip.timers import TimerUnit
from emu.runtime.session import EmuSession
from tools.analysis.paths import DEFAULT_EEPROM, FIXTURES


@dataclass
class HwCase:
    name: str
    category: str
    fn: Callable[[int], None]
    unit: str = "op"


def _make_full_bus(*, diagnostics: bool = True) -> dict:
    mem = MemoryBus(b"\x00" * 0x10000, b"\xff" * 0x10000, diagnostics=diagnostics)
    system = SystemController(install_spi_status=False)
    system.install(mem)
    icu = Icu()
    icu.install(mem)
    steps = 0
    timers = TimerUnit(icu, lambda: steps)
    timers.install(mem)
    icu.before_ir_read = timers.sync
    gpio = GpioController()
    gpio.install(mem)
    spiflash = ScifaSpiFlash(b"\x00" * 0x1000)
    spiflash.install(mem, gpio)
    dsp = DspSerial(b"\x00" * 0x1000)
    dsp.install(mem, gpio, icu)
    adc = S12AdController()
    adc.install(mem)
    from emu.hardware.board.subcpu import SubCpuDevice
    sub = SubCpuDevice()
    sub.install(gpio)
    keypad = KeypadMatrix()
    keypad.install(gpio, sub)
    eeprom = Eeprom24xxDevice(bytearray(256 * 1024))
    eeprom.install(gpio)
    lcd = LcdController()
    lcd.install(mem)
    rtc = CalendarClock(datetime(2025, 1, 1))
    rtc.install(ticks=lambda: 0, icu=icu, gpio=gpio)
    audio = AudioSink(mem, timers=timers, icu=icu)
    cpu = RxCpu(mem, HookManager())
    return {
        "mem": mem,
        "system": system,
        "icu": icu,
        "timers": timers,
        "gpio": gpio,
        "spiflash": spiflash,
        "dsp": dsp,
        "adc": adc,
        "subcpu": sub,
        "keypad": keypad,
        "eeprom": eeprom,
        "lcd": lcd,
        "rtc": rtc,
        "audio": audio,
        "cpu": cpu,
    }


def build_cases() -> list[HwCase]:
    cases: list[HwCase] = []
    add = cases.append

    # 1. MemoryBus RAM / ROM / ExtRAM
    env_diag = _make_full_bus(diagnostics=True)
    env_nodiag = _make_full_bus(diagnostics=False)
    mem_d: MemoryBus = env_diag["mem"]
    mem_n: MemoryBus = env_nodiag["mem"]
    mem_d.current_pc = 0xFFE00000

    def ram_r32(n: int) -> None:
        r = mem_d.read_u32
        for _ in range(n):
            r(0x00010000)

    def ram_w32(n: int) -> None:
        w = mem_d.write_u32
        for _ in range(n):
            w(0x00010000, 0x12345678)

    def rom_r32(n: int) -> None:
        r = mem_d.read_u32
        for _ in range(n):
            r(0xFFE00100)

    def extram_r32(n: int) -> None:
        r = mem_d.read_u32
        for _ in range(n):
            r(0x07000100)

    add(HwCase("MemoryBus_ram_low_read_u32", "memory", ram_r32))
    add(HwCase("MemoryBus_ram_low_write_u32", "memory", ram_w32))
    add(HwCase("MemoryBus_rom_read_u32", "memory", rom_r32))
    add(HwCase("MemoryBus_ext_ram_read_u32", "memory", extram_r32))

    # 2. MemoryBus MMIO dispatch paths (with diagnostics=True vs False)
    # SystemController register binding: 0x00080010 (MSTPCRA)
    # Region (GPIO): 0x0008C040 (PORT0 PIDR)
    # Legacy callback (ICU IR): 0x0008701B (IR27)
    def mmio_reg_read_diag(n: int) -> None:
        r = mem_d.read_u32
        for _ in range(n):
            r(0x00080010)

    def mmio_reg_read_nodiag(n: int) -> None:
        r = mem_n.read_u32
        for _ in range(n):
            r(0x00080010)

    def mmio_region_read_diag(n: int) -> None:
        r = mem_d.read_u8
        for _ in range(n):
            r(GPIO_BASE + 0x40)

    def mmio_region_read_nodiag(n: int) -> None:
        r = mem_n.read_u8
        for _ in range(n):
            r(GPIO_BASE + 0x40)

    def mmio_cb_read_diag(n: int) -> None:
        r = mem_d.read_u8
        for _ in range(n):
            r(0x0008701B)

    def mmio_cb_read_nodiag(n: int) -> None:
        r = mem_n.read_u8
        for _ in range(n):
            r(0x0008701B)

    def mmio_unimpl_read_diag(n: int) -> None:
        r = mem_d.read_u8
        for _ in range(n):
            r(0x0008FFF0)

    add(HwCase("MMIO_reg_binding_read32_diag=True", "mmio", mmio_reg_read_diag))
    add(HwCase("MMIO_reg_binding_read32_diag=False", "mmio", mmio_reg_read_nodiag))
    add(HwCase("MMIO_region_gpio_read8_diag=True", "mmio", mmio_region_read_diag))
    add(HwCase("MMIO_region_gpio_read8_diag=False", "mmio", mmio_region_read_nodiag))
    add(HwCase("MMIO_callback_icu_read8_diag=True", "mmio", mmio_cb_read_diag))
    add(HwCase("MMIO_callback_icu_read8_diag=False", "mmio", mmio_cb_read_nodiag))
    add(HwCase("MMIO_unimpl_read8_diag=True", "mmio", mmio_unimpl_read_diag))

    # 3. GpioController
    gpio: GpioController = env_nodiag["gpio"]

    def gpio_read_port(n: int) -> None:
        rp = gpio.read_port
        for _ in range(n):
            rp(PORT3)

    def gpio_write_unwatched_same(n: int) -> None:
        w = mem_n.write_u8
        for _ in range(n):
            w(GPIO_BASE + 0x20, 0x00)

    def gpio_write_unwatched_toggle(n: int) -> None:
        w = mem_n.write_u8
        for i in range(n):
            w(GPIO_BASE + 0x20, i & 1)

    def gpio_write_watched_toggle(n: int) -> None:
        # PORT1/PORT2/PORT4 etc. have keypad/subcpu/eeprom watchers
        w = mem_n.write_u8
        for i in range(n):
            w(GPIO_BASE + 0x24, i & 0xFF)

    add(HwCase("Gpio_read_port", "gpio", gpio_read_port))
    add(HwCase("Gpio_write_unwatched_same", "gpio", gpio_write_unwatched_same))
    add(HwCase("Gpio_write_unwatched_toggle", "gpio", gpio_write_unwatched_toggle))
    add(HwCase("Gpio_write_watched_toggle", "gpio", gpio_write_watched_toggle))

    # 4. TimerUnit & ICU
    timers: TimerUnit = env_nodiag["timers"]
    icu: Icu = env_nodiag["icu"]
    cpu: RxCpu = env_nodiag["cpu"]
    # Start CMT0 & TPU1
    timers.cmt_channel(0).cmcr = 0x0040
    timers.cmt_channel(0).cmcor = 2500
    timers.cmt_channel(0).running = True
    timers._tpu[1].tcr = 0x20
    timers._tpu[1].tier = 0x01
    timers._tpu[1].tgra = 1000
    timers._tpu[1].running = True

    def timer_sync_step140(n: int) -> None:
        s = timers.sync
        for i in range(1, n + 1):
            s(i * 140)

    def timer_next_event(n: int) -> None:
        ne = timers.next_event_steps
        for i in range(n):
            ne(i * 140, sync_first=False)

    def icu_raise_and_deliver(n: int) -> None:
        ri = icu.raise_irq
        dl = icu.deliver_to
        cpu.psw = 0  # I=0 so deliver_to checks pending without taking trap
        for _ in range(n):
            ri(28)
            dl(cpu)

    def icu_deliver_idle(n: int) -> None:
        dl = icu.deliver_to
        for _ in range(n):
            dl(cpu)

    add(HwCase("Timer_sync_2ch_active", "timer", timer_sync_step140))
    add(HwCase("Timer_next_event_steps", "timer", timer_next_event))
    add(HwCase("Icu_raise_and_deliver_idle", "icu", icu_raise_and_deliver))
    add(HwCase("Icu_deliver_to_empty", "icu", icu_deliver_idle))

    # 5. LCD Display I/O
    lcd: LcdController = env_nodiag["lcd"]
    disp_data = MemoryBus.DISPLAY_IO_BASE + 2

    def lcd_pixel_write_u16(n: int) -> None:
        w = mem_n.write_u16
        for i in range(n):
            w(disp_data, i & 0xFFFF)

    def lcd_frame_bytes(n: int) -> None:
        fr = lcd.frame_bytes
        for _ in range(n):
            fr()

    add(HwCase("Lcd_pixel_write_u16", "lcd", lcd_pixel_write_u16))
    add(HwCase("Lcd_frame_bytes", "lcd", lcd_frame_bytes))

    # 6. SPI Flash / DSP / ADC / RTC / Audio
    def spiflash_status_poll(n: int) -> None:
        r = mem_n.read_u16
        for _ in range(n):
            r(0x000D0044)  # SCIFA FSR

    def dsp_status_poll(n: int) -> None:
        r = mem_n.read_u8
        for _ in range(n):
            r(0x0008A004)  # SCI SSR

    def adc_read_ch(n: int) -> None:
        r = mem_n.read_u16
        for _ in range(n):
            r(0x00089020)  # S12AD ADDR0

    rtc: CalendarClock = env_nodiag["rtc"]
    audio: AudioSink = env_nodiag["audio"]

    def rtc_advance(n: int) -> None:
        adv = rtc.advance
        for i in range(n):
            adv(i)

    def audio_tick_silent(n: int) -> None:
        tk = audio.tick
        for _ in range(n):
            tk()

    add(HwCase("SpiFlash_scifa_status_r16", "spiflash", spiflash_status_poll))
    add(HwCase("Dsp_sci_status_r8", "dsp", dsp_status_poll))
    add(HwCase("Adc_s12ad_read_u16", "adc", adc_read_ch))
    add(HwCase("Rtc_advance_tick", "rtc", rtc_advance))
    add(HwCase("Audio_tick_silent", "audio", audio_tick_silent))

    # 7. In-memory storage protocol operations (no host-file I/O).
    flash: ScifaSpiFlash = env_nodiag["spiflash"]
    flash._start_command()
    for byte in (0x03, 0, 0, 0):
        flash._spi_tx_byte(byte)

    def spi_read_bytes(n: int) -> None:
        tx = flash._spi_tx_byte
        for _ in range(n):
            tx(0)

    eeprom: Eeprom24xxDevice = env_nodiag["eeprom"]

    def eeprom_read_bytes(n: int) -> None:
        read = eeprom._read_current_byte
        for i in range(n):
            eeprom._phys_addr = i & 0x3FFFF
            read()

    card = SdCard(bytearray(1024 * 512))
    sector = bytes(512)

    def sd_write_sector(n: int) -> None:
        write = card.write_sector
        for i in range(n):
            write(i % card.blocks, sector)

    add(HwCase("SpiFlash_read_byte", "storage", spi_read_bytes, unit="byte"))
    add(HwCase("Eeprom_read_byte", "storage", eeprom_read_bytes, unit="byte"))
    add(HwCase("SdCard_write_sector", "storage", sd_write_sector, unit="sector"))

    # 8. Real firmware EmuSession comparison: diagnostics=True vs diagnostics=False
    rom_p = FIXTURES / "127/component1.bin"
    dsp_p = FIXTURES / "127/component3.bin"
    ext_p = FIXTURES / "127/component4.bin"
    eep_p = DEFAULT_EEPROM
    if rom_p.exists() and ext_p.exists():
        rom = rom_p.read_bytes()
        dsp_b = dsp_p.read_bytes() if dsp_p.exists() else b""
        ext = ext_p.read_bytes()
        eep = eep_p.read_bytes() if eep_p.exists() else b""

        def make_session_bench(diag: bool) -> Callable[[int], None]:
            s = EmuSession(rom, ext, dsp_rom=dsp_b, eeprom=eep)
            s.mem.diagnostics_enabled = diag
            s.handle_action({"type": "tick", "count": 1550})

            def run_ticks(n_ticks: int) -> None:
                # n_ticks is passed via iterations; cap to 250 ticks for wall-clock sanity
                ticks = min(n_ticks, 250)
                s.handle_action({"type": "tick", "count": ticks})

            return run_ticks

        add(HwCase("EmuSession_250ticks_diag=True", "session", make_session_bench(True), unit="tick"))
        add(HwCase("EmuSession_250ticks_diag=False", "session", make_session_bench(False), unit="tick"))

    return cases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Profile all hardware abstractions in emu/.")
    parser.add_argument("--filter", default="", help="Regex filter on case name or category")
    parser.add_argument("--iterations", type=int, default=50_000, help="Operations per case")
    parser.add_argument("--warmup", type=int, default=5_000, help="Warmup operations")
    parser.add_argument("--cprofile", action="store_true", help="Run cProfile on matched cases (CPython)")
    parser.add_argument("--sort", choices=("none", "ns", "name"), default="ns")
    args = parser.parse_args(argv)

    all_cases = build_cases()
    if args.filter:
        pat = re.compile(args.filter, re.IGNORECASE)
        cases = [c for c in all_cases if pat.search(c.name) or pat.search(c.category)]
    else:
        cases = all_cases

    if not cases:
        print("No matching cases.", file=sys.stderr)
        return 1

    if sys.implementation.name == "pypy":
        try:
            import pypyjit  # pyright: ignore[reportMissingImports]
            pypyjit.set_param(trace_eagerness=10, trace_limit=3200)
        except ImportError:
            pass

    results: list[tuple[str, str, float, float, int, str]] = []
    for c in cases:
        n_ops = min(args.iterations, 250) if c.unit == "tick" else args.iterations
        n_warm = 0 if c.unit == "tick" else args.warmup
        if n_warm > 0:
            c.fn(n_warm)
        pr = cProfile.Profile() if args.cprofile else None
        t0 = time.perf_counter()
        if pr is not None:
            pr.enable()
        c.fn(n_ops)
        if pr is not None:
            pr.disable()
        dt = time.perf_counter() - t0
        ns_per_op = dt * 1e9 / n_ops
        mops = n_ops / dt / 1e6 if dt > 0 else 0.0
        results.append((c.category, c.name, ns_per_op, mops, n_ops, c.unit))
        if pr is not None:
            print(f"\n=== cProfile: {c.name} ({n_ops} {c.unit}s, {dt:.4f}s) ===")
            pstats.Stats(pr).sort_stats("tottime").print_stats(12)

    if args.sort == "ns":
        results.sort(key=lambda r: r[2], reverse=True)
    elif args.sort == "name":
        results.sort(key=lambda r: r[1])

    print(f"{'Category':10s} {'Peripheral / Operation':36s} {'ns/op':>12s} {'Mops/s':>9s} {'Unit':>6s}")
    print("-" * 78)
    for cat, name, ns, mops, _, unit in results:
        print(f"{cat:10s} {name:36s} {ns:12.1f} {mops:9.2f} {unit:>6s}")
    print("-" * 78)
    print(f"Profiled {len(results)} hardware abstraction cases on {sys.implementation.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
