"""Behavioral differential tests: docs/evidence/bootloader-decompiled.c vs original RX71M ROM."""

from __future__ import annotations

import ctypes
import hashlib
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from emu import MemoryBus, RxCpu
from emu.core import faci
from emu.core.storage import Chip
from tests.support.firmware_cache import load_rom_only

REPO_ROOT = Path(__file__).resolve().parents[2]
DECOMP_C = REPO_ROOT / "docs" / "evidence" / "bootloader-decompiled.c"

_HARNESS_CPP = r"""
#include <csetjmp>
#include <cstdint>
#include <cstring>

typedef uint32_t (*bus_read_fn)(uint32_t addr, uint32_t width);
typedef void     (*bus_write_fn)(uint32_t addr, uint32_t width, uint32_t val);
typedef void     (*event_fn)(uint32_t kind, uint32_t a, uint32_t b);
typedef void*    (*ptr_map_fn)(uint32_t addr);

static bus_read_fn  g_read  = nullptr;
static bus_write_fn g_write = nullptr;
static event_fn     g_event = nullptr;
static ptr_map_fn   g_map   = nullptr;

static uint32_t g_cr_psw  = 0;
static uint32_t g_cr_fpsw = 0;
static uint32_t g_cr_isp  = 0;
static uint32_t g_cr_intb = 0;
static uint32_t g_cr_extb = 0;

static jmp_buf g_trap_env;
static int     g_trap_code = 0; /* 1 = app_entry, 2 = swrr_reset */

enum {
    EVT_APP_ENTRY = 1,
    EVT_SWRR      = 2,
    EVT_IRQ_CB    = 3,
};

struct Mmio8 {
    uint32_t addr;
    operator uint8_t() const { return static_cast<uint8_t>(g_read(addr, 1)); }
    Mmio8& operator=(uint8_t v)  { g_write(addr, 1, v); return *this; }
    Mmio8& operator=(const Mmio8& o) { return (*this = static_cast<uint8_t>(o)); }
    Mmio8& operator|=(uint8_t v) { g_write(addr, 1, static_cast<uint8_t>(g_read(addr, 1)) | v); return *this; }
    Mmio8& operator&=(uint8_t v) { g_write(addr, 1, static_cast<uint8_t>(g_read(addr, 1)) & v); return *this; }
};

struct Mmio16 {
    uint32_t addr;
    operator uint16_t() const { return static_cast<uint16_t>(g_read(addr, 2)); }
    Mmio16& operator=(uint16_t v) {
        g_write(addr, 2, v);
        if (addr == 0x000800C2u && v == 0xA501u) {
            if (g_event) g_event(EVT_SWRR, addr, v);
            g_trap_code = 2;
            longjmp(g_trap_env, 2);
        }
        return *this;
    }
    Mmio16& operator=(const Mmio16& o) { return (*this = static_cast<uint16_t>(o)); }
    Mmio16& operator|=(uint16_t v) { g_write(addr, 2, static_cast<uint16_t>(g_read(addr, 2)) | v); return *this; }
    Mmio16& operator&=(uint16_t v) { g_write(addr, 2, static_cast<uint16_t>(g_read(addr, 2)) & v); return *this; }
};

struct Mmio32 {
    uint32_t addr;
    operator uint32_t() const { return g_read(addr, 4); }
    Mmio32& operator=(uint32_t v) { g_write(addr, 4, v); return *this; }
    Mmio32& operator=(const Mmio32& o) { return (*this = static_cast<uint32_t>(o)); }
    Mmio32& operator|=(uint32_t v) { g_write(addr, 4, g_read(addr, 4) | v); return *this; }
    Mmio32& operator&=(uint32_t v) { g_write(addr, 4, g_read(addr, 4) & v); return *this; }
};

#define MMIO8(addr)  (Mmio8{static_cast<uint32_t>(addr)})
#define MMIO16(addr) (Mmio16{static_cast<uint32_t>(addr)})
#define MMIO32(addr) (Mmio32{static_cast<uint32_t>(addr)})
#define RX_PTR(type, addr) (reinterpret_cast<type>(g_map(static_cast<uint32_t>(addr))))
#define RX_CALL_IRQ_CB(fn_addr, id_ptr) do { if (g_event) g_event(EVT_IRQ_CB, (fn_addr), *(id_ptr)); } while (0)

void     __set_psw(uint32_t val)  { g_cr_psw = val; }
uint32_t __get_fpsw(void)         { return g_cr_fpsw; }
void     __set_fpsw(uint32_t val) { g_cr_fpsw = val; }
void     __set_isp(uint32_t val)  { g_cr_isp = val; }
void     __set_intb(uint32_t val) { g_cr_intb = val; }
void     __set_extb(uint32_t val) { g_cr_extb = val; }

void app_entry(void) {
    if (g_event) g_event(EVT_APP_ENTRY, 0xFFE00430u, 0);
    g_trap_code = 1;
    longjmp(g_trap_env, 1);
}

#include "bootloader-decompiled.c"

void ram_flasher_resume_D348(void) { ram_flasher_resume(); }
void ram_rf_memcpy_u32_D3A2(void *dst, const void *src, uint32_t len) {
    /* Route FCU RAM copy through g_write so FlashController.write_fcu_ram tracks fcu_loaded. */
    if (dst == g_map(0x007F8000u)) {
        const uint8_t *s = static_cast<const uint8_t *>(src);
        for (uint32_t i = 0; i < len; i++) {
            g_write(0x007F8000u + i, 1, s[i]);
        }
        return;
    }
    rf_memcpy_u32(static_cast<uint8_t *>(dst), static_cast<const uint8_t *>(src), len);
}
uint32_t ram_rf_faci_enter_pe(void)    { return rf_faci_enter_pe(); }
uint32_t ram_rf_faci_exit_pe(void)     { return rf_faci_exit_pe(); }
uint32_t ram_rf_faci_forced_stop(void) { return rf_faci_forced_stop(); }

extern "C" {

void harness_init(bus_read_fn r, bus_write_fn w, event_fn e, ptr_map_fn m) {
    g_read = r; g_write = w; g_event = e; g_map = m;
    g_cr_psw = g_cr_fpsw = g_cr_isp = g_cr_intb = g_cr_extb = 0;
    g_trap_code = 0;
}

void harness_set_fpsw(uint32_t v) { g_cr_fpsw = v; }
void harness_get_crs(uint32_t out[5]) {
    out[0] = g_cr_psw;
    out[1] = g_cr_fpsw;
    out[2] = g_cr_isp;
    out[3] = g_cr_intb;
    out[4] = g_cr_extb;
}

int call_reset_handler(void) {
    g_trap_code = 0;
    if (setjmp(g_trap_env) == 0) {
        Reset_Handler();
    }
    return g_trap_code;
}

int call_ram_flasher_start(void) {
    g_trap_code = 0;
    if (setjmp(g_trap_env) == 0) {
        ram_flasher_start();
    }
    return g_trap_code;
}

uint32_t call_rf_erase_block_checked(uint32_t addr) {
    return rf_erase_block_checked(addr);
}

uint32_t call_rf_program_block_checked(uint32_t src, uint32_t dst, uint16_t len) {
    return rf_program_block_checked(src, dst, len);
}

uint32_t call_rf_faci_erase_cmd(uint32_t addr) {
    return rf_faci_erase_cmd(addr);
}

uint32_t call_rf_faci_program_cmd(uint32_t src, uint32_t dst, uint16_t len) {
    return rf_faci_program_cmd(&src, &dst, &len);
}

uint32_t call_rf_faci_exit_pe(void) {
    return rf_faci_exit_pe();
}

uint32_t call_bsp_interrupt_control(uint32_t id, uint32_t cmd, uint32_t arg_val) {
    return bsp_interrupt_control(id, cmd, &arg_val);
}

} // extern "C"
"""

_READ_CB = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_WRITE_CB = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_EVENT_CB = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_MAP_CB = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_uint32)


class _TrackedBus:
    """Shared MemoryBus wrapper with MMIO write log and flat host pointer mapping."""

    def __init__(self, rom_hi: bytes, rom_lo: bytes | None = None) -> None:
        code = Chip(bytearray(b"\xff" * (4 * 1024 * 1024)))
        if rom_lo is not None:
            code.data[0 : len(rom_lo)] = rom_lo
        code.data[0x200000 : 0x200000 + len(rom_hi)] = rom_hi
        data_chip = Chip(bytearray(b"\xff" * (64 * 1024)))
        self.code = code
        self.mem = MemoryBus(rom_hi)
        self.mem.attach_flash(code, data_chip)
        faci_ctrl = self.mem.faci
        assert faci_ctrl is not None
        self.faci = faci_ctrl

        # Back all on-chip MMIO registers (0x80000..0x8FFFF except FWEPROR @ 0x8C296
        # which FlashController binds) with a flat Big-Endian byte array so RMW ops
        # (BSET/BCLR/PLLCR/IPR/OSCOVFSR/DPSBYCR) behave identically on both sides.
        mmio_backing = bytearray(0x10000)

        def _mmio_read(addr: int, size: int) -> int:
            off = addr - 0x00080000
            val = 0
            for i in range(size):
                val = (val << 8) | mmio_backing[off + i]
            return val

        def _mmio_write(addr: int, size: int, val: int) -> None:
            off = addr - 0x00080000
            for i in range(size):
                mmio_backing[off + i] = (val >> (8 * (size - 1 - i))) & 0xFF

        self.mem.bind_region(0x00080000, 0xC294, read=_mmio_read, write=_mmio_write, name="test_mmio_lo")
        self.mem.bind_register(
            0x0008C294,
            1,
            lambda: mmio_backing[0xC294],
            lambda v: mmio_backing.__setitem__(0xC294, v & 0xFF),
            name="HOCOPCR",
        )
        self.mem.bind_region(0x0008C298, 0x3D68, read=_mmio_read, write=_mmio_write, name="test_mmio_hi")
        self.mmio_backing = mmio_backing

        # OSCOVFSR: MOOVF (bit0) | PLOVF (bit2) ready immediately for both sides.
        mmio_backing[0x003C] = 0x05
        self.mmio_writes: dict[int, int] = {}
        self.swrr_triggered = False

        # Host-mappable backing buffers kept in sync with MemoryBus for RX_PTR().
        self._flash_buf = (ctypes.c_ubyte * len(code.data)).from_buffer(code.data)
        self._ram_buf = (ctypes.c_ubyte * len(self.mem.ram_low)).from_buffer(self.mem.ram_low)
        self._fcu_rom_buf = (ctypes.c_ubyte * faci.FCU_SIZE)(*self.faci.fcu_rom)
        self._fcu_ram_buf = (ctypes.c_ubyte * faci.FCU_SIZE).from_buffer(self.faci.fcu_ram)

    def read(self, addr: int, width: int) -> int:
        if width == 1:
            return self.mem.read_u8(addr)
        if width == 2:
            return self.mem.read_u16(addr)
        if width == 4:
            return self.mem.read_u32(addr)
        raise ValueError(f"unsupported read width {width}")

    def write(self, addr: int, width: int, val: int) -> None:
        if 0x00080000 <= addr < 0x00090000:
            for i in range(width):
                shift = 8 * (width - 1 - i)
                self.mmio_writes[addr + i] = (val >> shift) & 0xFF
        if addr == 0x000800C2 and val == 0xA501:
            self.swrr_triggered = True
        if width == 1:
            self.mem.write_u8(addr, val & 0xFF)
        elif width == 2:
            self.mem.write_u16(addr, val & 0xFFFF)
        elif width == 4:
            self.mem.write_u32(addr, val & 0xFFFFFFFF)
        else:
            raise ValueError(f"unsupported write width {width}")

    def map_ptr(self, addr: int) -> int:
        if 0xFFC00000 <= addr <= 0xFFFFFFFF:
            return ctypes.addressof(self._flash_buf) + (addr - 0xFFC00000)
        if 0x00000000 <= addr < len(self.mem.ram_low):
            return ctypes.addressof(self._ram_buf) + addr
        if 0xFEFFF000 <= addr < 0xFEFFF000 + faci.FCU_SIZE:
            return ctypes.addressof(self._fcu_rom_buf) + (addr - 0xFEFFF000)
        if 0x007F8000 <= addr < 0x007F8000 + faci.FCU_SIZE:
            return ctypes.addressof(self._fcu_ram_buf) + (addr - 0x007F8000)
        raise ValueError(f"unmapped RX_PTR address 0x{addr:08X}")


def _make_rx_cpu(bus: _TrackedBus, pc: int, *, sp: int = 0x0007F000) -> RxCpu:
    cpu = RxCpu(bus.mem)
    cpu.pc = pc
    cpu.r[0] = sp
    # Record all on-chip MMIO writes made by the RX CPU.
    orig_w8 = bus.mem.write_u8
    orig_w16 = bus.mem.write_u16
    orig_w32 = bus.mem.write_u32

    def _w8(addr: int, val: int) -> None:
        if 0x00080000 <= addr < 0x00090000:
            bus.mmio_writes[addr] = val & 0xFF
        orig_w8(addr, val)

    def _w16(addr: int, val: int) -> None:
        if 0x00080000 <= addr < 0x00090000:
            bus.mmio_writes[addr] = (val >> 8) & 0xFF
            bus.mmio_writes[addr + 1] = val & 0xFF
        if addr == 0x000800C2 and (val & 0xFFFF) == 0xA501:
            bus.swrr_triggered = True
        orig_w16(addr, val)

    def _w32(addr: int, val: int) -> None:
        if 0x00080000 <= addr < 0x00090000:
            for i in range(4):
                bus.mmio_writes[addr + i] = (val >> (8 * (3 - i))) & 0xFF
        orig_w32(addr, val)

    bus.mem.write_u8 = _w8  # type: ignore[method-assign]
    bus.mem.write_u16 = _w16  # type: ignore[method-assign]
    bus.mem.write_u32 = _w32  # type: ignore[method-assign]
    return cpu


def _call_rx_fn(bus: _TrackedBus, pc: int, args: tuple[int, ...] = (), *, max_steps: int = 200_000) -> tuple[int, RxCpu]:
    sentinel = 0x00000000
    cpu = _make_rx_cpu(bus, pc)
    cpu.r[0] -= 4
    bus.mem.write_u32(cpu.r[0], sentinel)
    for i, val in enumerate(args):
        cpu.r[i + 1] = val & 0xFFFFFFFF
    cpu.breakpoints.add(sentinel)
    reason = cpu.run(max_steps)
    assert reason == "breakpoint", f"RX fn 0x{pc:08X} stopped with {reason} at PC=0x{cpu.pc:08X}"
    return cpu.r[1] & 0xFFFFFFFF, cpu


class TestBootloaderDecompiledDifferential(unittest.TestCase):
    _tmpdir: Path
    _lib: ctypes.CDLL
    _rom_hi: bytes

    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("clang++") is None or shutil.which("clang") is None:
            raise unittest.SkipTest("clang/clang++ required for bootloader differential tests")
        rom_hi = load_rom_only("127")
        if rom_hi is None:
            raise unittest.SkipTest("ID-52 1.27 component1.bin required for bootloader differential tests")
        cls._rom_hi = rom_hi
        cls._tmpdir = Path(tempfile.mkdtemp(prefix="id52-test-bl-"))
        src = cls._tmpdir / "harness.cpp"
        so = cls._tmpdir / "harness.so"
        src.write_text(_HARNESS_CPP, encoding="utf-8")
        res = subprocess.run(
            [
                "clang++",
                "-shared",
                "-fPIC",
                "-O2",
                "-std=c++17",
                "-I",
                str(DECOMP_C.parent),
                str(src),
                "-o",
                str(so),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Failed to compile bootloader harness:\n{res.stderr}")
        lib = ctypes.CDLL(str(so))
        lib.harness_init.argtypes = [_READ_CB, _WRITE_CB, _EVENT_CB, _MAP_CB]
        lib.harness_set_fpsw.argtypes = [ctypes.c_uint32]
        lib.harness_get_crs.argtypes = [ctypes.POINTER(ctypes.c_uint32)]
        lib.call_reset_handler.restype = ctypes.c_int
        lib.call_ram_flasher_start.restype = ctypes.c_int
        lib.call_rf_erase_block_checked.argtypes = [ctypes.c_uint32]
        lib.call_rf_erase_block_checked.restype = ctypes.c_uint32
        lib.call_rf_program_block_checked.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint16]
        lib.call_rf_program_block_checked.restype = ctypes.c_uint32
        lib.call_rf_faci_erase_cmd.argtypes = [ctypes.c_uint32]
        lib.call_rf_faci_erase_cmd.restype = ctypes.c_uint32
        lib.call_rf_faci_program_cmd.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint16]
        lib.call_rf_faci_program_cmd.restype = ctypes.c_uint32
        lib.call_rf_faci_exit_pe.restype = ctypes.c_uint32
        lib.call_bsp_interrupt_control.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32]
        lib.call_bsp_interrupt_control.restype = ctypes.c_uint32
        cls._lib = lib

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "_tmpdir") and cls._tmpdir.exists():
            shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def _bind_c(self, bus: _TrackedBus, events: list[tuple[int, int, int]] | None = None):
        r_cb = _READ_CB(bus.read)
        w_cb = _WRITE_CB(bus.write)
        e_cb = _EVENT_CB(lambda k, a, b: events.append((k, a, b)) if events is not None else None)
        m_cb = _MAP_CB(bus.map_ptr)
        self._lib.harness_init(r_cb, w_cb, e_cb, m_cb)
        return (r_cb, w_cb, e_cb, m_cb)

    def _c_crs(self) -> tuple[int, int, int, int, int]:
        arr = (ctypes.c_uint32 * 5)()
        self._lib.harness_get_crs(arr)
        return (int(arr[0]), int(arr[1]), int(arr[2]), int(arr[3]), int(arr[4]))

    def test_c11_syntax_pedantic(self) -> None:
        res = subprocess.run(
            ["clang", "-fsyntax-only", "-std=c11", "-Wall", "-Wextra", "-Wpedantic", str(DECOMP_C)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertEqual(res.stderr, "")

    def _run_reset_diff(self, iokeep: int) -> None:
        bus_rx = _TrackedBus(self._rom_hi)
        bus_c = _TrackedBus(self._rom_hi)
        bus_rx.mem.write_u8(0x0008C280, iokeep << 6)
        bus_c.mem.write_u8(0x0008C280, iokeep << 6)

        # Run original ROM Reset_Handler until app_entry (0xFFE00430).
        cpu = _make_rx_cpu(bus_rx, 0xFFFFE281)
        cpu.breakpoints.add(0xFFE00430)
        reason = cpu.run(500_000)
        self.assertEqual(reason, "breakpoint")
        self.assertEqual(cpu.pc, 0xFFE00430)

        # Run decompiled C Reset_Handler.
        events: list[tuple[int, int, int]] = []
        _keep = self._bind_c(bus_c, events)
        trap = self._lib.call_reset_handler()
        self.assertEqual(trap, 1)
        self.assertEqual(events, [(1, 0xFFE00430, 0)])

        # Control registers: PSW control bits (masking ALU Z/C/S/O), FPSW, ISP, INTB, plus EXTB
        c_psw, c_fpsw, c_isp, c_intb, c_extb = self._c_crs()
        self.assertEqual((c_psw & ~0xF, c_fpsw, c_isp, c_intb), (cpu.psw & ~0xF, cpu.fpsw, cpu.isp, cpu.intb))
        self.assertEqual(c_extb, 0xFFFFFF00)

        # Every on-chip MMIO register written by either side must match exactly.
        self.assertEqual(bus_c.mmio_writes, bus_rx.mmio_writes)

        # RAM regions initialized by Bootloader: 0x404..0x4EF, 0x7D6B4..0x7D9E7.
        self.assertEqual(bytes(bus_c.mem.ram_low[0x404:0x4F0]), bytes(bus_rx.mem.ram_low[0x404:0x4F0]))
        self.assertEqual(bytes(bus_c.mem.ram_low[0x7D6B4:0x7D9E8]), bytes(bus_rx.mem.ram_low[0x7D6B4:0x7D9E8]))

    def test_reset_cold_boot(self) -> None:
        self._run_reset_diff(iokeep=0)

    def test_reset_warm_boot_iokeep(self) -> None:
        self._run_reset_diff(iokeep=1)

    def test_reset_update_marker_resume(self) -> None:
        # Prepare low 2 MiB identical to high 2 MiB except:
        #   - 1 differing 32 KiB block at offset 0x000000 (0xFFE00000)
        #   - 1 differing 8 KiB block at offset 0x1F0000 (0xFFFF0000)
        #   - non-FF update marker at 0xFFDFFFF0 (offset 0x1FFFF0)
        rom_lo = bytearray(self._rom_hi)
        rom_lo[0x000000:0x000100] = bytes((i ^ 0x5A) for i in range(256))
        rom_lo[0x1F0000:0x1F0100] = bytes((i ^ 0xA5) for i in range(256))
        rom_lo[0x1FFFF0:0x200000] = b"UPDATE_PENDING!!"

        bus_rx = _TrackedBus(self._rom_hi, bytes(rom_lo))
        bus_c = _TrackedBus(self._rom_hi, bytes(rom_lo))

        # Run original ROM Reset_Handler -> copies flasher to RAM 0x7D300 -> executes -> SWRR.
        cpu = _make_rx_cpu(bus_rx, 0xFFFFE281)
        # Stop right at the infinite loop after SWRR (RAM 0x7D381 = ROM 0xFFFFF461).
        cpu.breakpoints.add(0x0007D381)
        reason = cpu.run(30_000_000)
        self.assertEqual(reason, "breakpoint", f"stopped with {reason} at PC=0x{cpu.pc:08X}")
        self.assertTrue(bus_rx.swrr_triggered)

        # Run decompiled C Reset_Handler.
        events: list[tuple[int, int, int]] = []
        _keep = self._bind_c(bus_c, events)
        trap = self._lib.call_reset_handler()
        self.assertEqual(trap, 2)
        self.assertTrue(bus_c.swrr_triggered)
        self.assertEqual(events, [(2, 0x000800C2, 0xA501)])

        # Both sides must have identical 4 MiB Code Flash (including cleared 32 KiB marker block!).
        self.assertEqual(bytes(bus_c.code.data), bytes(bus_rx.code.data))
        self.assertEqual(bytes(bus_c.code.data[0x1F8000:0x200000]), b"\xff" * 0x8000)
        # FCU RAM copy matches (4 KiB FCU firmware).
        self.assertEqual(bytes(bus_c.faci.fcu_ram), bytes(bus_rx.faci.fcu_ram))
        # Result status & block counter match (62 * 32 KiB + 8 * 8 KiB = 70 blocks).
        self.assertEqual(bus_c.mem.read_u16(0x40A), 70)
        self.assertEqual(bus_rx.mem.read_u16(0x40A), 70)
        self.assertEqual(bytes(bus_c.mem.ram_low[0x404:0x414]), bytes(bus_rx.mem.ram_low[0x404:0x414]))
        self.assertEqual(bus_c.mmio_writes, bus_rx.mmio_writes)

    def test_ram_flasher_start_flag_at_0x409(self) -> None:
        # Verify [0x409] == 0 skips flashing, turns off PF5/P07, and resets.
        for flag_val in (0, 1):
            bus_rx = _TrackedBus(self._rom_hi, self._rom_hi)
            bus_c = _TrackedBus(self._rom_hi, self._rom_hi)
            bus_rx.mem.write_u8(0x409, flag_val)
            bus_c.mem.write_u8(0x409, flag_val)
            bus_rx.mem.write_u8(0x8C02F, 0x20)
            bus_c.mem.write_u8(0x8C02F, 0x20)
            bus_rx.mem.write_u8(0x8C020, 0x80)
            bus_c.mem.write_u8(0x8C020, 0x80)
            bus_rx.faci.set_protect(1)
            bus_c.faci.set_protect(1)

            cpu = _make_rx_cpu(bus_rx, 0xFFFFF3E0)
            cpu.breakpoints.add(0xFFFFF426)
            reason = cpu.run(30_000_000)
            self.assertEqual(reason, "breakpoint")

            _keep = self._bind_c(bus_c)
            trap = self._lib.call_ram_flasher_start()
            self.assertEqual(trap, 2)
            self.assertEqual(bus_c.mem.read_u16(0x40A), bus_rx.mem.read_u16(0x40A))
            self.assertEqual(bytes(bus_c.mem.ram_low[0x404:0x414]), bytes(bus_rx.mem.ram_low[0x404:0x414]))
            self.assertEqual(bus_c.mmio_writes, bus_rx.mmio_writes)

    def test_faci_boundaries_and_error_classification(self) -> None:
        # 1. rf_erase_block_checked address boundaries (0xFFFFF522)
        for addr in (0xFFBFFFFF, 0xFFC00000, 0xFFFFE000, 0xFFFFE001, 0xFFFFFFFF):
            bus_rx = _TrackedBus(self._rom_hi)
            bus_c = _TrackedBus(self._rom_hi)
            bus_rx.faci.set_protect(1)
            bus_c.faci.set_protect(1)
            rc_rx, _ = _call_rx_fn(bus_rx, 0xFFFFF522, (addr,))
            _keep = self._bind_c(bus_c)
            rc_c = self._lib.call_rf_erase_block_checked(addr)
            self.assertEqual(rc_c, rc_rx, f"erase boundary mismatch for 0x{addr:08X}")

        # 2. rf_program_block_checked parameter boundaries (0xFFFFF557)
        prog_cases = [
            (0xFFC00000, 0xFFBFFF00, 0x0100),  # dst < 0xFFC00000 -> 0xB
            (0xFFC00000, 0xFFE00001, 0x0100),  # unaligned dst -> 0xB
            (0xFFC00000, 0xFFE00000, 0x0080),  # unaligned len -> 0xA
            (0xFFC00000, 0xFFFFFF00, 0x0200),  # wrap-around -> 0xA
            (0xFFC00000, 0xFFE00000, 0x0100),  # valid 256 B -> 0
        ]
        for src, dst, length in prog_cases:
            bus_rx = _TrackedBus(self._rom_hi)
            bus_c = _TrackedBus(self._rom_hi)
            bus_rx.faci.set_protect(1)
            bus_c.faci.set_protect(1)
            rc_rx, _ = _call_rx_fn(bus_rx, 0xFFFFF557, (src, dst, length))
            _keep = self._bind_c(bus_c)
            rc_c = self._lib.call_rf_program_block_checked(src, dst, length)
            self.assertEqual(rc_c, rc_rx, f"program boundary mismatch for {(hex(src), hex(dst), hex(length))}")

        # 3. rf_faci_exit_pe priority: CMDLK=1 + FENTRYR!=0 must return 4 (not 3)!
        for cmdlk, stuck_fentry in ((0, 0), (0, 1), (1, 0), (1, 1)):
            bus_rx = _TrackedBus(self._rom_hi)
            bus_c = _TrackedBus(self._rom_hi)
            for b in (bus_rx, bus_c):
                b.faci.fastat = 0x10 if cmdlk else 0x00
                b.faci.mode = 1
                if stuck_fentry:
                    orig_write = b.faci.write

                    def _stuck(addr: int, width: int, val: int, orig=orig_write) -> None:
                        if addr == 0x007FE084:
                            return
                        orig(addr, width, val)

                    b.faci.write = _stuck  # type: ignore[method-assign]
            rc_rx, _ = _call_rx_fn(bus_rx, 0xFFFFF6FC)
            _keep = self._bind_c(bus_c)
            rc_c = self._lib.call_rf_faci_exit_pe()
            self.assertEqual(rc_c, rc_rx, f"exit_pe mismatch for cmdlk={cmdlk}, stuck={stuck_fentry}")

        # 4. rf_faci_erase_cmd error classification matrix (FPESTAT × FSTATR)
        for fpestat in (0x00, 0x01, 0x02, 0x03):
            for fstatr_err in (0x0000, 0x1000, 0x2000, 0x3000):
                bus_rx = _TrackedBus(self._rom_hi)
                bus_c = _TrackedBus(self._rom_hi)
                for b in (bus_rx, bus_c):
                    # Inject CMDLK=1 + synthetic FPESTAT/FSTATR error flags after erase confirm.
                    def _err_read(addr: int, width: int, fp=fpestat, fe=fstatr_err) -> int:
                        if addr == 0x007FE010:
                            return 0x10  # CMDLK=1
                        if addr == 0x007FE082:
                            return 0x80 | ((fe >> 8) & 0x30)  # FRDY=1 | ERSERR/PRGERR
                        if addr == 0x007FE0C0:
                            return fp
                        return 0

                    b.faci.read = _err_read  # type: ignore[method-assign]
                    b.faci.write = lambda a, w, v: None  # type: ignore[method-assign]
                    b.faci.write_command = lambda a, w, v: None  # type: ignore[method-assign]
                rc_rx, _ = _call_rx_fn(bus_rx, 0xFFFFF5B0, (0xFFE00000,))
                _keep = self._bind_c(bus_c)
                rc_c = self._lib.call_rf_faci_erase_cmd(0xFFE00000)
                self.assertEqual(rc_c, rc_rx, f"classify mismatch for fpestat={fpestat}, fstatr={hex(fstatr_err)}")

    def test_bsp_interrupt_control(self) -> None:
        # Test single-source enable/disable (NMI=2, FPSW=3 with upper bits set!, BUSERR=11),
        # group enable/disable across all 4 groups, prio maxing, GEN!=0 refusal, and invalid cmds.
        cases = [
            # (id, cmd, arg_val, init_fpsw, gen_addr, gen_val)
            (2, 1, 0, 0x00000100, 0, 0),
            (2, 2, 0, 0x00000100, 0, 0),
            (3, 1, 0, 0xFC000103, 0, 0),
            (3, 2, 0, 0xFC007D03, 0, 0),  # verifies upper 16 bits 0xFC00 are preserved!
            (0x0B, 1, 0, 0, 0, 0),
            (0x0B, 2, 0, 0, 0, 0),
            (0x0D, 3, 5, 0, 0, 0),        # GROUPBL0 enable prio=5
            (0x0D, 3, 0, 0, 0, 0),        # invalid prio=0 -> 2
            (0x0D, 3, 16, 0, 0, 0),       # invalid prio=16 -> 2
            (0x0D, 4, 0, 0, 0x87670, 0),  # GROUPBL0 disable ok -> 0
            (0x0D, 4, 0, 0, 0x87670, 1),  # GROUPBL0 disable refused -> 4
            (0x2A, 3, 7, 0, 0, 0),        # GROUPBL1 enable
            (0x3F, 3, 9, 0, 0, 0),        # GROUPAL0 enable
            (0x51, 3, 15, 0, 0, 0),       # GROUPAL1 enable
            (0x55, 3, 1, 0, 0, 0),        # out-of-range id -> 2
            (0x0B, 5, 0, 0, 0, 0),        # invalid cmd -> 2
            (0x00, 0, 0, 0, 0, 0),        # cmd=0 with unset callback (0) -> 1
        ]
        for irq_id, cmd, arg_val, init_fpsw, gen_addr, gen_val in cases:
            bus_rx = _TrackedBus(self._rom_hi)
            bus_c = _TrackedBus(self._rom_hi)
            if gen_addr:
                bus_rx.mem.write_u32(gen_addr, gen_val)
                bus_c.mem.write_u32(gen_addr, gen_val)
            # Put arg_val in RAM 0x500 for RX pointer argument.
            bus_rx.mem.write_u32(0x500, arg_val)

            cpu = _make_rx_cpu(bus_rx, 0xFFFFECC5)
            cpu.fpsw = init_fpsw
            cpu.r[0] -= 4
            bus_rx.mem.write_u32(cpu.r[0], 0)
            cpu.r[1], cpu.r[2], cpu.r[3] = irq_id, cmd, 0x500
            cpu.breakpoints.add(0)
            self.assertEqual(cpu.run(10_000), "breakpoint")
            rc_rx = cpu.r[1] & 0xFFFFFFFF

            _keep = self._bind_c(bus_c)
            self._lib.harness_set_fpsw(init_fpsw)
            rc_c = self._lib.call_bsp_interrupt_control(irq_id, cmd, arg_val)
            _, c_fpsw, _, _, _ = self._c_crs()

            self.assertEqual(rc_c, rc_rx, f"bsp_interrupt_control rc mismatch on {(irq_id, cmd, arg_val)}")
            self.assertEqual(c_fpsw, cpu.fpsw, f"FPSW mismatch on {(irq_id, cmd, arg_val)}")
            self.assertEqual(bus_c.mmio_writes, bus_rx.mmio_writes, f"MMIO mismatch on {(irq_id, cmd, arg_val)}")

    def test_asm_roundtrip_1to1_8kib(self) -> None:
        """Disassemble 0xFFFFE000..0xFFFFF793, re-assemble & link with rx-elf, and verify 8,192/8,192 B 1:1 match."""
        toolchain = REPO_ROOT / "build" / "toolchain" / "rx-build"
        objdump = toolchain / "binutils" / "objdump"
        objcopy = toolchain / "binutils" / "objcopy"
        as_bin = toolchain / "gas" / "as-new"
        ld_bin = toolchain / "ld" / "ld-new"
        if not all(p.exists() for p in (objdump, objcopy, as_bin, ld_bin)):
            self.skipTest("rx-elf binutils (gas/ld/objdump/objcopy) not built under build/toolchain/rx-build")

        bl_raw = self._rom_hi[0x1FE000:0x200000]
        self.assertEqual(len(bl_raw), 0x2000)

        # Convert 0xFFFFE000..0xFFFFF793 (6,036 B) from RX MDE=0 bus order (addr ^ 3) to instruction fetch order.
        code_raw = bl_raw[:0x1794]
        code_insn = b"".join(code_raw[i : i + 4][::-1] for i in range(0, len(code_raw), 4))

        with tempfile.TemporaryDirectory(prefix="id52-test-bl-asm-") as td_str:
            td = Path(td_str)
            (td / "code.bin").write_bytes(code_insn)
            res = subprocess.run(
                [
                    str(objdump),
                    "-D",
                    "-b",
                    "binary",
                    "-m",
                    "rx",
                    "-EL",
                    "--adjust-vma=0xFFFFE000",
                    str(td / "code.bin"),
                ],
                capture_output=True,
                text=True,
                check=True,
            )

            insns: list[tuple[int, bytes, str]] = []
            for line in res.stdout.splitlines():
                m = re.match(r"^\s*([0-9a-f]+):\s+((?:[0-9a-f]{2}\s+)+)\s*(.*)$", line)
                if m:
                    insns.append((int(m.group(1), 16), bytes.fromhex(m.group(2).replace(" ", "")), m.group(3).strip()))

            self.assertEqual(len(insns), 2250)
            self.assertEqual(sum(len(b) for _, b, _ in insns), len(code_insn))

            ext_syms: dict[str, int] = {}
            addr_set = {a for a, _, _ in insns}
            asm_lines = [".text", ".global _start", "_start:"]
            branch_re = re.compile(
                r"^((?:b(?:ra|sr|eq|ne|gt|ge|lt|le|gtu|geu|ltu|leu|c|nc|z|nz|o|no|p|n|pz))(?:\.[sbwa])?)\s+0x([0-9a-f]+)$"
            )
            imm32_re = re.compile(r"^(\S+)\s+#(-?0x[0-9a-f]+|-?\d+),\s*(.+)$")

            for addr, raw_b, asm in insns:
                asm_lines.append(f"L_{addr:08x}:")
                bm = branch_re.match(asm)
                if bm:
                    op, tgt = bm.group(1), int(bm.group(2), 16)
                    if tgt in addr_set:
                        asm_lines.append(f"    {op} L_{tgt:08x}")
                    else:
                        sym = f"EXT_{tgt:08x}"
                        ext_syms[sym] = tgt
                        asm_lines.append(f"    {op} {sym}")
                    continue
                # Preserve CC-RX 32-bit relocatable immediate widths via linker --defsym symbols.
                if (len(raw_b) == 6 and raw_b[0] == 0xFB and (raw_b[1] & 0x0F) == 0x02) or (
                    len(raw_b) == 7 and raw_b[0] == 0xFD and raw_b[1] == 0x73
                ):
                    im = imm32_re.match(asm)
                    if im:
                        op, imm_s, dst = im.group(1), im.group(2), im.group(3)
                        val = int(imm_s, 0) & 0xFFFFFFFF
                        sym = f"SYM_{val:08x}"
                        ext_syms[sym] = val
                        asm_lines.append(f"    {op} #{sym}, {dst}")
                        continue
                asm_lines.append(f"    {asm}")

            s_file = td / "bootloader.s"
            o_file = td / "bootloader.o"
            elf_file = td / "bootloader.elf"
            out_bin = td / "code_out.bin"
            s_file.write_text("\n".join(asm_lines) + "\n", encoding="utf-8")

            subprocess.run([str(as_bin), "-mcpu=rxv2", "-o", str(o_file), str(s_file)], check=True)
            ld_cmd = [str(ld_bin), "-Ttext=0xFFFFE000"]
            for sym, val in sorted(ext_syms.items()):
                ld_cmd.append(f"--defsym={sym}=0x{val:08x}")
            ld_cmd += ["-o", str(elf_file), str(o_file)]
            subprocess.run(ld_cmd, capture_output=True, text=True, check=True)
            subprocess.run([str(objcopy), "-O", "binary", "-j", ".text", str(elf_file), str(out_bin)], check=True)

            rebuilt_insn = out_bin.read_bytes()
            self.assertEqual(rebuilt_insn, code_insn)

            # Reconstruct full 8 KiB block (0xFFFFE000..0xFFFFFFFF) in RX MDE=0 bus order.
            rebuilt_8k = bytearray(b"\xff" * 0x2000)
            rebuilt_8k[0 : len(rebuilt_insn)] = b"".join(
                rebuilt_insn[i : i + 4][::-1] for i in range(0, len(rebuilt_insn), 4)
            )
            # 0xFFFFFAF0..0xFFFFFAFF: version tag
            rebuilt_8k[0x1AF0:0x1B00] = b"DX3867 V0.10-000"
            # 0xFFFFFB00..0xFFFFFEFF: INTB 256 vectors (Big-Endian)
            for i in range(256):
                vec = 0xFFFFE000 + (2 * i if i <= 16 else 2 * i + 12)
                struct.pack_into(">I", rebuilt_8k, 0x1B00 + 4 * i, vec)
            # 0xFFFFFF00..0xFFFFFFFF: EXTB exception vectors + constant + Reset Vector
            extb_entries = {
                0x1F50: 0xFFFFE902,
                0x1F54: 0xFFFFE91A,
                0x1F58: 0xFFFFE9FF,
                0x1F5C: 0xFFFFE932,
                0x1F60: 0xFFFFE9FF,
                0x1F64: 0xFFFFE94A,
                0x1F68: 0xFFFFE9FF,
                0x1F6C: 0xFFFFE9FF,
                0x1F70: 0xFFFFE9FF,
                0x1F74: 0xFFFFE9FF,
                0x1F78: 0xFFFFE96C,
                0x1F9C: 0x00000001,
                0x1FFC: 0xFFFFE281,
            }
            for off, val in extb_entries.items():
                struct.pack_into(">I", rebuilt_8k, off, val)

            self.assertEqual(bytes(rebuilt_8k), bl_raw)
            self.assertEqual(hashlib.sha256(rebuilt_8k).hexdigest(), hashlib.sha256(bl_raw).hexdigest())


if __name__ == "__main__":
    unittest.main()
