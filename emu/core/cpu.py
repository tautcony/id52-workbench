"""Renesas RXv1/RXv2/RXv3 CPU emulator in pure Python (Big-Endian MDE=0)."""

from __future__ import annotations

import ctypes
import math
import os
import shlex
import struct
import subprocess
from collections.abc import Callable
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NamedTuple

from emu.core.hooks import HookManager
from emu.core.memory import MemoryBus
from emu.core.rxops import EXT_ALU, mov_imm_destination


class RxTrap(Exception):
    """Raised when CPU hits an unimplemented instruction, BRK, or step limit."""


_F32_STRUCT = struct.Struct(">f")
_U32_STRUCT = struct.Struct(">I")
_F32_PACK = _F32_STRUCT.pack
_F32_UNPACK = _F32_STRUCT.unpack
_U32_PACK = _U32_STRUCT.pack
_U32_UNPACK = _U32_STRUCT.unpack


def _s8(v: int) -> int:
    v &= 0xFF
    return v - 0x100 if v & 0x80 else v


def _s16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def _s24(v: int) -> int:
    v &= 0xFFFFFF
    return v - 0x1000000 if v & 0x800000 else v


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


# PSW bit positions
PSW_C = 1 << 0
PSW_Z = 1 << 1
PSW_S = 1 << 2
PSW_O = 1 << 3
PSW_I = 1 << 16
PSW_U = 1 << 17
PSW_PM = 1 << 20

# MOVU.W [R14], R15 / CMP #375, R15 / BLTU back to the load.
_STARTUP_WAIT_CODE = bytes.fromhex("5cef760f770123fa")
_STARTUP_WAIT_OFFSETS = (0, 2, 6)
# Compare successive bytes from R1 and R2, with R14 counting up to R3.
_BYTE_COMPARE_CODE = bytes.fromhex("473e220efd382f621efd381547f520f2")
_BYTE_COMPARE_OFFSETS = (0, 2, 4, 7, 9, 12, 14)

_DISPLAY_CODE = bytes.fromhex("5f435f7247232414ef526c137612800262144be24b32d02f2ee8")
_DISPLAY_OFFSETS = (0, 2, 4, 6, 8, 10, 12, 16, 18, 20, 22, 24)

FAST_PATH_NAMES = ("startup_wait", "display_blit", "byte_compare", "poll")
DEFAULT_DISABLED_FAST_PATHS: frozenset[str] = frozenset()
_IS_BATCH_OP = tuple(op in (0x47, 0x58, 0x5C, 0x5F, 0xF4) for op in range(256))
_TPU_PRESCALE_TUPLE = (1, 4, 16, 64, 256, 1024, 256, 1024)


_RX_IO_READ_CB = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_RX_IO_WRITE_CB = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_RX_FETCH_CB = ctypes.CFUNCTYPE(ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_RX_TRACE_CB = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)
_RX_HOOK_CB = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_uint32)
_RX_BATCH_CB = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_uint32, ctypes.c_int32)
_RX_ICU_DMA_CB = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_uint32)
_RX_CMT_START_CB = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32)
_RX_SW_RESET_CB = ctypes.CFUNCTYPE(None)
_RX_GPIO_WRITE_CB = ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32)

_NULL_U8_PTR = ctypes.POINTER(ctypes.c_uint8)()
_NULL_U32_PTR = ctypes.POINTER(ctypes.c_uint32)()

_STOP_MAX_STEPS = 0
_STOP_WAITING = 1
_STOP_RESCHEDULE = 2
_STOP_BREAKPOINT = 3
_STOP_TRAP = 4
_STOP_DEEP_STANDBY = 5
_STOP_SW_RESET = 6

_TRAP_BRK = 1
_TRAP_UNHANDLED = 2
_TRAP_FLOAT = 3
_TRAP_RANGE = 4


class _RxCmtState(ctypes.Structure):
    _fields_ = (
        ("cmcr", ctypes.c_uint16),
        ("cmcnt", ctypes.c_uint16),
        ("cmcor", ctypes.c_uint16),
        ("running", ctypes.c_uint8),
        ("vector", ctypes.c_uint8),
        ("rem", ctypes.c_uint32),
    )


class _RxTpuState(ctypes.Structure):
    _fields_ = (
        ("tcr", ctypes.c_uint8),
        ("tmdr", ctypes.c_uint8),
        ("tior", ctypes.c_uint8),
        ("tiorl", ctypes.c_uint8),
        ("tier", ctypes.c_uint8),
        ("tsr", ctypes.c_uint8),
        ("running", ctypes.c_uint8),
        ("has_cd", ctypes.c_uint8),
        ("vec_a", ctypes.c_uint8),
        ("vec_b", ctypes.c_uint8),
        ("tcnt", ctypes.c_uint16),
        ("tgra", ctypes.c_uint16),
        ("tgrb", ctypes.c_uint16),
        ("tgrc", ctypes.c_uint16),
        ("tgrd", ctypes.c_uint16),
        ("rem", ctypes.c_uint32),
    )


class _RxCmtwState(ctypes.Structure):
    _fields_ = (
        ("cmwstr", ctypes.c_uint16),
        ("cmwcr", ctypes.c_uint16),
        ("cmwior", ctypes.c_uint16),
        ("active", ctypes.c_uint8),
        ("_pad", ctypes.c_uint8),
        ("cmwcnt", ctypes.c_uint32),
        ("cmwcor", ctypes.c_uint32),
        ("cmwicr0", ctypes.c_uint32),
        ("cmwicr1", ctypes.c_uint32),
        ("cmwocr0", ctypes.c_uint32),
        ("cmwocr1", ctypes.c_uint32),
        ("rem", ctypes.c_uint32),
    )


class _RxOnchipState(ctypes.Structure):
    _fields_ = (
        ("sys_enabled", ctypes.c_uint8),
        ("icu_enabled", ctypes.c_uint8),
        ("timers_enabled", ctypes.c_uint8),
        ("gpio_enabled", ctypes.c_uint8),
        ("adc_enabled", ctypes.c_uint8),
        ("sdhi_enabled", ctypes.c_uint8),
        ("usb_enabled", ctypes.c_uint8),
        ("subcpu_enabled", ctypes.c_uint8),
        ("sys_dirty", ctypes.c_uint8),
        ("icu_dirty", ctypes.c_uint8),
        ("timers_dirty", ctypes.c_uint8),
        ("adc_dirty", ctypes.c_uint8),
        ("sdhi_dirty", ctypes.c_uint8),
        ("subcpu_dirty", ctypes.c_uint8),
        ("sw_reset_pending", ctypes.c_uint8),
        ("_pad0", ctypes.c_uint8),
        # SYSTEM / CGC
        ("sys_syscr0", ctypes.c_uint16),
        ("sys_syscr1", ctypes.c_uint16),
        ("sys_sbycr", ctypes.c_uint16),
        ("sys_sckcr2", ctypes.c_uint16),
        ("sys_sckcr3", ctypes.c_uint16),
        ("sys_pllcr", ctypes.c_uint16),
        ("sys_prcr", ctypes.c_uint16),
        ("_sys_pad", ctypes.c_uint16),
        ("sys_mstpcra", ctypes.c_uint32),
        ("sys_mstpcrb", ctypes.c_uint32),
        ("sys_mstpcrc", ctypes.c_uint32),
        ("sys_mstpcrd", ctypes.c_uint32),
        ("sys_sckcr", ctypes.c_uint32),
        ("sys_software_resets", ctypes.c_uint32),
        ("sys_pllcr2", ctypes.c_uint8),
        ("sys_mosccr", ctypes.c_uint8),
        ("sys_sosccr", ctypes.c_uint8),
        ("sys_lococr", ctypes.c_uint8),
        ("sys_ilococr", ctypes.c_uint8),
        ("sys_hococr", ctypes.c_uint8),
        ("sys_moscwtcr", ctypes.c_uint8),
        ("sys_mofcr", ctypes.c_uint8),
        ("sys_hocopcr", ctypes.c_uint8),
        ("sys_volsr", ctypes.c_uint8),
        ("sys_rstsr2", ctypes.c_uint8),
        ("sys_rstsr0", ctypes.c_uint8),
        ("sys_rstsr1", ctypes.c_uint8),
        ("sys_dpsbycr", ctypes.c_uint8),
        ("sys_rstsr0_lp", ctypes.c_uint8),
        ("sys_rstsr1_lp", ctypes.c_uint8),
        ("sys_dpsier", ctypes.POINTER(ctypes.c_uint8)),
        ("sys_dpsifr", ctypes.POINTER(ctypes.c_uint8)),
        ("sys_dpsiegr", ctypes.POINTER(ctypes.c_uint8)),
        # ICU
        ("icu_ir", ctypes.POINTER(ctypes.c_uint8)),
        ("icu_ier", ctypes.POINTER(ctypes.c_uint8)),
        ("icu_ipr", ctypes.POINTER(ctypes.c_uint8)),
        ("icu_dmrsr_raw", ctypes.POINTER(ctypes.c_uint8)),
        ("icu_irqcr", ctypes.POINTER(ctypes.c_uint8)),
        ("icu_irqflte", ctypes.POINTER(ctypes.c_uint8)),
        ("icu_irqfltc", ctypes.POINTER(ctypes.c_uint8)),
        ("icu_dmrsr", ctypes.c_uint8 * 8),
        ("icu_ier_mask", ctypes.c_uint64 * 4),
        ("icu_dmrsr_mask", ctypes.c_uint64 * 4),
        ("icu_active_mask", ctypes.c_uint64 * 4),
        ("icu_route_gen", ctypes.c_uint32),
        ("_icu_pad", ctypes.c_uint32),
        ("icu_delivered", ctypes.c_uint32 * 256),
        # Timers
        ("cmt", _RxCmtState * 4),
        ("tpu", _RxTpuState * 6),
        ("cmtw", _RxCmtwState),
        ("tmr_regs", ctypes.POINTER(ctypes.c_uint8)),
        ("tmr_rem", ctypes.c_uint32),
        ("tmr_cps", ctypes.c_uint32),
        ("tpu_tstr", ctypes.c_uint8),
        ("tpu_tsyr", ctypes.c_uint8),
        ("tmr_active", ctypes.c_uint8),
        ("deadline_valid", ctypes.c_uint8),
        ("has_deadline", ctypes.c_uint8),
        ("sched_deadline_valid", ctypes.c_uint8),
        ("has_sched_deadline", ctypes.c_uint8),
        ("_tmr_pad", ctypes.c_uint8),
        ("sched_route_gen", ctypes.c_uint32),
        ("_tmr_pad2", ctypes.c_uint32),
        ("timers_last_steps", ctypes.c_uint64),
        ("cached_deadline", ctypes.c_uint64),
        ("cached_sched_deadline", ctypes.c_uint64),
        ("slice_limit", ctypes.c_uint64),
        # GPIO + Sub-CPU
        ("gpio_pdr", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_podr", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_pmr", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_odr", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_pcr", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_dscr", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_ext_mask", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_ext_drive", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_default_pull", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_od_mask", ctypes.POINTER(ctypes.c_uint8)),
        ("gpio_watched_mask", ctypes.POINTER(ctypes.c_uint8)),
        ("subcpu_tx_active", ctypes.c_uint8),
        ("subcpu_ack_level", ctypes.c_uint8),
        ("subcpu_tx_bit_idx", ctypes.c_uint8),
        ("subcpu_tx_cur_byte", ctypes.c_uint8),
        ("subcpu_rx_active", ctypes.c_uint8),
        ("subcpu_rx_bit_idx", ctypes.c_uint8),
        ("subcpu_miso_level", ctypes.c_uint8),
        ("_subcpu_pad", ctypes.c_uint8),
        ("subcpu_rx_byte_idx", ctypes.c_uint32),
        ("subcpu_rx_len", ctypes.c_uint32),
        ("subcpu_tx_len", ctypes.c_uint32),
        ("subcpu_rx_buf", ctypes.POINTER(ctypes.c_uint8)),
        ("subcpu_tx_buf", ctypes.c_uint8 * 256),
        # S12AD
        ("adc_regs", ctypes.POINTER(ctypes.c_uint8) * 2),
        ("adc_channels", (ctypes.c_uint16 * 21) * 2),
        ("adc_conversions", ctypes.c_uint32),
        ("adc_unit_conversions", ctypes.c_uint32 * 2),
        # SDHI
        ("sdhi_info1", ctypes.c_uint32),
        ("sdhi_info2", ctypes.c_uint32),
        ("sdhi_argument", ctypes.c_uint32),
        ("sdhi_rsp", ctypes.c_uint32 * 4),
        ("sdhi_card_present", ctypes.c_uint8),
        ("_sdhi_pad", ctypes.c_uint8 * 3),
        # USBa
        ("usb_syscfg", ctypes.c_uint16),
        ("usb_buswait", ctypes.c_uint16),
        ("usb_dvstctr0", ctypes.c_uint16),
        ("usb_testmode", ctypes.c_uint16),
        ("usb_intenb0", ctypes.c_uint16),
        ("usb_brdyenb", ctypes.c_uint16),
        ("usb_nrdyenb", ctypes.c_uint16),
        ("usb_bempenb", ctypes.c_uint16),
        ("usb_sofcfg", ctypes.c_uint16),
        ("usb_physet", ctypes.c_uint16),
        ("usb_suspmode", ctypes.c_uint16),
        ("usb_intsts0_latched", ctypes.c_uint16),
        ("usb_brdysts", ctypes.c_uint16),
        ("usb_nrdysts", ctypes.c_uint16),
        ("usb_bempsts", ctypes.c_uint16),
        ("usb_frmnum", ctypes.c_uint16),
        ("usb_ufrmnum", ctypes.c_uint16),
        ("usb_usbaddr", ctypes.c_uint16),
        ("usb_usbreq", ctypes.c_uint16),
        ("usb_usbval", ctypes.c_uint16),
        ("usb_usbindx", ctypes.c_uint16),
        ("usb_usbleng", ctypes.c_uint16),
        ("usb_vbus_connected", ctypes.c_uint8),
        ("usb_dvsq", ctypes.c_uint8),
        ("usb_ctsq", ctypes.c_uint8),
        ("_usb_pad", ctypes.c_uint8),
        # Callbacks
        ("icu_dma_cb", _RX_ICU_DMA_CB),
        ("cmt_start_cb", _RX_CMT_START_CB),
        ("sw_reset_cb", _RX_SW_RESET_CB),
        ("gpio_write_cb", _RX_GPIO_WRITE_CB),
    )


class _RxSlice(ctypes.Structure):
    _fields_ = (
        ("r", ctypes.c_uint32 * 16),
        ("pc", ctypes.c_uint32),
        ("psw", ctypes.c_uint32),
        ("isp", ctypes.c_uint32),
        ("usp", ctypes.c_uint32),
        ("intb", ctypes.c_uint32),
        ("bpsw", ctypes.c_uint32),
        ("bpc", ctypes.c_uint32),
        ("fintv", ctypes.c_uint32),
        ("fpsw", ctypes.c_uint32),
        ("acc", ctypes.c_uint64),
        ("steps", ctypes.c_uint64),
        ("last_pc", ctypes.c_uint32),
        ("remaining", ctypes.c_int32),
        ("waiting", ctypes.c_int32),
        ("reschedule_requested", ctypes.c_int32),
        ("trap_code", ctypes.c_int32),
        ("trap_pc", ctypes.c_uint32),
        ("trap_info", ctypes.c_uint32),
        ("code", ctypes.POINTER(ctypes.c_uint8)),
        ("code_len", ctypes.c_uint32),
        ("rom", ctypes.POINTER(ctypes.c_uint8)),
        ("rom_len", ctypes.c_uint32),
        ("ram_low", ctypes.POINTER(ctypes.c_uint8)),
        ("ram_low_size", ctypes.c_uint32),
        ("ram_high", ctypes.POINTER(ctypes.c_uint8)),
        ("ram_high_size", ctypes.c_uint32),
        ("ext_ram", ctypes.POINTER(ctypes.c_uint8)),
        ("ext_ram_size", ctypes.c_uint32),
        ("ext_flash", ctypes.POINTER(ctypes.c_uint8)),
        ("ext_flash_len", ctypes.c_uint32),
        ("nor_page", ctypes.c_uint32),
        ("batch_pcs", ctypes.POINTER(ctypes.c_uint32)),
        ("batch_count", ctypes.c_uint32),
        ("trace_pcs", ctypes.POINTER(ctypes.c_uint32)),
        ("trace_count", ctypes.c_uint32),
        ("hook_pcs", ctypes.POINTER(ctypes.c_uint32)),
        ("hook_count", ctypes.c_uint32),
        ("bp_pcs", ctypes.POINTER(ctypes.c_uint32)),
        ("bp_count", ctypes.c_uint32),
        ("compare_pcs", ctypes.POINTER(ctypes.c_uint32)),
        ("compare_count", ctypes.c_uint32),
        ("poll_fast_enabled", ctypes.c_uint8),
        ("_pad", ctypes.c_uint8 * 3),
        ("onchip", ctypes.POINTER(_RxOnchipState)),
        ("io_read", _RX_IO_READ_CB),
        ("io_write", _RX_IO_WRITE_CB),
        ("fetch_slow", _RX_FETCH_CB),
        ("trace_cb", _RX_TRACE_CB),
        ("hook_cb", _RX_HOOK_CB),
        ("batch_cb", _RX_BATCH_CB),
    )


class CpuBackend(NamedTuple):
    run_slice: Any
    run_until: Any
    description: str


def _bind_native(path: Path, status: str) -> CpuBackend:
    lib = ctypes.CDLL(str(path))
    run_slice = lib.rx_run_slice
    run_slice.argtypes = [ctypes.POINTER(_RxSlice)]
    run_slice.restype = ctypes.c_int
    run_until = lib.rx_run_until
    run_until.argtypes = [ctypes.POINTER(_RxSlice), ctypes.c_uint64]
    run_until.restype = ctypes.c_int
    return CpuBackend(run_slice, run_until, f"C ({path.name}, {status})")


def _load_backend(directory: Path) -> CpuBackend:
    if os.environ.get("ID52_EMU_NO_NATIVE", "").strip().lower() in ("1", "true", "yes"):
        return CpuBackend(None, None, "Python (ID52_EMU_NO_NATIVE)")
    library = directory / "_rxcpu.so"
    sources = [directory / name for name in ("_rxcpu.c", "_onchip.c")]
    try:
        inputs = [*sources, directory / "_onchip.h"]
        if library.is_file() and library.stat().st_mtime_ns >= max(p.stat().st_mtime_ns for p in inputs):
            return _bind_native(library, "复用已有库")

        compiler = shlex.split(os.environ.get("CC", "")) or ["cc"]
        with TemporaryDirectory(dir=directory, prefix=".rxcpu-") as tmp:
            output = Path(tmp) / library.name
            result = subprocess.run(
                [*compiler, "-O3", "-shared", "-fPIC", *sources, "-o", output, "-lm"],
                capture_output=True, text=True, errors="replace", timeout=60,
            )
            if result.returncode:
                detail = (result.stderr or result.stdout).strip().splitlines()
                reason = detail[0] if detail else f"exit {result.returncode}"
                return CpuBackend(None, None, f"Python (C 编译失败，{reason})")
            backend = _bind_native(output, "已重新编译")
            output.replace(library)
            return backend
    except (OSError, AttributeError, ValueError, subprocess.TimeoutExpired) as exc:
        return CpuBackend(None, None, f"Python (C 后端不可用，{exc})")


@cache
def cpu_backend() -> CpuBackend:
    return _load_backend(Path(__file__).resolve().parent)


class RxCpu:
    """Renesas RX CPU core with function-level hook support."""

    def __init__(
        self,
        mem: MemoryBus,
        hooks: HookManager | None = None,
        *,
        disabled_fast_paths: set[str] | frozenset[str] | None = None,
    ) -> None:
        self._backend = cpu_backend()
        self.mem = mem
        self.hooks = hooks or HookManager()
        self.pushm_trace: dict[int, Callable[[int, int, int], None]] = {}
        if disabled_fast_paths is None:
            env = os.environ.get("ID52_EMU_DISABLED_FAST_PATHS", "").strip().lower()
            if env:
                if env in ("1", "all", "true", "yes"):
                    disabled_fast_paths = frozenset(FAST_PATH_NAMES)
                else:
                    disabled_fast_paths = frozenset(
                        item.strip() for item in env.split(",") if item.strip()
                    )
            else:
                disabled_fast_paths = DEFAULT_DISABLED_FAST_PATHS
        unknown = set(disabled_fast_paths) - set(FAST_PATH_NAMES)
        if unknown:
            raise ValueError(f"Unknown fast path names: {sorted(unknown)}")
        self.disabled_fast_paths = set(disabled_fast_paths)
        self._nop_ends: dict[int, int] = {}
        self.mem.invalidate_code = self._invalidate_code
        self._wait_loop_pcs = self._find_rom_pattern(_STARTUP_WAIT_CODE)
        self._compare_loop_pcs = self._find_rom_pattern(_BYTE_COMPARE_CODE)
        self._display_pcs = self._find_rom_pattern(_DISPLAY_CODE)
        self._poll_pcs = self._find_poll_loops()
        self._batch_pcs = self._wait_loop_pcs | self._compare_loop_pcs | self._display_pcs | self._poll_pcs
        self.r = [0] * 16  # r[0] is SP (ISP or USP)
        self.pc = 0
        self.psw = 0
        self.isp = 0
        self.usp = 0
        self.intb = 0
        self.bpsw = 0
        self.bpc = 0
        self.fintv = 0
        self.fpsw = 0
        self.acc = 0
        self.waiting = False
        self.steps = 0
        self.breakpoints: set[int] = set()
        self.reschedule_requested: bool = False
        self._native_slice: _RxSlice | None = None
        self._native_slice_ptr: Any = None
        self._native_onchip: _RxOnchipState | None = None
        self._native_onchip_ptr: Any = None
        self._native_exc: BaseException | None = None
        self._native_bufs: dict[str, tuple[Any, Any, Any, int]] = {}
        self._n_code: Any = None
        self._n_rom: Any = None
        self._n_ram_low: Any = None
        self._n_ram_high: Any = None
        self._n_ext_ram: Any = None
        self._n_ext_flash: Any = None
        self._native_onchip_bound: bool = False
        self._native_system: Any = None
        self._native_icu: Any = None
        self._native_timers: Any = None
        self._native_tmr_cps: int = 1
        self._native_gpio_obj: Any = None
        self._native_gpio_write: Any = None
        self._native_subcpu: Any = None
        self._native_subcpu_rx_ref: Any = None
        self._native_subcpu_rx_buf: Any = None
        self._native_adc: Any = None
        self._native_sdhi: Any = None
        self._native_usb: Any = None
        self._native_compare_buf: Any = None
        self._native_compare_count: int = 0
        self._native_batch_buf: Any = None
        self._native_batch_count: int = 0
        self._native_trace_keys: tuple[int, ...] = ()
        self._native_trace_buf: Any = None
        self._native_hook_keys: tuple[int, ...] = ()
        self._native_hook_buf: Any = None
        self._native_bp_keys: tuple[int, ...] = ()
        self._native_bp_buf: Any = None
        self._native_cbs: tuple[Any, ...] = ()

    def request_reschedule(self) -> None:
        self.reschedule_requested = True
        sl = self._native_slice
        if sl is not None:
            sl.reschedule_requested = 1

    def trigger_interrupt(self, vector: int, ipl: int = 15) -> bool:
        """Deliver a maskable interrupt if PSW.I is set and IPL < ``ipl``."""
        if not (self.psw & PSW_I):
            return False
        cur_ipl = (self.psw >> 24) & 0xF
        if cur_ipl >= ipl:
            return False
        self.waiting = False
        old_psw = self.psw
        old_pc = self.pc
        # Switch to ISP (clear U, I, PM) and update IPL before pushing?
        # On RX, PSW and PC are pushed onto ISP (R0 becomes ISP if U was 1).
        if old_psw & PSW_U:
            self.usp = self.r[0]
            self.r[0] = self.isp
        self.psw = (old_psw & ~(PSW_I | PSW_U | PSW_PM | (0xF << 24))) | ((ipl & 0xF) << 24)
        self._push32(old_psw)
        self._push32(old_pc)
        self.pc = self.mem.read_u32(self.intb + (vector & 0xFF) * 4)
        return True

    # -- Flag helpers ---------------------------------------------------------

    def _set_zs(self, val: int) -> None:
        val &= 0xFFFFFFFF
        psw = self.psw & ~(PSW_Z | PSW_S)
        if val == 0:
            psw |= PSW_Z
        if val & 0x80000000:
            psw |= PSW_S
        self.psw = psw

    # Note: In RX condition codes:
    # 0: EQ(Z), 1: NE(!Z), 2: GEU(C), 3: LTU(!C), 4: GTU(C&!Z), 5: LEU(!C|Z),
    # 6: PZ(!S), 7: N(S), 8: GE(S==O), 9: LT(S!=O), A: GT(!Z&(S==O)), B: LE(Z|(S!=O)),
    # C: O(O), D: NO(!O), E: AL(True), F: never
    def _cond_rx(self, cc: int) -> bool:
        c = bool(self.psw & PSW_C)
        z = bool(self.psw & PSW_Z)
        s = bool(self.psw & PSW_S)
        o = bool(self.psw & PSW_O)
        cc &= 0xF
        if cc == 0x0:
            return z
        if cc == 0x1:
            return not z
        if cc == 0x2:
            return c
        if cc == 0x3:
            return not c
        if cc == 0x4:
            return c and not z
        if cc == 0x5:
            return (not c) or z
        if cc == 0x6:
            return not s
        if cc == 0x7:
            return s
        if cc == 0x8:
            return s == o
        if cc == 0x9:
            return s != o
        if cc == 0xA:
            return (not z) and (s == o)
        if cc == 0xB:
            return z or (s != o)
        if cc == 0xC:
            return o
        if cc == 0xD:
            return not o
        if cc == 0xE:
            return True
        return False

    def _add32(self, a: int, b: int, cin: int = 0) -> int:
        a &= 0xFFFFFFFF
        b &= 0xFFFFFFFF
        res_u = a + b + cin
        res = res_u & 0xFFFFFFFF
        psw = self.psw & ~(PSW_C | PSW_Z | PSW_S | PSW_O)
        if res_u > 0xFFFFFFFF:
            psw |= PSW_C
        if res == 0:
            psw |= PSW_Z
        if res & 0x80000000:
            psw |= PSW_S
        if ((a ^ res) & (b ^ res)) & 0x80000000:
            psw |= PSW_O
        self.psw = psw
        return res

    def _sub32(self, a: int, b: int, borrow: int = 0) -> int:
        # In RX: C=1 means NO borrow (a >= b + borrow)
        a &= 0xFFFFFFFF
        b &= 0xFFFFFFFF
        res_s = a - b - borrow
        res = res_s & 0xFFFFFFFF
        psw = self.psw & ~(PSW_C | PSW_Z | PSW_S | PSW_O)
        if res_s >= 0:
            psw |= PSW_C
        if res == 0:
            psw |= PSW_Z
        if res & 0x80000000:
            psw |= PSW_S
        if ((a ^ b) & (a ^ res)) & 0x80000000:
            psw |= PSW_O
        self.psw = psw
        return res

    def _shift32(self, kind: int, value: int, count: int) -> int:
        psw = self.psw & ~PSW_C
        if kind == 2:  # SHLL
            sval = value - 0x100000000 if (value & 0x80000000) else value
            wide = sval << count
            res = wide & 0xFFFFFFFF
            sres = res - 0x100000000 if (res & 0x80000000) else res
            psw &= ~PSW_O
            if wide != sres:
                psw |= PSW_O
            if count and ((wide >> 32) & 1):
                psw |= PSW_C
        else:
            if kind == 1:  # SHAR clears O, SHLR preserves it.
                value = value - 0x100000000 if (value & 0x80000000) else value
                psw &= ~PSW_O
            res = (value >> count) & 0xFFFFFFFF
            if count and ((value >> (count - 1)) & 1):
                psw |= PSW_C
        psw &= ~(PSW_Z | PSW_S)
        if res == 0:
            psw |= PSW_Z
        elif res & 0x80000000:
            psw |= PSW_S
        self.psw = psw
        return res

    # -- Fetch helpers --------------------------------------------------------

    def _f8(self, pc: int) -> int:
        mem = self.mem
        off = pc - mem.ROM_BASE
        if 0 <= off < mem.code_len:
            return mem.code[off]
        if 0 <= pc < mem.RAM_LOW_SIZE:
            return mem.ram_low[pc ^ 3]
        return mem.fetch_u8(pc)

    def _f_le16(self, pc: int) -> int:
        mem = self.mem
        off = pc - mem.ROM_BASE
        if 0 <= off and off + 2 <= mem.code_len:
            code = mem.code
            return code[off] | (code[off + 1] << 8)
        if 0 <= pc and pc + 2 <= mem.RAM_LOW_SIZE:
            ram = mem.ram_low
            return ram[pc ^ 3] | (ram[(pc + 1) ^ 3] << 8)
        return self._f8(pc) | (self._f8(pc + 1) << 8)

    def _f_le24(self, pc: int) -> int:
        mem = self.mem
        off = pc - mem.ROM_BASE
        if 0 <= off and off + 3 <= mem.code_len:
            code = mem.code
            return code[off] | (code[off + 1] << 8) | (code[off + 2] << 16)
        if 0 <= pc and pc + 3 <= mem.RAM_LOW_SIZE:
            ram = mem.ram_low
            return ram[pc ^ 3] | (ram[(pc + 1) ^ 3] << 8) | (ram[(pc + 2) ^ 3] << 16)
        return self._f8(pc) | (self._f8(pc + 1) << 8) | (self._f8(pc + 2) << 16)

    def _f_le32(self, pc: int) -> int:
        mem = self.mem
        off = pc - mem.ROM_BASE
        if 0 <= off and off + 4 <= mem.code_len:
            code = mem.code
            return (
                code[off]
                | (code[off + 1] << 8)
                | (code[off + 2] << 16)
                | (code[off + 3] << 24)
            )
        if 0 <= pc and pc + 4 <= mem.RAM_LOW_SIZE:
            ram = mem.ram_low
            return (
                ram[pc ^ 3]
                | (ram[(pc + 1) ^ 3] << 8)
                | (ram[(pc + 2) ^ 3] << 16)
                | (ram[(pc + 3) ^ 3] << 24)
            )
        return (
            self._f8(pc)
            | (self._f8(pc + 1) << 8)
            | (self._f8(pc + 2) << 16)
            | (self._f8(pc + 3) << 24)
        )

    def _f_imm(self, pc: int, li: int) -> tuple[int, int]:
        """Fetch immediate encoded by 2-bit ``li`` field (0=4B, 1=1B, 2=2B, 3=3B)."""
        if li == 0:
            return _s32(self._f_le32(pc)), 4
        if li == 1:
            return _s8(self._f8(pc)), 1
        if li == 2:
            return _s16(self._f_le16(pc)), 2
        return _s24(self._f_le24(pc)), 3

    def _f_uimm(self, pc: int, li: int) -> tuple[int, int]:
        if li == 0:
            return self._f_le32(pc), 4
        if li == 1:
            return self._f8(pc), 1
        if li == 2:
            return self._f_le16(pc), 2
        return self._f_le24(pc), 3

    def _ea_ld(self, pc: int, ld: int, reg: int, sz_bytes: int) -> tuple[int, int]:
        """Compute effective address for 2-bit ``ld`` (0=[R], 1=dsp8[R], 2=dsp16[R], 3=R)."""
        base = self.r[reg]
        if ld == 0:
            return base, 0
        if ld == 1:
            return (base + self._f8(pc) * sz_bytes) & 0xFFFFFFFF, 1
        if ld == 2:
            return (base + self._f_le16(pc) * sz_bytes) & 0xFFFFFFFF, 2
        raise RxTrap(f"Invalid ld=3 in memory EA at 0x{self.pc:08X}")

    def _read_sz(self, addr: int, sz: int, signed: bool = True) -> int:
        if sz == 0:  # .B
            v = self.mem.read_u8(addr)
            return _s8(v) & 0xFFFFFFFF if signed else v
        if sz == 1:  # .W
            v = self.mem.read_u16(addr)
            return _s16(v) & 0xFFFFFFFF if signed else v
        if sz == 2:  # .L
            return self.mem.read_u32(addr)
        raise RxTrap(f"Invalid sz={sz} at 0x{self.pc:08X}")

    def _write_sz(self, addr: int, sz: int, val: int) -> None:
        if sz == 0:
            self.mem.write_u8(addr, val)
        elif sz == 1:
            self.mem.write_u16(addr, val)
        elif sz == 2:
            self.mem.write_u32(addr, val)
        else:
            raise RxTrap(f"Invalid write sz={sz} at 0x{self.pc:08X}")

    def _push32(self, val: int) -> None:
        self.r[0] = (self.r[0] - 4) & 0xFFFFFFFF
        self.mem.write_u32(self.r[0], val)

    def _pop32(self) -> int:
        val = self.mem.read_u32(self.r[0])
        self.r[0] = (self.r[0] + 4) & 0xFFFFFFFF
        return val

    # -- Main execution loop --------------------------------------------------

    def _invalidate_code(self) -> None:
        self._nop_ends.clear()
        self._wait_loop_pcs.clear()
        self._compare_loop_pcs.clear()
        self._display_pcs.clear()
        self._poll_pcs.clear()
        self._batch_pcs.clear()
        self._native_batch_buf = None
        self._native_batch_count = 0
        self._native_compare_buf = None
        self._native_compare_count = 0

    def _bind_native_buf(self, key: str, obj: Any) -> tuple[Any, int]:
        if isinstance(obj, bytearray) and len(obj) > 0:
            n = len(obj)
            cached = self._native_bufs.get(key)
            if cached is not None and cached[0] is obj and cached[3] == n:
                return cached[2], n
            buf = (ctypes.c_uint8 * n).from_buffer(obj)
            ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))
            self._native_bufs[key] = (obj, buf, ptr, n)
            return ptr, n
        self._native_bufs.pop(key, None)
        return _NULL_U8_PTR, 0

    def _sync_system_to_native(self, oc: _RxOnchipState) -> None:
        sys_obj = self._native_system
        if sys_obj is None:
            oc.sys_enabled = 0
            return
        oc.sys_enabled = 1
        oc.sys_dirty = 0
        oc.sw_reset_pending = 0
        oc.sys_syscr0 = sys_obj.syscr0 & 0xFFFF
        oc.sys_syscr1 = sys_obj.syscr1 & 0xFFFF
        oc.sys_sbycr = sys_obj.sbycr & 0xFFFF
        oc.sys_sckcr2 = sys_obj.sckcr2 & 0xFFFF
        oc.sys_sckcr3 = sys_obj.sckcr3 & 0xFFFF
        oc.sys_pllcr = sys_obj.pllcr & 0xFFFF
        oc.sys_prcr = sys_obj.prcr & 0xFFFF
        oc.sys_mstpcra = sys_obj.mstpcra & 0xFFFFFFFF
        oc.sys_mstpcrb = sys_obj.mstpcrb & 0xFFFFFFFF
        oc.sys_mstpcrc = sys_obj.mstpcrc & 0xFFFFFFFF
        oc.sys_mstpcrd = sys_obj.mstpcrd & 0xFFFFFFFF
        oc.sys_sckcr = sys_obj.sckcr & 0xFFFFFFFF
        oc.sys_software_resets = sys_obj.software_resets & 0xFFFFFFFF
        oc.sys_pllcr2 = sys_obj.pllcr2 & 0xFF
        oc.sys_mosccr = sys_obj.mosccr & 0xFF
        oc.sys_sosccr = sys_obj.sosccr & 0xFF
        oc.sys_lococr = sys_obj.lococr & 0xFF
        oc.sys_ilococr = sys_obj.ilococr & 0xFF
        oc.sys_hococr = sys_obj.hococr & 0xFF
        oc.sys_moscwtcr = sys_obj.moscwtcr & 0xFF
        oc.sys_mofcr = sys_obj.mofcr & 0xFF
        oc.sys_hocopcr = sys_obj.hocopcr & 0xFF
        oc.sys_volsr = sys_obj.volsr & 0xFF
        oc.sys_rstsr2 = sys_obj.rstsr2 & 0xFF
        oc.sys_rstsr0 = sys_obj.rstsr0 & 0xFF
        oc.sys_rstsr1 = sys_obj.rstsr1 & 0xFF
        oc.sys_dpsbycr = sys_obj.dpsbycr & 0xFF
        oc.sys_rstsr0_lp = sys_obj.rstsr0_lp & 0xFF
        oc.sys_rstsr1_lp = sys_obj.rstsr1_lp & 0xFF

    def _flush_system_from_native(self, oc: _RxOnchipState) -> None:
        if not oc.sys_dirty:
            return
        sys_obj = self._native_system
        if sys_obj is None:
            oc.sys_dirty = 0
            return
        sys_obj.syscr0 = oc.sys_syscr0
        sys_obj.syscr1 = oc.sys_syscr1
        sys_obj.sbycr = oc.sys_sbycr
        sys_obj.sckcr2 = oc.sys_sckcr2
        sys_obj.sckcr3 = oc.sys_sckcr3
        sys_obj.pllcr = oc.sys_pllcr
        sys_obj.prcr = oc.sys_prcr
        sys_obj.mstpcra = oc.sys_mstpcra
        sys_obj.mstpcrb = oc.sys_mstpcrb
        sys_obj.mstpcrc = oc.sys_mstpcrc
        sys_obj.mstpcrd = oc.sys_mstpcrd
        sys_obj.sckcr = oc.sys_sckcr
        sys_obj.software_resets = oc.sys_software_resets
        sys_obj.pllcr2 = oc.sys_pllcr2
        sys_obj.mosccr = oc.sys_mosccr
        sys_obj.sosccr = oc.sys_sosccr
        sys_obj.lococr = oc.sys_lococr
        sys_obj.ilococr = oc.sys_ilococr
        sys_obj.hococr = oc.sys_hococr
        sys_obj.moscwtcr = oc.sys_moscwtcr
        sys_obj.mofcr = oc.sys_mofcr
        sys_obj.hocopcr = oc.sys_hocopcr
        sys_obj.volsr = oc.sys_volsr
        sys_obj.rstsr2 = oc.sys_rstsr2
        sys_obj.rstsr0 = oc.sys_rstsr0
        sys_obj.rstsr1 = oc.sys_rstsr1
        sys_obj.dpsbycr = oc.sys_dpsbycr
        sys_obj.rstsr0_lp = oc.sys_rstsr0_lp
        sys_obj.rstsr1_lp = oc.sys_rstsr1_lp
        oc.sys_dirty = 0

    def _sync_icu_to_native(self, oc: _RxOnchipState) -> None:
        icu = self._native_icu
        if icu is None:
            oc.icu_enabled = 0
            return
        oc.icu_enabled = 1
        oc.icu_dirty = 0
        dm = icu.dmrsr
        for i in range(8):
            oc.icu_dmrsr[i] = dm[i]
        ier_m = icu._ier_mask
        dm_m = icu._dmrsr_mask
        act_m = icu._active_mask
        for i in range(4):
            shift = i * 64
            oc.icu_ier_mask[i] = (ier_m >> shift) & 0xFFFFFFFFFFFFFFFF
            oc.icu_dmrsr_mask[i] = (dm_m >> shift) & 0xFFFFFFFFFFFFFFFF
            oc.icu_active_mask[i] = (act_m >> shift) & 0xFFFFFFFFFFFFFFFF
        oc.icu_route_gen = icu._route_gen & 0xFFFFFFFF

    def _flush_icu_from_native(self, oc: _RxOnchipState) -> None:
        if not oc.icu_dirty:
            return
        icu = self._native_icu
        if icu is None:
            oc.icu_dirty = 0
            return
        dm = icu.dmrsr
        for i in range(8):
            dm[i] = oc.icu_dmrsr[i]
        icu._ier_mask = (
            oc.icu_ier_mask[0]
            | (oc.icu_ier_mask[1] << 64)
            | (oc.icu_ier_mask[2] << 128)
            | (oc.icu_ier_mask[3] << 192)
        )
        icu._dmrsr_mask = (
            oc.icu_dmrsr_mask[0]
            | (oc.icu_dmrsr_mask[1] << 64)
            | (oc.icu_dmrsr_mask[2] << 128)
            | (oc.icu_dmrsr_mask[3] << 192)
        )
        icu._active_mask = (
            oc.icu_active_mask[0]
            | (oc.icu_active_mask[1] << 64)
            | (oc.icu_active_mask[2] << 128)
            | (oc.icu_active_mask[3] << 192)
        )
        icu._route_gen = oc.icu_route_gen
        delivered = icu.delivered
        c_del = oc.icu_delivered
        for v in range(256):
            d = c_del[v]
            if d:
                delivered[v] += d
                c_del[v] = 0
        oc.icu_dirty = 0

    def _sync_timers_to_native(self, oc: _RxOnchipState) -> None:
        timers = self._native_timers
        if timers is None or self._native_icu is None:
            oc.timers_enabled = 0
            return
        oc.timers_enabled = 1
        oc.timers_dirty = 0
        for i in range(4):
            src = timers._cmt[i]
            dst = oc.cmt[i]
            dst.cmcr = src.cmcr & 0xFFFF
            dst.cmcnt = src.cmcnt & 0xFFFF
            dst.cmcor = src.cmcor & 0xFFFF
            dst.running = 1 if src.running else 0
            dst.vector = src.vector & 0xFF
            dst.rem = src.rem & 0xFFFFFFFF
        for i in range(6):
            src = timers._tpu[i]
            dst = oc.tpu[i]
            dst.tcr = src.tcr & 0xFF
            dst.tmdr = src.tmdr & 0xFF
            dst.tior = src.tior & 0xFF
            dst.tiorl = src.tiorl & 0xFF
            dst.tier = src.tier & 0xFF
            dst.tsr = src.tsr & 0xFF
            dst.running = 1 if src.running else 0
            dst.has_cd = 1 if src.has_cd else 0
            dst.vec_a = src._vec_a & 0xFF
            dst.vec_b = src._vec_b & 0xFF
            dst.tcnt = src.tcnt & 0xFFFF
            dst.tgra = src.tgra & 0xFFFF
            dst.tgrb = src.tgrb & 0xFFFF
            dst.tgrc = src.tgrc & 0xFFFF
            dst.tgrd = src.tgrd & 0xFFFF
            dst.rem = src.rem & 0xFFFFFFFF
        cmtw = timers._cmtw
        cdst = oc.cmtw
        cdst.cmwstr = cmtw.cmwstr & 0xFFFF
        cdst.cmwcr = cmtw.cmwcr & 0xFFFF
        cdst.cmwior = cmtw.cmwior & 0xFFFF
        cdst.active = 1 if (cmtw.cmwstr & 1) else 0
        cdst.cmwcnt = cmtw.cmwcnt & 0xFFFFFFFF
        cdst.cmwcor = cmtw.cmwcor & 0xFFFFFFFF
        cdst.cmwicr0 = cmtw.cmwicr0 & 0xFFFFFFFF
        cdst.cmwicr1 = cmtw.cmwicr1 & 0xFFFFFFFF
        cdst.cmwocr0 = cmtw.cmwocr0 & 0xFFFFFFFF
        cdst.cmwocr1 = cmtw.cmwocr1 & 0xFFFFFFFF
        cdst.rem = cmtw.rem & 0xFFFFFFFF
        oc.tmr_rem = timers._tmr.rem & 0xFFFFFFFF
        oc.tmr_cps = self._native_tmr_cps
        oc.tpu_tstr = timers._tstr & 0xFF
        oc.tpu_tsyr = timers._tsyr & 0xFF
        oc.tmr_active = 1 if timers._tmr.running() else 0
        oc.deadline_valid = 0
        oc.sched_deadline_valid = 0
        oc.timers_last_steps = timers._last_steps
        oc.slice_limit = timers._slice_limit

    def _flush_timers_from_native(self, oc: _RxOnchipState) -> None:
        timers = self._native_timers
        if timers is None:
            oc.timers_dirty = 0
            return
        if not oc.timers_dirty and oc.timers_last_steps == timers._last_steps:
            return
        for i in range(4):
            src = oc.cmt[i]
            dst = timers._cmt[i]
            dst.cmcr = src.cmcr
            dst.cmcnt = src.cmcnt
            dst.cmcor = src.cmcor
            dst.running = bool(src.running)
            dst.rem = src.rem
        for i in range(6):
            src = oc.tpu[i]
            dst = timers._tpu[i]
            dst.tcr = src.tcr
            dst.tmdr = src.tmdr
            dst.tior = src.tior
            dst.tiorl = src.tiorl
            dst.tier = src.tier
            dst.tsr = src.tsr
            dst.running = bool(src.running)
            dst.tcnt = src.tcnt
            dst.tgra = src.tgra
            dst.tgrb = src.tgrb
            dst.tgrc = src.tgrc
            dst.tgrd = src.tgrd
            dst.rem = src.rem
        csrc = oc.cmtw
        cmtw = timers._cmtw
        cmtw.cmwstr = csrc.cmwstr
        cmtw.cmwcr = csrc.cmwcr
        cmtw.cmwior = csrc.cmwior
        cmtw.cmwcnt = csrc.cmwcnt
        cmtw.cmwcor = csrc.cmwcor
        cmtw.cmwicr0 = csrc.cmwicr0
        cmtw.cmwicr1 = csrc.cmwicr1
        cmtw.cmwocr0 = csrc.cmwocr0
        cmtw.cmwocr1 = csrc.cmwocr1
        cmtw.rem = csrc.rem
        timers._tmr.rem = oc.tmr_rem
        timers._tstr = oc.tpu_tstr
        timers._tsyr = oc.tpu_tsyr
        timers._last_steps = oc.timers_last_steps
        timers.rebuild_caches()
        oc.timers_dirty = 0

    def _sync_subcpu_to_native(self, oc: _RxOnchipState) -> None:
        sub = self._native_subcpu
        if sub is None:
            oc.subcpu_enabled = 0
            return
        oc.subcpu_enabled = 1
        oc.subcpu_dirty = 0
        oc.subcpu_tx_active = 1 if sub._tx_active else 0
        oc.subcpu_ack_level = 1 if sub._ack_level else 0
        oc.subcpu_tx_bit_idx = sub._tx_bit_idx
        oc.subcpu_tx_cur_byte = sub._tx_cur_byte
        oc.subcpu_tx_len = 0
        oc.subcpu_rx_active = 1 if sub._rx_active else 0
        oc.subcpu_rx_byte_idx = sub._rx_byte_idx
        oc.subcpu_rx_bit_idx = sub._rx_bit_idx
        oc.subcpu_miso_level = 1 if sub._miso_level else 0
        rx_frame = sub._rx_cur_frame
        rx_len = len(rx_frame) if sub._rx_active else 0
        oc.subcpu_rx_len = rx_len
        if rx_len > 0:
            if rx_frame is not self._native_subcpu_rx_ref:
                buf = (ctypes.c_uint8 * rx_len).from_buffer_copy(rx_frame)
                self._native_subcpu_rx_ref = rx_frame
                self._native_subcpu_rx_buf = buf
                oc.subcpu_rx_buf = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))
        else:
            oc.subcpu_rx_buf = _NULL_U8_PTR

    def _flush_subcpu_from_native(self, oc: _RxOnchipState) -> None:
        if not oc.subcpu_dirty:
            return
        sub = self._native_subcpu
        if sub is None:
            oc.subcpu_dirty = 0
            return
        sub._tx_bit_idx = oc.subcpu_tx_bit_idx
        sub._tx_cur_byte = oc.subcpu_tx_cur_byte
        tx_len = oc.subcpu_tx_len
        if tx_len > 0:
            sub._tx_frame.extend(bytes(oc.subcpu_tx_buf[:tx_len]))
            oc.subcpu_tx_len = 0
        sub._rx_byte_idx = oc.subcpu_rx_byte_idx
        sub._rx_bit_idx = oc.subcpu_rx_bit_idx
        sub._miso_level = oc.subcpu_miso_level
        oc.subcpu_dirty = 0

    def _sync_adc_to_native(self, oc: _RxOnchipState) -> None:
        adc = self._native_adc
        if adc is None:
            oc.adc_enabled = 0
            return
        oc.adc_enabled = 1
        oc.adc_dirty = 0
        oc.adc_conversions = 0
        oc.adc_unit_conversions[0] = 0
        oc.adc_unit_conversions[1] = 0
        overrides = adc.overrides
        for u in (0, 1):
            src = adc._channels[u]
            dst = oc.adc_channels[u]
            for ch in range(21):
                dst[ch] = overrides.get((u, ch), src[ch]) & 0x0FFF

    def _flush_adc_from_native(self, oc: _RxOnchipState) -> None:
        if not oc.adc_dirty:
            return
        adc = self._native_adc
        if adc is not None:
            adc.conversions += oc.adc_conversions
            adc.unit_conversions[0] += oc.adc_unit_conversions[0]
            adc.unit_conversions[1] += oc.adc_unit_conversions[1]
        oc.adc_conversions = 0
        oc.adc_unit_conversions[0] = 0
        oc.adc_unit_conversions[1] = 0
        oc.adc_dirty = 0

    def _sync_sdhi_to_native(self, oc: _RxOnchipState) -> None:
        sdhi = self._native_sdhi
        if sdhi is None or sdhi.trace is not None:
            oc.sdhi_enabled = 0
            return
        oc.sdhi_enabled = 1
        oc.sdhi_dirty = 0
        oc.sdhi_info1 = sdhi.info1 & 0xFFFFFFFF
        oc.sdhi_info2 = sdhi.info2 & 0xFFFFFFFF
        oc.sdhi_argument = sdhi.argument & 0xFFFFFFFF
        for i in range(4):
            oc.sdhi_rsp[i] = sdhi.rsp[i] & 0xFFFFFFFF
        oc.sdhi_card_present = 1 if (sdhi.card is not None and sdhi.inserted) else 0

    def _flush_sdhi_from_native(self, oc: _RxOnchipState) -> None:
        if not oc.sdhi_dirty:
            return
        sdhi = self._native_sdhi
        if sdhi is not None:
            sdhi.info1 = oc.sdhi_info1
            sdhi.info2 = oc.sdhi_info2
            sdhi.argument = oc.sdhi_argument
            for i in range(4):
                sdhi.rsp[i] = oc.sdhi_rsp[i]
        oc.sdhi_dirty = 0

    def _sync_usb_to_native(self, oc: _RxOnchipState) -> None:
        usb = self._native_usb
        if usb is None:
            oc.usb_enabled = 0
            return
        oc.usb_enabled = 1
        oc.usb_syscfg = usb._syscfg & 0xFFFF
        oc.usb_buswait = usb._buswait & 0xFFFF
        oc.usb_dvstctr0 = usb._dvstctr0 & 0xFFFF
        oc.usb_testmode = usb._testmode & 0xFFFF
        oc.usb_intenb0 = usb._intenb0 & 0xFFFF
        oc.usb_brdyenb = usb._brdyenb & 0xFFFF
        oc.usb_nrdyenb = usb._nrdyenb & 0xFFFF
        oc.usb_bempenb = usb._bempenb & 0xFFFF
        oc.usb_sofcfg = usb._sofcfg & 0xFFFF
        oc.usb_physet = usb._physet & 0xFFFF
        oc.usb_suspmode = usb._suspmode & 0xFFFF
        oc.usb_intsts0_latched = usb._intsts0_latched & 0xFFFF
        oc.usb_brdysts = usb._brdysts & 0xFFFF
        oc.usb_nrdysts = usb._nrdysts & 0xFFFF
        oc.usb_bempsts = usb._bempsts & 0xFFFF
        oc.usb_frmnum = usb._frmnum & 0xFFFF
        oc.usb_ufrmnum = usb._ufrmnum & 0xFFFF
        oc.usb_usbaddr = usb._usbaddr & 0xFFFF
        oc.usb_usbreq = usb._usbreq & 0xFFFF
        oc.usb_usbval = usb._usbval & 0xFFFF
        oc.usb_usbindx = usb._usbindx & 0xFFFF
        oc.usb_usbleng = usb._usbleng & 0xFFFF
        oc.usb_vbus_connected = 1 if usb._vbus_connected else 0
        oc.usb_dvsq = usb._dvsq & 0xFF
        oc.usb_ctsq = usb._ctsq & 0xFF

    def _sync_onchip_to_native(self, oc: _RxOnchipState) -> None:
        self._sync_system_to_native(oc)
        self._sync_icu_to_native(oc)
        self._sync_timers_to_native(oc)
        oc.gpio_enabled = 1 if self._native_gpio_obj is not None else 0
        self._sync_subcpu_to_native(oc)
        self._sync_adc_to_native(oc)
        self._sync_sdhi_to_native(oc)
        self._sync_usb_to_native(oc)

    def _flush_onchip_from_native(self, oc: _RxOnchipState) -> None:
        self._flush_system_from_native(oc)
        self._flush_icu_from_native(oc)
        self._flush_timers_from_native(oc)
        self._flush_subcpu_from_native(oc)
        self._flush_adc_from_native(oc)
        self._flush_sdhi_from_native(oc)

    def _sync_to_native(self, sl: _RxSlice) -> None:
        sl.r[:] = self.r
        sl.pc = self.pc & 0xFFFFFFFF
        sl.psw = self.psw & 0xFFFFFFFF
        sl.isp = self.isp & 0xFFFFFFFF
        sl.usp = self.usp & 0xFFFFFFFF
        sl.intb = self.intb & 0xFFFFFFFF
        sl.bpsw = self.bpsw & 0xFFFFFFFF
        sl.bpc = self.bpc & 0xFFFFFFFF
        sl.fintv = self.fintv & 0xFFFFFFFF
        sl.fpsw = self.fpsw & 0xFFFFFFFF
        sl.acc = self.acc & 0xFFFFFFFFFFFFFFFF
        sl.steps = self.steps
        sl.waiting = 1 if self.waiting else 0
        sl.reschedule_requested = 1 if self.reschedule_requested else 0
        oc = self._native_onchip
        if oc is not None and self._native_onchip_bound:
            self._sync_onchip_to_native(oc)

    def _sync_from_native(self, sl: _RxSlice) -> None:
        oc = self._native_onchip
        if oc is not None and self._native_onchip_bound:
            self._flush_onchip_from_native(oc)
        self.r[:] = sl.r
        self.pc = sl.pc
        self.psw = sl.psw
        self.isp = sl.isp
        self.usp = sl.usp
        self.intb = sl.intb
        self.bpsw = sl.bpsw
        self.bpc = sl.bpc
        self.fintv = sl.fintv
        self.fpsw = sl.fpsw
        self.acc = sl.acc
        self.steps = sl.steps
        self.waiting = bool(sl.waiting)
        self.reschedule_requested = bool(sl.reschedule_requested)
        self.mem.current_pc = sl.last_pc

    def _bind_onchip_peripherals(self, oc: _RxOnchipState) -> None:
        mem = self.mem
        # SYSTEM
        self._native_system = None
        sys_entry = mem._register_at.get(0x00080006)
        binding = sys_entry[0] if sys_entry is not None else None
        sys_obj = getattr(getattr(binding, "set", None), "__self__", None) if binding is not None else None
        if sys_obj is not None and hasattr(sys_obj, "syscr0") and hasattr(sys_obj, "dpsier"):
            oc.sys_dpsier, _ = self._bind_native_buf("sys_dpsier", sys_obj.dpsier)
            oc.sys_dpsifr, _ = self._bind_native_buf("sys_dpsifr", sys_obj.dpsifr)
            oc.sys_dpsiegr, _ = self._bind_native_buf("sys_dpsiegr", sys_obj.dpsiegr)
            self._native_system = sys_obj

        # ICU
        self._native_icu = None
        region = mem._region_at(0x00087000)
        icu = getattr(region.read, "__self__", None) if region is not None and region.name == "icu.ir" else None
        if icu is not None and hasattr(icu, "ir") and hasattr(icu, "ier") and hasattr(icu, "ipr"):
            oc.icu_ir, _ = self._bind_native_buf("icu_ir", icu.ir)
            oc.icu_ier, _ = self._bind_native_buf("icu_ier", icu.ier)
            oc.icu_ipr, _ = self._bind_native_buf("icu_ipr", icu.ipr)
            oc.icu_dmrsr_raw, _ = self._bind_native_buf("icu_dmrsr_raw", icu._dmrsr_raw)
            oc.icu_irqcr, _ = self._bind_native_buf("icu_irqcr", icu.irqcr)
            oc.icu_irqflte, _ = self._bind_native_buf("icu_irqflte", icu.irqflte)
            oc.icu_irqfltc, _ = self._bind_native_buf("icu_irqfltc", icu.irqfltc)
            self._native_icu = icu

        # Timers
        self._native_timers = None
        timers = getattr(getattr(icu, "before_ir_read", None), "__self__", None) if icu is not None else None
        if timers is None:
            t_reg = mem._region_at(0x00088200)
            closure = getattr(t_reg.read, "__closure__", None) if t_reg is not None else None
            if closure:
                for cell in closure:
                    val = cell.cell_contents
                    if hasattr(val, "_cmt") and hasattr(val, "_tpu") and hasattr(val, "_tmr") and hasattr(val, "_cmtw"):
                        timers = val
                        break
        if timers is not None and hasattr(timers, "_tmr"):
            oc.tmr_regs, _ = self._bind_native_buf("tmr_regs", timers._tmr.regs)
            self._native_timers = timers
            from emu.hardware.onchip import timers as _timers_mod
            self._native_tmr_cps = _timers_mod.CYCLES_PER_STEP

        # GPIO + Sub-CPU
        self._native_gpio_obj = None
        self._native_gpio_write = None
        self._native_subcpu = None
        g_reg = mem._region_at(0x0008C000)
        gpio = getattr(g_reg.write, "__self__", None) if g_reg is not None and g_reg.name == "gpio" else None
        if gpio is not None and hasattr(gpio, "_write_byte") and hasattr(gpio, "_watched_mask"):
            oc.gpio_pdr, _ = self._bind_native_buf("gpio_pdr", gpio.pdr)
            oc.gpio_podr, _ = self._bind_native_buf("gpio_podr", gpio.podr)
            oc.gpio_pmr, _ = self._bind_native_buf("gpio_pmr", gpio.pmr)
            oc.gpio_odr, _ = self._bind_native_buf("gpio_odr", gpio.odr)
            oc.gpio_pcr, _ = self._bind_native_buf("gpio_pcr", gpio.pcr)
            oc.gpio_dscr, _ = self._bind_native_buf("gpio_dscr", gpio.dscr)
            oc.gpio_ext_mask, _ = self._bind_native_buf("gpio_ext_mask", gpio.ext_mask)
            oc.gpio_ext_drive, _ = self._bind_native_buf("gpio_ext_drive", gpio.ext_drive)
            oc.gpio_default_pull, _ = self._bind_native_buf("gpio_default_pull", gpio.default_pull)
            oc.gpio_od_mask, _ = self._bind_native_buf("gpio_od_mask", gpio._od_mask)
            oc.gpio_watched_mask, _ = self._bind_native_buf("gpio_watched_mask", gpio._watched_mask)
            self._native_gpio_obj = gpio
            self._native_gpio_write = gpio._write_byte
            watchers = getattr(gpio, "_watchers", None)
            if isinstance(watchers, dict):
                for cb in watchers.get((6, 4), ()):
                    owner = getattr(cb, "__self__", None)
                    if (
                        owner is not None
                        and hasattr(owner, "_tx_active")
                        and hasattr(owner, "_rx_active")
                        and hasattr(owner, "_tx_frame")
                        and hasattr(owner, "_rx_cur_frame")
                    ):
                        self._native_subcpu = owner
                        break

        # S12AD
        self._native_adc = None
        a_reg = mem._region_at(0x00089000)
        if a_reg is not None and a_reg.name == "s12ad0":
            closure = getattr(a_reg.read, "__closure__", None)
            if closure:
                for cell in closure:
                    val = cell.cell_contents
                    if hasattr(val, "_regs") and hasattr(val, "_channels"):
                        oc.adc_regs[0], _ = self._bind_native_buf("adc_regs_0", val._regs[0])
                        oc.adc_regs[1], _ = self._bind_native_buf("adc_regs_1", val._regs[1])
                        self._native_adc = val
                        break

        # SDHI
        self._native_sdhi = None
        s_entry = mem._register_at.get(0x0008AC38)
        s_bind = s_entry[0] if s_entry is not None else None
        if s_bind is not None:
            closure = getattr(s_bind.get, "__closure__", None)
            if closure:
                for cell in closure:
                    val = cell.cell_contents
                    if hasattr(val, "read_info1") and hasattr(val, "rsp"):
                        self._native_sdhi = val
                        break

        # USBa
        self._native_usb = None
        u_reg = mem._region_at(0x000D0400)
        usb = getattr(u_reg.read, "__self__", None) if u_reg is not None and u_reg.name == "usba" else None
        if usb is not None and hasattr(usb, "_syscfg") and hasattr(usb, "_vbus_connected"):
            self._native_usb = usb

        self._native_onchip_bound = True

    def _unbind_onchip_peripherals(self, oc: _RxOnchipState) -> None:
        self._native_system = None
        self._native_icu = None
        self._native_timers = None
        self._native_gpio_obj = None
        self._native_gpio_write = None
        self._native_subcpu = None
        self._native_adc = None
        self._native_sdhi = None
        self._native_usb = None
        self._native_onchip_bound = False
        oc.sys_enabled = 0
        oc.icu_enabled = 0
        oc.timers_enabled = 0
        oc.gpio_enabled = 0
        oc.adc_enabled = 0
        oc.sdhi_enabled = 0
        oc.usb_enabled = 0
        oc.subcpu_enabled = 0

    def _init_native_callbacks(self, sl: _RxSlice, oc: _RxOnchipState) -> None:
        mem = self.mem

        def _io_read(addr: int, size: int, cur_pc: int) -> int:
            self.pc = cur_pc
            self.steps = sl.steps
            mem.current_pc = cur_pc
            is_sdhi = 0x0008AC00 <= addr < 0x0008AE00
            is_gpio = 0x0008C000 <= addr < 0x0008C100
            is_sys = (0x00080000 <= addr < 0x00080400) or (0x0008C280 <= addr < 0x0008C296)
            is_tmr = (
                (0x00087000 <= addr < 0x00088300)
                or (0x00094280 <= addr < 0x000942B0)
            )
            if is_sdhi and oc.sdhi_dirty:
                self._flush_sdhi_from_native(oc)
            if is_gpio and oc.subcpu_dirty:
                self._flush_subcpu_from_native(oc)
            if is_sys and oc.sys_dirty:
                self._flush_system_from_native(oc)
            if oc.icu_dirty:
                self._flush_icu_from_native(oc)
            if is_tmr:
                self._flush_timers_from_native(oc)
            icu = self._native_icu
            icu_gen_before = icu._route_gen if icu is not None else 0
            try:
                if (
                    0x00080000 <= addr < 0x00100000
                    and not mem.diagnostics_enabled
                    and "read_u8" not in mem.__dict__
                    and "read_u16" not in mem.__dict__
                    and "read_u32" not in mem.__dict__
                ):
                    val = mem._read_mmio(addr, size)
                elif size == 1:
                    val = mem.read_u8(addr)
                elif size == 2:
                    val = mem.read_u16(addr)
                else:
                    val = mem.read_u32(addr)
                if is_sdhi and self._native_sdhi is not None:
                    self._sync_sdhi_to_native(oc)
                if is_sys and self._native_system is not None:
                    self._sync_system_to_native(oc)
                if is_tmr:
                    if icu is not None:
                        self._sync_icu_to_native(oc)
                    if self._native_timers is not None:
                        self._sync_timers_to_native(oc)
                elif icu is not None and icu._route_gen != icu_gen_before:
                    self._sync_icu_to_native(oc)
                if self.reschedule_requested:
                    sl.reschedule_requested = 1
                return val & 0xFFFFFFFF
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5
                return 0

        def _io_write(addr: int, size: int, val: int, cur_pc: int) -> None:
            self.pc = cur_pc
            self.steps = sl.steps
            mem.current_pc = cur_pc
            is_sdhi = 0x0008AC00 <= addr < 0x0008AE00
            is_usb = 0x000D0400 <= addr < 0x000D0510
            is_gpio = 0x0008C000 <= addr < 0x0008C100
            is_sys = (0x00080000 <= addr < 0x00080400) or (0x0008C280 <= addr < 0x0008C296)
            is_tmr = (
                (0x00087000 <= addr < 0x00088300)
                or (0x00094280 <= addr < 0x000942B0)
            )
            if is_sdhi and oc.sdhi_dirty:
                self._flush_sdhi_from_native(oc)
            if is_gpio and oc.subcpu_dirty:
                self._flush_subcpu_from_native(oc)
            if is_sys and oc.sys_dirty:
                self._flush_system_from_native(oc)
            if oc.icu_dirty:
                self._flush_icu_from_native(oc)
            if is_tmr:
                self._flush_timers_from_native(oc)
            icu = self._native_icu
            icu_gen_before = icu._route_gen if icu is not None else 0
            try:
                if (
                    0x00080000 <= addr < 0x00100000
                    and not mem.diagnostics_enabled
                    and "write_u8" not in mem.__dict__
                    and "write_u16" not in mem.__dict__
                    and "write_u32" not in mem.__dict__
                ):
                    mem._write_mmio(addr, size, val & ((1 << (size * 8)) - 1))
                elif size == 1:
                    mem.write_u8(addr, val)
                elif size == 2:
                    mem.write_u16(addr, val)
                else:
                    mem.write_u32(addr, val)
                if is_sdhi and self._native_sdhi is not None:
                    self._sync_sdhi_to_native(oc)
                if is_usb and self._native_usb is not None:
                    self._sync_usb_to_native(oc)
                if is_gpio and self._native_subcpu is not None:
                    self._sync_subcpu_to_native(oc)
                if is_sys and self._native_system is not None:
                    self._sync_system_to_native(oc)
                if is_tmr:
                    if icu is not None:
                        self._sync_icu_to_native(oc)
                    if self._native_timers is not None:
                        self._sync_timers_to_native(oc)
                elif icu is not None and icu._route_gen != icu_gen_before:
                    self._sync_icu_to_native(oc)
                sl.nor_page = mem.nor_page
                if self.reschedule_requested:
                    sl.reschedule_requested = 1
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5

        def _fetch_slow(addr: int, cur_pc: int) -> int:
            self.pc = cur_pc
            self.steps = sl.steps
            mem.current_pc = cur_pc
            try:
                val = mem.fetch_u8(addr)
                if self.reschedule_requested:
                    sl.reschedule_requested = 1
                return val & 0xFF
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5
                return 0

        def _trace_cb(pc: int, r0: int, r1: int, r2: int) -> None:
            fn = self.pushm_trace.get(pc)
            if fn is not None:
                try:
                    fn(r0, r1, r2)
                except BaseException as exc:
                    self._native_exc = exc
                    sl.trap_code = 5

        def _hook_cb(pc: int) -> int:
            self._sync_from_native(sl)
            mem.current_pc = pc
            try:
                handled = self.hooks.dispatch(pc, self, mem)
                mem.access_origin = "cpu"
                self._sync_to_native(sl)
                sl.last_pc = mem.current_pc
                return 1 if handled else 0
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5
                return 0

        def _batch_cb(pc: int, remaining: int) -> int:
            self._sync_from_native(sl)
            mem.current_pc = pc
            disabled = self.disabled_fast_paths
            skipped = 0
            try:
                if pc in self._display_pcs and remaining >= 12 and "display_blit" not in disabled:
                    skipped = self._batch_display_blit(pc, remaining)
                elif pc in self._poll_pcs and remaining >= 2 and "poll" not in disabled:
                    skipped = self._batch_poll(pc, remaining)
                elif pc in self._wait_loop_pcs and remaining >= 3 and "startup_wait" not in disabled:
                    skipped = self._batch_startup_wait(pc, remaining)
                elif pc in self._compare_loop_pcs and remaining >= 7 and "byte_compare" not in disabled:
                    skipped = self._batch_byte_compare(pc, remaining)
                self._sync_to_native(sl)
                sl.last_pc = mem.current_pc
                return skipped
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5
                return 0

        def _icu_dma_cb(vec: int) -> int:
            icu = self._native_icu
            if icu is None:
                return 0
            try:
                for ch in range(8):
                    if oc.icu_dmrsr[ch] == vec:
                        fn = icu._dma_handlers.get(ch)
                        if fn is not None:
                            fn()
                            if self.reschedule_requested:
                                sl.reschedule_requested = 1
                            return 1
                return 0
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5
                return 0

        def _cmt_start_cb(ch: int, running: int) -> None:
            timers = self._native_timers
            if timers is None:
                return
            try:
                for cb in timers._cmt_start_cbs.get(ch, ()):
                    cb(bool(running))
                if self.reschedule_requested:
                    sl.reschedule_requested = 1
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5

        def _sw_reset_cb() -> None:
            sys_obj = self._native_system
            if sys_obj is None:
                return
            try:
                sys_obj.software_resets = oc.sys_software_resets
                if sys_obj._on_software_reset is not None:
                    sys_obj._on_software_reset()
                if self.reschedule_requested:
                    sl.reschedule_requested = 1
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5

        def _gpio_write(offset: int, val: int, cur_pc: int) -> None:
            self.pc = cur_pc
            self.steps = sl.steps
            mem.current_pc = cur_pc
            if oc.subcpu_dirty:
                self._flush_subcpu_from_native(oc)
            try:
                fn = self._native_gpio_write
                if fn is not None:
                    fn(offset, val)
                else:
                    mem.write_u8(0x0008C000 + offset, val)
                if self._native_subcpu is not None and (
                    offset in (0x06, 0x26, 0xC6) or (0x80 <= offset < 0xC0)
                ):
                    self._sync_subcpu_to_native(oc)
                sl.nor_page = mem.nor_page
                if self.reschedule_requested:
                    sl.reschedule_requested = 1
            except BaseException as exc:
                self._native_exc = exc
                sl.trap_code = 5

        cb_r = _RX_IO_READ_CB(_io_read)
        cb_w = _RX_IO_WRITE_CB(_io_write)
        cb_f = _RX_FETCH_CB(_fetch_slow)
        cb_t = _RX_TRACE_CB(_trace_cb)
        cb_h = _RX_HOOK_CB(_hook_cb)
        cb_b = _RX_BATCH_CB(_batch_cb)
        cb_dma = _RX_ICU_DMA_CB(_icu_dma_cb)
        cb_cmt = _RX_CMT_START_CB(_cmt_start_cb)
        cb_rst = _RX_SW_RESET_CB(_sw_reset_cb)
        cb_g = _RX_GPIO_WRITE_CB(_gpio_write)
        self._native_cbs = (cb_r, cb_w, cb_f, cb_t, cb_h, cb_b, cb_dma, cb_cmt, cb_rst, cb_g)
        sl.io_read = cb_r
        sl.io_write = cb_w
        sl.fetch_slow = cb_f
        sl.trace_cb = cb_t
        sl.hook_cb = cb_h
        sl.batch_cb = cb_b
        oc.icu_dma_cb = cb_dma
        oc.cmt_start_cb = cb_cmt
        oc.sw_reset_cb = cb_rst
        oc.gpio_write_cb = cb_g

    def _get_native_slice(self) -> _RxSlice | None:
        if self._backend.run_slice is None:
            return None
        mem = self.mem
        if not isinstance(mem.code, bytearray) or not isinstance(mem.ram_low, bytearray):
            return None
        sl = self._native_slice
        oc = self._native_onchip
        if sl is None or oc is None:
            sl = _RxSlice()
            oc = _RxOnchipState()
            self._native_slice = sl
            self._native_slice_ptr = ctypes.byref(sl)
            self._native_onchip = oc
            self._native_onchip_ptr = ctypes.pointer(oc)
            sl.onchip = self._native_onchip_ptr
            self._init_native_callbacks(sl, oc)
            self._native_onchip_bound = False
        if (
            mem.code is not self._n_code
            or mem.ram_low is not self._n_ram_low
            or mem.ext_ram is not self._n_ext_ram
            or mem.ext_flash is not self._n_ext_flash
            or mem.rom is not self._n_rom
            or mem.ram_high is not self._n_ram_high
            or sl.code_len != len(mem.code)
            or sl.ram_low_size != len(mem.ram_low)
        ):
            ptr_c, len_c = self._bind_native_buf("code", mem.code)
            sl.code = ptr_c
            sl.code_len = len_c
            ptr_rom, len_rom = self._bind_native_buf("rom", mem.rom)
            sl.rom = ptr_rom
            sl.rom_len = len_rom
            ptr_rl, len_rl = self._bind_native_buf("ram_low", mem.ram_low)
            sl.ram_low = ptr_rl
            sl.ram_low_size = len_rl
            ptr_rh, len_rh = self._bind_native_buf("ram_high", mem.ram_high)
            sl.ram_high = ptr_rh
            sl.ram_high_size = len_rh
            ptr_er, len_er = self._bind_native_buf("ext_ram", mem.ext_ram)
            sl.ext_ram = ptr_er
            sl.ext_ram_size = len_er
            ptr_ef, len_ef = self._bind_native_buf("ext_flash", mem.ext_flash)
            sl.ext_flash = ptr_ef
            sl.ext_flash_len = len_ef
            self._n_code = mem.code
            self._n_rom = mem.rom
            self._n_ram_low = mem.ram_low
            self._n_ram_high = mem.ram_high
            self._n_ext_ram = mem.ext_ram
            self._n_ext_flash = mem.ext_flash
        sl.nor_page = mem.nor_page
        allow_fast_mmio = (
            not mem.diagnostics_enabled
            and "read_u8" not in mem.__dict__
            and "write_u8" not in mem.__dict__
            and "read_u16" not in mem.__dict__
            and "write_u16" not in mem.__dict__
            and "read_u32" not in mem.__dict__
            and "write_u32" not in mem.__dict__
        )
        if allow_fast_mmio:
            if not self._native_onchip_bound:
                self._bind_onchip_peripherals(oc)
        elif self._native_onchip_bound:
            self._unbind_onchip_peripherals(oc)
        sl.poll_fast_enabled = 0 if "poll" in self.disabled_fast_paths else 1
        if self._native_compare_buf is None and self._compare_loop_pcs:
            sorted_cmp = sorted(self._compare_loop_pcs)
            cmp_arr = (ctypes.c_uint32 * len(sorted_cmp))(*sorted_cmp)
            self._native_compare_buf = cmp_arr
            self._native_compare_count = len(sorted_cmp)
            sl.compare_pcs = ctypes.cast(cmp_arr, ctypes.POINTER(ctypes.c_uint32))
        elif not self._compare_loop_pcs:
            self._native_compare_count = 0
            sl.compare_pcs = _NULL_U32_PTR
        sl.compare_count = 0 if "byte_compare" in self.disabled_fast_paths else self._native_compare_count
        if self._native_batch_buf is None and self._batch_pcs:
            sorted_pcs = sorted(self._batch_pcs)
            batch_arr = (ctypes.c_uint32 * len(sorted_pcs))(*sorted_pcs)
            self._native_batch_buf = batch_arr
            self._native_batch_count = len(sorted_pcs)
            sl.batch_pcs = ctypes.cast(batch_arr, ctypes.POINTER(ctypes.c_uint32))
        elif not self._batch_pcs:
            self._native_batch_count = 0
            sl.batch_pcs = _NULL_U32_PTR
        sl.batch_count = self._native_batch_count
        trace = self.pushm_trace
        if trace:
            keys = tuple(sorted(trace))
            if keys != self._native_trace_keys or self._native_trace_buf is None:
                arr = (ctypes.c_uint32 * len(keys))(*keys)
                self._native_trace_keys = keys
                self._native_trace_buf = arr
                sl.trace_pcs = ctypes.cast(arr, ctypes.POINTER(ctypes.c_uint32))
            sl.trace_count = len(keys)
        else:
            if self._native_trace_keys:
                self._native_trace_keys = ()
                self._native_trace_buf = None
                sl.trace_pcs = _NULL_U32_PTR
            sl.trace_count = 0
        hooks = self.hooks._hooks
        if hooks:
            keys = tuple(sorted(hooks))
            if keys != self._native_hook_keys or self._native_hook_buf is None:
                arr = (ctypes.c_uint32 * len(keys))(*keys)
                self._native_hook_keys = keys
                self._native_hook_buf = arr
                sl.hook_pcs = ctypes.cast(arr, ctypes.POINTER(ctypes.c_uint32))
            sl.hook_count = len(keys)
        else:
            if self._native_hook_keys:
                self._native_hook_keys = ()
                self._native_hook_buf = None
                sl.hook_pcs = _NULL_U32_PTR
            sl.hook_count = 0
        bps = self.breakpoints
        if bps:
            keys = tuple(sorted(bps))
            if keys != self._native_bp_keys or self._native_bp_buf is None:
                arr = (ctypes.c_uint32 * len(keys))(*keys)
                self._native_bp_keys = keys
                self._native_bp_buf = arr
                sl.bp_pcs = ctypes.cast(arr, ctypes.POINTER(ctypes.c_uint32))
            sl.bp_count = len(keys)
        else:
            if self._native_bp_keys:
                self._native_bp_keys = ()
                self._native_bp_buf = None
                sl.bp_pcs = _NULL_U32_PTR
            sl.bp_count = 0
        return sl

    def _raise_native_trap(self, sl: _RxSlice) -> None:
        exc = self._native_exc
        self._native_exc = None
        if exc is not None:
            raise exc
        tc = sl.trap_code
        tpc = sl.trap_pc
        tinfo = sl.trap_info
        if tc == _TRAP_BRK:
            raise RxTrap(f"BRK at 0x{tpc:08X}")
        if tc == _TRAP_FLOAT:
            raise RxTrap(f"Unsupported float operation 0x{tinfo:X} at 0x{tpc:08X}")
        if tc == _TRAP_RANGE:
            raise RxTrap(f"String count too large: 0x{tinfo:X} at 0x{tpc:08X}")
        raise RxTrap(f"Unhandled opcode/info 0x{tinfo:X} at 0x{tpc:08X}")

    def run_until(self, end_steps: int) -> str | None:
        """Run CPU + on-chip timers + ICU natively until ``end_steps``.

        Returns ``None`` if the native integrated runner is unavailable (e.g.
        pure-Python fallback, diagnostics enabled, or monkey-patched ``step``).
        """
        if self._backend.run_until is None or "step" in self.__dict__:
            return None
        sl = self._get_native_slice()
        oc = self._native_onchip
        if (
            sl is None
            or oc is None
            or not self._native_onchip_bound
            or self._native_timers is None
            or self._native_icu is None
        ):
            return None
        self.reschedule_requested = False
        self.mem.access_origin = "cpu"
        self._native_exc = None
        self._sync_to_native(sl)
        sl.last_pc = self.pc & 0xFFFFFFFF if self.mem.current_pc is None else self.mem.current_pc
        reason = self._backend.run_until(self._native_slice_ptr, end_steps)
        self._sync_from_native(sl)
        if reason == _STOP_MAX_STEPS:
            return "max_steps"
        if reason == _STOP_WAITING:
            return "waiting"
        if reason == _STOP_RESCHEDULE:
            self.reschedule_requested = False
            return "reschedule"
        if reason == _STOP_BREAKPOINT:
            return "breakpoint"
        if reason == _STOP_DEEP_STANDBY:
            return "deep_standby"
        if reason == _STOP_SW_RESET:
            return "reset"
        self._raise_native_trap(sl)
        return "trap"

    def _find_rom_pattern(self, pattern: bytes) -> set[int]:
        code = self.mem.code
        pcs = set()
        offset = code.find(pattern)
        while offset >= 0:
            pcs.add(self.mem.ROM_BASE + offset)
            offset = code.find(pattern, offset + 1)
        return pcs

    def _loop_is_clear(self, pc: int, offsets: tuple[int, ...]) -> bool:
        breakpoints = self.breakpoints
        hooks = self.hooks._hooks
        if not breakpoints and not hooks:
            return True
        for offset in offsets:
            addr = pc + offset
            if addr in breakpoints or addr in hooks:
                return False
        return True

    def _find_poll_loops(self) -> set[int]:
        code = self.mem.code
        base = self.mem.ROM_BASE
        pcs = set()
        for branch, prefix in ((b"\x20\xfe", 2), (b"\x21\xfc", 4)):
            for target in self._find_rom_pattern(branch):
                i = target - base - prefix
                if i < 0:
                    continue
                regs = code[i + 1]
                if prefix == 2:
                    if code[i] == 0xF4 and not regs & 8:
                        pcs.add(base + i)
                elif (code[i] == 0x58 and code[i + 2] == 0x61
                      and code[i + 3] == (regs & 15) and regs >> 4 != (regs & 15)):
                    pcs.add(base + i)
        return pcs

    def _batch_poll(self, pc: int, remaining: int) -> int:
        mem = self.mem
        i = pc - mem.ROM_BASE
        regs = mem.code[i + 1]
        address = self.r[regs >> 4]
        if mem.code[i] == 0x58:
            if remaining < 3 or not self._loop_is_clear(pc, (0, 2, 4)):
                return 0
            buf, offset = mem._resolve(address, 1, write=True)
            if buf is None or not buf[offset]:
                return 0
            value = buf[offset]
            self.r[regs & 15] = value
            self._sub32(value, 0)
            skipped = remaining - remaining % 3
            self.steps += skipped
            mem.current_pc = pc + 4
            return skipped

        if not self._loop_is_clear(pc, (0, 2)):
            return 0
        # BTST may synchronize timers. Preserve every read at its original step.
        mask = 1 << (regs & 7)
        start = self.steps
        if (
            0x00087000 <= address < 0x00087100
            and not mem.diagnostics_enabled
            and "read_u8" not in mem.__dict__
        ):
            region = mem._region_at(address)
            icu = getattr(region.read, "__self__", None) if region is not None else None
            before = getattr(icu, "before_ir_read", None)
            timers = getattr(before, "__self__", None)
            if icu is not None and timers is not None:
                while remaining >= 2:
                    mem.current_pc = pc
                    self.steps += 1
                    ready = mem.read_u8(address) & mask
                    self.psw = (self.psw & ~(PSW_C | PSW_Z)) | (PSW_C if ready else PSW_Z)
                    self.pc = pc + 2
                    if self.reschedule_requested:
                        break
                    mem.current_pc = pc + 2
                    self.steps += 1
                    self.pc = (pc + 4) & 0xFFFFFFFF if ready else pc
                    if ready:
                        break
                    remaining -= 2
                    if remaining < 2:
                        break
                    next_ev = timers.next_event_steps(self.steps, sync_first=False)
                    if next_ev is None:
                        skip_iters = remaining // 2
                    elif next_ev <= self.steps + 1:
                        continue
                    else:
                        skip_iters = min(remaining // 2, (next_ev - self.steps) // 2)
                    if skip_iters > 0:
                        skip_steps = skip_iters * 2
                        self.steps += skip_steps
                        remaining -= skip_steps
                return self.steps - start
        while remaining >= 2:
            mem.current_pc = pc
            self.steps += 1
            ready = mem.read_u8(address) & mask
            self.psw = (self.psw & ~(PSW_C | PSW_Z)) | (PSW_C if ready else PSW_Z)
            self.pc = pc + 2
            if self.reschedule_requested:
                break
            mem.current_pc = pc + 2
            self.steps += 1
            self.pc = (pc + 4) & 0xFFFFFFFF if ready else pc
            if ready:
                break
            remaining -= 2
        return self.steps - start

    def _batch_display_blit(self, pc: int, remaining: int) -> int:
        r = self.r
        mem = self.mem
        x = r[4] & 0xFFFF
        end = r[7] & 0xFFFF
        count = min(remaining // 12, end - x + 1)
        if count <= 0 or r[15] != 0x0601FFFE or not self._loop_is_clear(pc, _DISPLAY_OFFSETS):
            return 0
        row = (r[14] + r[5] * 640) & 0xFFFFFFFF
        src = (row + 2 * x) & 0xFFFFFFFF
        src_buf, src_off = mem._resolve(src, count * 2, write=True)
        if src_buf is None:
            return 0
        display_write = getattr(mem, "_display_write", None)
        display_obj = getattr(display_write, "__self__", None)
        bulk = getattr(display_obj, "write_ramwr_bulk", None)
        if (
            bulk is not None
            and not mem.diagnostics_enabled
            and not self.reschedule_requested
            and "write_u16" not in mem.__dict__
            and "read_u16" not in mem.__dict__
        ):
            copied = bulk(src_buf, src_off, count)
            if copied > 0:
                r[3] = (x + copied - 1) * 2
                r[4] = (x + copied) & 0xFFFFFFFF
                r[2] = self._add32(row, r[3])
                skipped = copied * 12
                self.steps += skipped
                mem.current_pc = pc + 24
                self.pc = pc
                return skipped
        start = self.steps
        for col in range(x, x + count):
            r[3] = col * 2
            r[4] = (r[4] + 1) & 0xFFFFFFFF
            r[2] = self._add32(row, r[3])
            self.pc = mem.current_pc = pc + 22
            self.steps += 11
            mem.write_u16(r[15], _s16(mem.read_u16(r[2])) & 0xFFFFFFFF)
            self.pc = pc + 24
            if self.reschedule_requested:
                break
            self.steps += 1
            mem.current_pc = pc + 24
            self.pc = pc
        return self.steps - start

    def _batch_startup_wait(self, pc: int, remaining: int) -> int:
        mem = self.mem
        if not self._loop_is_clear(pc, _STARTUP_WAIT_OFFSETS):
            return 0
        # A writable backing buffer identifies RAM and excludes device reads.
        buf, offset = mem._resolve(self.r[14], 2, write=True)
        if buf is None:
            return 0
        value = (buf[offset] << 8) | buf[offset + 1]
        if value >= 375:
            return 0
        self.r[15] = value
        self._sub32(value, 375)
        self.pc = pc + _STARTUP_WAIT_OFFSETS[remaining % 3]
        mem.current_pc = pc + _STARTUP_WAIT_OFFSETS[(remaining - 1) % 3]
        self.steps += remaining
        return remaining

    def _batch_byte_compare(self, pc: int, remaining: int) -> int:
        mem = self.mem
        if not self._loop_is_clear(pc, _BYTE_COMPARE_OFFSETS):
            return 0
        r = self.r
        r14 = r[14] & 0xFFFFFFFF
        r3 = r[3] & 0xFFFFFFFF
        if r14 >= r3:
            return 0
        total = r3 - r14
        limit = remaining // 7
        if limit <= 0:
            return 0
        compare = total if total < limit else limit
        r1 = r[1] & 0xFFFFFFFF
        r2 = r[2] & 0xFFFFFFFF
        buf1, off1 = mem._resolve(r2, compare, write=False)
        buf2, off2 = mem._resolve(r1, compare, write=False)
        if buf1 is None or buf2 is None:
            return 0
        s1 = buf1[off1 : off1 + compare]
        s2 = buf2[off2 : off2 + compare]
        mismatch = -1
        if s1 != s2:
            for i in range(compare):
                if s1[i] != s2[i]:
                    mismatch = i
                    break
        if mismatch >= 0:
            consumed = mismatch + 1
            r[1] = (r1 + consumed) & 0xFFFFFFFF
            r[2] = (r2 + consumed) & 0xFFFFFFFF
            r[14] = (r14 + consumed) & 0xFFFFFFFF
            r[15] = s1[mismatch]
            r[5] = s2[mismatch]
            self._sub32(r[5], r[15])
            self.pc = (pc + len(_BYTE_COMPARE_CODE)) & 0xFFFFFFFF
            mem.current_pc = pc + _BYTE_COMPARE_OFFSETS[-1]
            skipped = consumed * 7
        elif compare == total and remaining >= total * 7 + 2:
            r[1] = (r1 + total) & 0xFFFFFFFF
            r[2] = (r2 + total) & 0xFFFFFFFF
            r[14] = (r14 + total) & 0xFFFFFFFF
            r[15] = s1[total - 1]
            r[5] = s2[total - 1]
            self._sub32(r[14], r3)
            self.pc = (pc + len(_BYTE_COMPARE_CODE)) & 0xFFFFFFFF
            mem.current_pc = pc + _BYTE_COMPARE_OFFSETS[1]
            skipped = total * 7 + 2
        else:
            r[1] = (r1 + compare) & 0xFFFFFFFF
            r[2] = (r2 + compare) & 0xFFFFFFFF
            r[14] = (r14 + compare) & 0xFFFFFFFF
            r[15] = s1[compare - 1]
            r[5] = s2[compare - 1]
            self._sub32(0, 0)
            self.pc = pc
            mem.current_pc = pc + _BYTE_COMPARE_OFFSETS[-1]
            skipped = compare * 7
        self.steps += skipped
        return skipped

    def run(self, max_steps: int = 1_000_000) -> str:
        """Execute until breakpoint, RTS to sentinel, or ``max_steps``."""
        self.reschedule_requested = False
        remaining = max_steps
        mem = self.mem
        mem.access_origin = "cpu"
        hook_map = self.hooks._hooks
        breakpoints = self.breakpoints
        disabled = self.disabled_fast_paths
        batch_pcs = self._batch_pcs

        if "step" in self.__dict__:
            while remaining > 0:
                if self.waiting:
                    return "waiting"
                pc = self.pc & 0xFFFFFFFF
                if breakpoints and pc in breakpoints:
                    mem.current_pc = pc
                    return "breakpoint"
                if pc in batch_pcs:
                    mem.current_pc = pc
                    skipped = 0
                    if pc in self._display_pcs and remaining >= 12 and "display_blit" not in disabled:
                        skipped = self._batch_display_blit(pc, remaining)
                    elif pc in self._poll_pcs and remaining >= 2 and "poll" not in disabled:
                        skipped = self._batch_poll(pc, remaining)
                    elif pc in self._wait_loop_pcs and remaining >= 3 and "startup_wait" not in disabled:
                        skipped = self._batch_startup_wait(pc, remaining)
                    elif pc in self._compare_loop_pcs and remaining >= 7 and "byte_compare" not in disabled:
                        skipped = self._batch_byte_compare(pc, remaining)
                    if self.reschedule_requested:
                        self.reschedule_requested = False
                        return "reschedule"
                    if skipped:
                        remaining -= skipped
                        continue
                remaining -= 1
                if hook_map and pc in hook_map:
                    mem.current_pc = pc
                    if self.hooks.dispatch(pc, self, mem):
                        mem.access_origin = "cpu"
                        self.steps += 1
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        continue
                self.step()
                if self.reschedule_requested:
                    self.reschedule_requested = False
                    return "reschedule"
            return "max_steps"

        if self.waiting:
            return "waiting"

        r = self.r
        pc = self.pc & 0xFFFFFFFF
        psw = self.psw
        steps = self.steps
        last_pc = mem.current_pc
        code = mem.code
        rom_base = mem.ROM_BASE
        code_len = mem.code_len
        code_limit = code_len - 6
        ram_low = mem.ram_low
        ram_low_size = mem.RAM_LOW_SIZE
        ram_low_u32_limit = ram_low_size - 4
        ram_low_u16_limit = ram_low_size - 2
        ram_low_code_limit = ram_low_size - 6
        is_batch_op = _IS_BATCH_OP
        pushm_trace = self.pushm_trace
        nop_ends = self._nop_ends
        native_run = self._backend.run_slice
        if native_run is not None:
            sl = self._get_native_slice()
            if sl is not None:
                self._native_exc = None
                self._sync_to_native(sl)
                sl.last_pc = pc if last_pc is None else last_pc
                sl.remaining = remaining
                reason = native_run(self._native_slice_ptr)
                self._sync_from_native(sl)
                if reason == _STOP_MAX_STEPS:
                    return "max_steps"
                if reason == _STOP_WAITING:
                    return "waiting"
                if reason == _STOP_RESCHEDULE:
                    self.reschedule_requested = False
                    return "reschedule"
                if reason == _STOP_BREAKPOINT:
                    return "breakpoint"
                exc = self._native_exc
                self._native_exc = None
                if exc is not None:
                    raise exc
                tc = sl.trap_code
                tpc = sl.trap_pc
                tinfo = sl.trap_info
                if tc == _TRAP_BRK:
                    raise RxTrap(f"BRK at 0x{tpc:08X}")
                if tc == _TRAP_FLOAT:
                    raise RxTrap(f"Unsupported float operation 0x{tinfo:X} at 0x{tpc:08X}")
                if tc == _TRAP_RANGE:
                    raise RxTrap(f"String count too large: 0x{tinfo:X} at 0x{tpc:08X}")
                raise RxTrap(f"Unhandled opcode/info 0x{tinfo:X} at 0x{tpc:08X}")

        while remaining > 0:
            if breakpoints and pc in breakpoints:
                self.pc = pc
                self.psw = psw
                self.steps = steps
                mem.current_pc = pc
                return "breakpoint"

            off = pc - rom_base
            if 0 <= off <= code_limit:
                op = code[off]
                if is_batch_op[op] and pc in batch_pcs:
                    self.pc = pc
                    self.psw = psw
                    self.steps = steps
                    mem.current_pc = pc
                    skipped = 0
                    if pc in self._display_pcs and remaining >= 12 and "display_blit" not in disabled:
                        skipped = self._batch_display_blit(pc, remaining)
                    elif pc in self._poll_pcs and remaining >= 2 and "poll" not in disabled:
                        skipped = self._batch_poll(pc, remaining)
                    elif pc in self._wait_loop_pcs and remaining >= 3 and "startup_wait" not in disabled:
                        skipped = self._batch_startup_wait(pc, remaining)
                    elif pc in self._compare_loop_pcs and remaining >= 7 and "byte_compare" not in disabled:
                        skipped = self._batch_byte_compare(pc, remaining)
                    if self.reschedule_requested:
                        self.reschedule_requested = False
                        return "reschedule"
                    if skipped:
                        remaining -= skipped
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        last_pc = mem.current_pc
                        continue

                if hook_map and pc in hook_map:
                    self.pc = pc
                    self.psw = psw
                    self.steps = steps
                    mem.current_pc = pc
                    if self.hooks.dispatch(pc, self, mem):
                        mem.access_origin = "cpu"
                        remaining -= 1
                        self.steps += 1
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        if self.waiting:
                            return "waiting"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        last_pc = mem.current_pc
                        continue

                remaining -= 1
                steps += 1
                last_pc = pc

                # Binary-split hot-opcode fast path (zero method calls on hot ops).
                if op >= 0x60:
                    if op == 0xFB:  # MOV.L #imm, Rd
                        b1 = code[off + 1]
                        if (b1 & 0x03) == 0x02:
                            li = (b1 >> 2) & 0x03
                            if li == 0:
                                r[b1 >> 4] = (
                                    code[off + 2]
                                    | (code[off + 3] << 8)
                                    | (code[off + 4] << 16)
                                    | (code[off + 5] << 24)
                                )
                                pc = (pc + 6) & 0xFFFFFFFF
                                continue
                            if li == 1:
                                v = code[off + 2]
                                r[b1 >> 4] = (v - 0x100) & 0xFFFFFFFF if (v & 0x80) else v
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if li == 2:
                                v = code[off + 2] | (code[off + 3] << 8)
                                r[b1 >> 4] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
                                pc = (pc + 4) & 0xFFFFFFFF
                                continue
                            v = code[off + 2] | (code[off + 3] << 8) | (code[off + 4] << 16)
                            r[b1 >> 4] = (v - 0x1000000) & 0xFFFFFFFF if (v & 0x800000) else v
                            pc = (pc + 5) & 0xFFFFFFFF
                            continue
                    elif op == 0x61:  # CMP #uimm4, Rd
                        b1 = code[off + 1]
                        a = r[b1 & 0xF] & 0xFFFFFFFF
                        b = b1 >> 4
                        res_s = a - b
                        res = res_s & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_s >= 0:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ b) & (a ^ res)) & 0x80000000:
                            psw |= PSW_O
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0xEF:  # MOV.L Rs, Rd
                        b1 = code[off + 1]
                        r[b1 & 0xF] = r[b1 >> 4] & 0xFFFFFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif 0xA0 <= op <= 0xA7:  # MOV.L Rs, dsp5[Rd]
                        b1 = code[off + 1]
                        dsp = (((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * 4
                        ea = (r[(b1 >> 4) & 0x7] + dsp) & 0xFFFFFFFF
                        v = r[b1 & 0x7] & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            ram_low[ea] = v >> 24
                            ram_low[ea + 1] = (v >> 16) & 0xFF
                            ram_low[ea + 2] = (v >> 8) & 0xFF
                            ram_low[ea + 3] = v & 0xFF
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u32(ea, v)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0xDC:  # MOV.W [Rs], Rd
                        b1 = code[off + 1]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        if ea <= ram_low_u16_limit:
                            v = (ram_low[ea] << 8) | ram_low[ea + 1]
                            r[b1 & 0xF] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                    elif op == 0xE3:  # MOV.L Rs, [Rd]
                        b1 = code[off + 1]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        v = r[b1 & 0xF] & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            ram_low[ea] = v >> 24
                            ram_low[ea + 1] = (v >> 16) & 0xFF
                            ram_low[ea + 2] = (v >> 8) & 0xFF
                            ram_low[ea + 3] = v & 0xFF
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                    elif op == 0xD3:  # MOV.W Rs, [Rd]
                        b1 = code[off + 1]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        v = r[b1 & 0xF] & 0xFFFF
                        if ea <= ram_low_u16_limit:
                            ram_low[ea] = v >> 8
                            ram_low[ea + 1] = v & 0xFF
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                    elif op == 0xC3:  # MOV.B Rs, [Rd]
                        b1 = code[off + 1]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        val = r[b1 & 0xF] & 0xFF
                        if ea < ram_low_size:
                            ram_low[ea] = val
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u8(ea, val)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x75:  # immediate ALU group (li=1)
                        b1 = code[off + 1]
                        sub = b1 >> 4
                        rd = b1 & 0xF
                        if sub == 5:  # CMP #uimm8, Rd
                            a = r[rd] & 0xFFFFFFFF
                            b = code[off + 2]
                            res_s = a - b
                            res = res_s & 0xFFFFFFFF
                            psw &= ~0xF
                            if res_s >= 0:
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            if res & 0x80000000:
                                psw |= PSW_S
                            if ((a ^ b) & (a ^ res)) & 0x80000000:
                                psw |= PSW_O
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        if sub == 4:  # MOV.L #uimm8, Rd
                            r[rd] = code[off + 2]
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        if sub == 1:  # MUL #imm8, Rd
                            imm = code[off + 2]
                            if imm & 0x80:
                                imm -= 0x100
                            r[rd] = (r[rd] * imm) & 0xFFFFFFFF
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        if sub == 0:  # CMP #imm8, Rd
                            a = r[rd] & 0xFFFFFFFF
                            b = code[off + 2]
                            if b & 0x80:
                                b = (b - 0x100) & 0xFFFFFFFF
                            res_s = a - b
                            res = res_s & 0xFFFFFFFF
                            psw &= ~0xF
                            if res_s >= 0:
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            if res & 0x80000000:
                                psw |= PSW_S
                            if ((a ^ b) & (a ^ res)) & 0x80000000:
                                psw |= PSW_O
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                    elif op == 0x66:  # MOV.L #uimm4, Rd
                        b1 = code[off + 1]
                        r[b1 & 0xF] = b1 >> 4
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x62:  # ADD #uimm4, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        a = r[rd] & 0xFFFFFFFF
                        b = b1 >> 4
                        res_u = a + b
                        res = res_u & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_u > 0xFFFFFFFF:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ res) & (b ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x7C:  # BTST #imm4, Rd
                        b1 = code[off + 1]
                        is_set = (r[b1 & 0xF] >> (b1 >> 4)) & 1
                        psw = (psw & ~(PSW_C | PSW_Z)) | (PSW_C if is_set else PSW_Z)
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x7A:  # BCLR #imm4, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        r[rd] = (r[rd] & ~(1 << (b1 >> 4))) & 0xFFFFFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x78:  # BSET #imm4, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        r[rd] = (r[rd] | (1 << (b1 >> 4))) & 0xFFFFFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x64:  # AND #uimm4, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        res = r[rd] & (b1 >> 4)
                        r[rd] = res
                        psw &= ~(PSW_Z | PSW_S)
                        if res == 0:
                            psw |= PSW_Z
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x60:  # SUB #uimm4, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        a = r[rd] & 0xFFFFFFFF
                        b = b1 >> 4
                        res_s = a - b
                        res = res_s & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_s >= 0:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ b) & (a ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x6E:  # PUSHM r_lo-r_hi
                        b1 = code[off + 1]
                        hi = b1 >> 4
                        lo = b1 & 0xF
                        if not pushm_trace or pc not in pushm_trace:
                            sp = r[0] & 0xFFFFFFFF
                            nbytes = (lo - hi + 1) * 4
                            if nbytes > 0 and sp >= nbytes and sp <= ram_low_size:
                                for reg in range(lo, hi - 1, -1):
                                    sp -= 4
                                    v = r[reg] & 0xFFFFFFFF
                                    ram_low[sp] = v >> 24
                                    ram_low[sp + 1] = (v >> 16) & 0xFF
                                    ram_low[sp + 2] = (v >> 8) & 0xFF
                                    ram_low[sp + 3] = v & 0xFF
                                r[0] = sp
                                pc = (pc + 2) & 0xFFFFFFFF
                                continue
                    elif op == 0x63:  # MUL #uimm4, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        r[rd] = (r[rd] * (b1 >> 4)) & 0xFFFFFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x6C or op == 0x6D:  # SHLL #imm5, Rd
                        b1 = code[off + 1]
                        cnt = ((op & 1) << 4) | (b1 >> 4)
                        rd = b1 & 0xF
                        val = r[rd] & 0xFFFFFFFF
                        sval = val - 0x100000000 if (val & 0x80000000) else val
                        wide = sval << cnt
                        res = wide & 0xFFFFFFFF
                        sres = res - 0x100000000 if (res & 0x80000000) else res
                        psw &= ~(PSW_C | PSW_Z | PSW_S | PSW_O)
                        if wide != sres:
                            psw |= PSW_O
                        if cnt and ((wide >> 32) & 1):
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        elif res & 0x80000000:
                            psw |= PSW_S
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x7E:  # PUSH.L / POP
                        b1 = code[off + 1]
                        sub = b1 >> 4
                        if sub == 0xA:
                            sp = (r[0] - 4) & 0xFFFFFFFF
                            if sp <= ram_low_u32_limit:
                                v = r[b1 & 0xF] & 0xFFFFFFFF
                                ram_low[sp] = v >> 24
                                ram_low[sp + 1] = (v >> 16) & 0xFF
                                ram_low[sp + 2] = (v >> 8) & 0xFF
                                ram_low[sp + 3] = v & 0xFF
                                r[0] = sp
                                pc = (pc + 2) & 0xFFFFFFFF
                                continue
                        elif sub == 0xB:
                            sp = r[0] & 0xFFFFFFFF
                            if sp <= ram_low_u32_limit:
                                r[0] = (sp + 4) & 0xFFFFFFFF
                                r[b1 & 0xF] = (
                                    (ram_low[sp] << 24)
                                    | (ram_low[sp + 1] << 16)
                                    | (ram_low[sp + 2] << 8)
                                    | ram_low[sp + 3]
                                )
                                pc = (pc + 2) & 0xFFFFFFFF
                                continue
                    elif op == 0x68:  # SHLR #imm4, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        cnt = b1 >> 4
                        val = r[rd] & 0xFFFFFFFF
                        res = val >> cnt
                        psw &= ~(PSW_C | PSW_Z | PSW_S)
                        if cnt and ((val >> (cnt - 1)) & 1):
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        elif res & 0x80000000:
                            psw |= PSW_S
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0xEC:  # MOV.L [Rs], Rd
                        b1 = code[off + 1]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            r[b1 & 0xF] = (
                                (ram_low[ea] << 24)
                                | (ram_low[ea + 1] << 16)
                                | (ram_low[ea + 2] << 8)
                                | ram_low[ea + 3]
                            )
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u32(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x7D:  # BTST #imm5_hi, Rd
                        b1 = code[off + 1]
                        is_set = (r[b1 & 0xF] >> (0x10 | (b1 >> 4))) & 1
                        psw = (psw & ~(PSW_C | PSW_Z)) | (PSW_C if is_set else PSW_Z)
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0xA9:  # MOV.L dsp5[Rn], Rm
                        b1 = code[off + 1]
                        dsp = (0x04 | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * 4
                        ea = (r[(b1 >> 4) & 0x7] + dsp) & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            r[b1 & 0x7] = (
                                (ram_low[ea] << 24)
                                | (ram_low[ea + 1] << 16)
                                | (ram_low[ea + 2] << 8)
                                | ram_low[ea + 3]
                            )
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0x7] = mem.read_u32(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0xFD:  # hot 0xFD sub-ops (BMCnd, ROTR/ROTL, MOVU.B [Rs+], MVFC PSW)
                        b1 = code[off + 1]
                        b2 = code[off + 2]
                        if 0xE0 <= b1 <= 0xFF:
                            cc = b2 >> 4
                            rd = b2 & 0xF
                            mask = 1 << (b1 & 0x1F)
                            if cc == 0xF:
                                r[rd] = (r[rd] ^ mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x2:
                                r[rd] = (r[rd] | mask) & 0xFFFFFFFF if (psw & PSW_C) else (r[rd] & ~mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x3:
                                r[rd] = (r[rd] & ~mask) & 0xFFFFFFFF if (psw & PSW_C) else (r[rd] | mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x0:
                                r[rd] = (r[rd] | mask) & 0xFFFFFFFF if (psw & PSW_Z) else (r[rd] & ~mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x1:
                                r[rd] = (r[rd] & ~mask) & 0xFFFFFFFF if (psw & PSW_Z) else (r[rd] | mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif 0x6C <= b1 <= 0x6F:
                            cnt = ((b1 & 1) << 4) | (b2 >> 4)
                            rd = b2 & 0xF
                            val = r[rd] & 0xFFFFFFFF
                            if cnt == 0:
                                res = val
                                c = psw & PSW_C
                            elif b1 < 0x6E:
                                res = ((val >> cnt) | (val << (32 - cnt))) & 0xFFFFFFFF
                                c = (res >> 31) & 1
                            else:
                                res = ((val << cnt) | (val >> (32 - cnt))) & 0xFFFFFFFF
                                c = res & 1
                            r[rd] = res
                            psw &= ~(PSW_C | PSW_Z | PSW_S)
                            if c:
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            elif res & 0x80000000:
                                psw |= PSW_S
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        elif b1 == 0x38:
                            rs = b2 >> 4
                            ea = r[rs] & 0xFFFFFFFF
                            if ea < ram_low_size:
                                r[b2 & 0xF] = ram_low[ea]
                                r[rs] = (ea + 1) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif b1 == 0x6A and (b2 >> 4) == 0:
                            r[b2 & 0xF] = psw
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        elif b1 == 0x21:  # MOV.W Rs, [Rd+]
                            rd = b2 >> 4
                            ea = r[rd] & 0xFFFFFFFF
                            if ea <= ram_low_u16_limit:
                                v = r[b2 & 0xF] & 0xFFFF
                                ram_low[ea] = v >> 8
                                ram_low[ea + 1] = v & 0xFF
                                r[rd] = (ea + 2) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif b1 == 0x20:  # MOV.B Rs, [Rd+]
                            rd = b2 >> 4
                            ea = r[rd] & 0xFFFFFFFF
                            if ea < ram_low_size:
                                ram_low[ea] = r[b2 & 0xF] & 0xFF
                                r[rd] = (ea + 1) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif 0xC0 <= b1 <= 0xDF:  # SHLL #imm5, Rs, Rd
                            cnt = b1 & 0x1F
                            val = r[b2 >> 4] & 0xFFFFFFFF
                            sval = val - 0x100000000 if (val & 0x80000000) else val
                            wide = sval << cnt
                            res = wide & 0xFFFFFFFF
                            sres = res - 0x100000000 if (res & 0x80000000) else res
                            psw &= ~(PSW_C | PSW_Z | PSW_S | PSW_O)
                            if wide != sres:
                                psw |= PSW_O
                            if cnt and ((wide >> 32) & 1):
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            elif res & 0x80000000:
                                psw |= PSW_S
                            r[b2 & 0xF] = res
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        elif 0x80 <= b1 <= 0x9F:  # SHLR #imm5, Rs, Rd
                            cnt = b1 & 0x1F
                            val = r[b2 >> 4] & 0xFFFFFFFF
                            res = val >> cnt
                            psw &= ~(PSW_C | PSW_Z | PSW_S)
                            if cnt and ((val >> (cnt - 1)) & 1):
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            elif res & 0x80000000:
                                psw |= PSW_S
                            r[b2 & 0xF] = res
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                    elif op == 0xFE:  # MOV/MOVU [Ri, Rb]
                        b1 = code[off + 1]
                        b2 = code[off + 2]
                        sub = b1 >> 4
                        if sub == 0xC:
                            ea = (r[b1 & 0xF] + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea < ram_low_size:
                                r[b2 & 0xF] = ram_low[ea]
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif sub == 0x5:
                            ea = ((r[b1 & 0xF] << 1) + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea <= ram_low_u16_limit:
                                v = (ram_low[ea] << 8) | ram_low[ea + 1]
                                r[b2 & 0xF] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif sub == 0x0:
                            ea = (r[b1 & 0xF] + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea < ram_low_size:
                                ram_low[ea] = r[b2 & 0xF] & 0xFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif sub == 0x6:
                            ea = ((r[b1 & 0xF] << 2) + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea <= ram_low_u32_limit:
                                r[b2 & 0xF] = (
                                    (ram_low[ea] << 24)
                                    | (ram_low[ea + 1] << 16)
                                    | (ram_low[ea + 2] << 8)
                                    | ram_low[ea + 3]
                                )
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif sub == 0x2:
                            ea = ((r[b1 & 0xF] << 2) + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea <= ram_low_u32_limit:
                                v = r[b2 & 0xF] & 0xFFFFFFFF
                                ram_low[ea] = v >> 24
                                ram_low[ea + 1] = (v >> 16) & 0xFF
                                ram_low[ea + 2] = (v >> 8) & 0xFF
                                ram_low[ea + 3] = v & 0xFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                    elif op == 0x71:  # ADD #imm8, Rs, Rd
                        b1 = code[off + 1]
                        a = r[b1 >> 4] & 0xFFFFFFFF
                        b = code[off + 2]
                        if b & 0x80:
                            b = (b - 0x100) & 0xFFFFFFFF
                        res_u = a + b
                        res = res_u & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_u > 0xFFFFFFFF:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ res) & (b ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[b1 & 0xF] = res
                        pc = (pc + 3) & 0xFFFFFFFF
                        continue
                    elif 0xB0 <= op <= 0xB7:  # MOVU.B dsp5[Rs], Rd
                        b1 = code[off + 1]
                        dsp = ((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)
                        ea = (r[(b1 >> 4) & 0x7] + dsp) & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0x7] = ram_low[ea]
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                else:
                    if op == 0x58:  # MOVU.B [Rs], Rd
                        b1 = code[off + 1]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0xF] = ram_low[ea]
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u8(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x20:  # BEQ.B disp8
                        if psw & PSW_Z:
                            disp = code[off + 1]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x21:  # BNE.B disp8
                        if not (psw & PSW_Z):
                            disp = code[off + 1]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x02:  # RTS
                        sp = r[0] & 0xFFFFFFFF
                        if sp <= ram_low_u32_limit:
                            pc = (
                                (ram_low[sp] << 24)
                                | (ram_low[sp + 1] << 16)
                                | (ram_low[sp + 2] << 8)
                                | ram_low[sp + 3]
                            )
                            r[0] = (sp + 4) & 0xFFFFFFFF
                            continue
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        pc = mem.read_u32(sp) & 0xFFFFFFFF
                        r[0] = (sp + 4) & 0xFFFFFFFF
                        self.pc = pc
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        continue
                    elif op == 0x5B:  # MOVU.B Rs, Rd
                        b1 = code[off + 1]
                        r[b1 & 0xF] = r[b1 >> 4] & 0xFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x05:  # BSR.A disp24
                        disp = code[off + 1] | (code[off + 2] << 8) | (code[off + 3] << 16)
                        if disp & 0x800000:
                            disp -= 0x1000000
                        ret_pc = (pc + 4) & 0xFFFFFFFF
                        sp = (r[0] - 4) & 0xFFFFFFFF
                        r[0] = sp
                        if sp <= ram_low_u32_limit:
                            ram_low[sp] = ret_pc >> 24
                            ram_low[sp + 1] = (ret_pc >> 16) & 0xFF
                            ram_low[sp + 2] = (ret_pc >> 8) & 0xFF
                            ram_low[sp + 3] = ret_pc & 0xFF
                            pc = (pc + disp) & 0xFFFFFFFF
                            continue
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u32(sp, ret_pc)
                        pc = (pc + disp) & 0xFFFFFFFF
                        self.pc = pc
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        continue
                    elif op == 0x03:  # NOP
                        if not breakpoints and not hook_map:
                            if code[off + 1] != 0x03:
                                pc = (pc + 1) & 0xFFFFFFFF
                                continue
                            cached = nop_ends.get(pc)
                            if cached is not None:
                                pc = cached
                                continue
                    elif op == 0x39:  # BSR.W disp16
                        disp = code[off + 1] | (code[off + 2] << 8)
                        if disp & 0x8000:
                            disp -= 0x10000
                        ret_pc = (pc + 3) & 0xFFFFFFFF
                        sp = (r[0] - 4) & 0xFFFFFFFF
                        r[0] = sp
                        if sp <= ram_low_u32_limit:
                            ram_low[sp] = ret_pc >> 24
                            ram_low[sp + 1] = (ret_pc >> 16) & 0xFF
                            ram_low[sp + 2] = (ret_pc >> 8) & 0xFF
                            ram_low[sp + 3] = ret_pc & 0xFF
                            pc = (pc + disp) & 0xFFFFFFFF
                            continue
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u32(sp, ret_pc)
                        pc = (pc + disp) & 0xFFFFFFFF
                        self.pc = pc
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        continue
                    elif op == 0x4B:  # ADD.L Rs, Rd
                        b1 = code[off + 1]
                        rd = b1 & 0xF
                        a = r[rd] & 0xFFFFFFFF
                        b = r[b1 >> 4] & 0xFFFFFFFF
                        res_u = a + b
                        res = res_u & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_u > 0xFFFFFFFF:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ res) & (b ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x47:  # CMP.L Rs, Rd
                        b1 = code[off + 1]
                        a = r[b1 & 0xF] & 0xFFFFFFFF
                        b = r[b1 >> 4] & 0xFFFFFFFF
                        res_s = a - b
                        res = res_s & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_s >= 0:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ b) & (a ^ res)) & 0x80000000:
                            psw |= PSW_O
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x2E:  # BRA.B disp8
                        disp = code[off + 1]
                        pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        continue
                    elif 0x10 <= op <= 0x1F:  # BEQ.S / BNE.S
                        if (not (psw & PSW_Z)) if (op & 0x8) else (psw & PSW_Z):
                            disp = op & 0x7
                            pc = (pc + (disp + 8 if disp < 3 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 1) & 0xFFFFFFFF
                        continue
                    elif op == 0x22:  # BGEU.B
                        if psw & PSW_C:
                            disp = code[off + 1]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x29:  # BLT.B
                        if bool(psw & PSW_S) != bool(psw & PSW_O):
                            disp = code[off + 1]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x24:  # BGTU.B
                        if (psw & PSW_C) and not (psw & PSW_Z):
                            disp = code[off + 1]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x25:  # BLEU.B
                        if not (psw & PSW_C) or (psw & PSW_Z):
                            disp = code[off + 1]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x5A:  # MOVU.B dsp16[Rs], Rd
                        b1 = code[off + 1]
                        ea = (r[b1 >> 4] + (code[off + 2] | (code[off + 3] << 8))) & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0xF] = ram_low[ea]
                            pc = (pc + 4) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 4) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u8(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x59:  # MOVU.B dsp8[Rs], Rd
                        b1 = code[off + 1]
                        ea = (r[b1 >> 4] + code[off + 2]) & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0xF] = ram_low[ea]
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 3) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u8(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x5F:  # MOVU.W Rs, Rd
                        b1 = code[off + 1]
                        r[b1 & 0xF] = r[b1 >> 4] & 0xFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x3F:  # RTSD #imm8, Rlo-Rhi
                        b1 = code[off + 1]
                        imm = code[off + 2] * 4
                        r_lo = b1 >> 4
                        r_hi = b1 & 0xF
                        nregs = r_hi - r_lo + 1
                        sp = (r[0] + imm - nregs * 4) & 0xFFFFFFFF
                        if nregs >= 0 and sp + (nregs + 1) * 4 <= ram_low_size:
                            for reg in range(r_lo, r_hi + 1):
                                r[reg] = (
                                    (ram_low[sp] << 24)
                                    | (ram_low[sp + 1] << 16)
                                    | (ram_low[sp + 2] << 8)
                                    | ram_low[sp + 3]
                                )
                                sp += 4
                            pc = (
                                (ram_low[sp] << 24)
                                | (ram_low[sp + 1] << 16)
                                | (ram_low[sp + 2] << 8)
                                | ram_low[sp + 3]
                            )
                            r[0] = (sp + 4) & 0xFFFFFFFF
                            continue
                    elif op == 0x3B:  # BNE.W disp16
                        if not (psw & PSW_Z):
                            disp = code[off + 1] | (code[off + 2] << 8)
                            pc = (pc + (disp - 0x10000 if disp & 0x8000 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 3) & 0xFFFFFFFF
                        continue
                    elif op == 0x3A:  # BEQ.W disp16
                        if psw & PSW_Z:
                            disp = code[off + 1] | (code[off + 2] << 8)
                            pc = (pc + (disp - 0x10000 if disp & 0x8000 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 3) & 0xFFFFFFFF
                        continue
                    elif op == 0x38:  # BRA.W disp16
                        disp = code[off + 1] | (code[off + 2] << 8)
                        pc = (pc + (disp - 0x10000 if disp & 0x8000 else disp)) & 0xFFFFFFFF
                        continue

                # Sync state and fall back to general decoder for remaining opcodes.
                self.pc = pc
                self.psw = psw
                self.steps = steps
                mem.current_pc = pc
                self._step_general(pc, op)
                if self.reschedule_requested:
                    self.reschedule_requested = False
                    return "reschedule"
                if self.waiting:
                    return "waiting"
                pc = self.pc & 0xFFFFFFFF
                psw = self.psw
                steps = self.steps
                continue

            if pc < ram_low_code_limit:
                if hook_map and pc in hook_map:
                    self.pc = pc
                    self.psw = psw
                    self.steps = steps
                    mem.current_pc = pc
                    if self.hooks.dispatch(pc, self, mem):
                        mem.access_origin = "cpu"
                        remaining -= 1
                        self.steps += 1
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        if self.waiting:
                            return "waiting"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        last_pc = mem.current_pc
                        continue

                op = ram_low[pc ^ 3]
                remaining -= 1
                steps += 1
                last_pc = pc

                # Hot-opcode fast path for ram_low (e.g. sd_loader .APP binaries).
                if op >= 0x60:
                    if op == 0xFB:  # MOV.L #imm, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        if (b1 & 0x03) == 0x02:
                            li = (b1 >> 2) & 0x03
                            if li == 0:
                                r[b1 >> 4] = (
                                    ram_low[(pc + 2) ^ 3]
                                    | (ram_low[(pc + 3) ^ 3] << 8)
                                    | (ram_low[(pc + 4) ^ 3] << 16)
                                    | (ram_low[(pc + 5) ^ 3] << 24)
                                )
                                pc = (pc + 6) & 0xFFFFFFFF
                                continue
                            if li == 1:
                                v = ram_low[(pc + 2) ^ 3]
                                r[b1 >> 4] = (v - 0x100) & 0xFFFFFFFF if (v & 0x80) else v
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if li == 2:
                                v = ram_low[(pc + 2) ^ 3] | (ram_low[(pc + 3) ^ 3] << 8)
                                r[b1 >> 4] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
                                pc = (pc + 4) & 0xFFFFFFFF
                                continue
                            v = (
                                ram_low[(pc + 2) ^ 3]
                                | (ram_low[(pc + 3) ^ 3] << 8)
                                | (ram_low[(pc + 4) ^ 3] << 16)
                            )
                            r[b1 >> 4] = (v - 0x1000000) & 0xFFFFFFFF if (v & 0x800000) else v
                            pc = (pc + 5) & 0xFFFFFFFF
                            continue
                    elif op == 0x61:  # CMP #uimm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        a = r[b1 & 0xF] & 0xFFFFFFFF
                        b = b1 >> 4
                        res_s = a - b
                        res = res_s & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_s >= 0:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ b) & (a ^ res)) & 0x80000000:
                            psw |= PSW_O
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0xEF:  # MOV.L Rs, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        r[b1 & 0xF] = r[b1 >> 4] & 0xFFFFFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif 0xA0 <= op <= 0xA7:  # MOV.L Rs, dsp5[Rd]
                        b1 = ram_low[(pc + 1) ^ 3]
                        dsp = (((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * 4
                        ea = (r[(b1 >> 4) & 0x7] + dsp) & 0xFFFFFFFF
                        v = r[b1 & 0x7] & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            ram_low[ea] = v >> 24
                            ram_low[ea + 1] = (v >> 16) & 0xFF
                            ram_low[ea + 2] = (v >> 8) & 0xFF
                            ram_low[ea + 3] = v & 0xFF
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u32(ea, v)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0xDC:  # MOV.W [Rs], Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        if ea <= ram_low_u16_limit:
                            v = (ram_low[ea] << 8) | ram_low[ea + 1]
                            r[b1 & 0xF] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                    elif op == 0xE3:  # MOV.L Rs, [Rd]
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        v = r[b1 & 0xF] & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            ram_low[ea] = v >> 24
                            ram_low[ea + 1] = (v >> 16) & 0xFF
                            ram_low[ea + 2] = (v >> 8) & 0xFF
                            ram_low[ea + 3] = v & 0xFF
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                    elif op == 0xD3:  # MOV.W Rs, [Rd]
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        v = r[b1 & 0xF] & 0xFFFF
                        if ea <= ram_low_u16_limit:
                            ram_low[ea] = v >> 8
                            ram_low[ea + 1] = v & 0xFF
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                    elif op == 0xC3:  # MOV.B Rs, [Rd]
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        val = r[b1 & 0xF] & 0xFF
                        if ea < ram_low_size:
                            ram_low[ea] = val
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u8(ea, val)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x75:  # immediate ALU group (li=1)
                        b1 = ram_low[(pc + 1) ^ 3]
                        sub = b1 >> 4
                        rd = b1 & 0xF
                        if sub == 5:  # CMP #uimm8, Rd
                            a = r[rd] & 0xFFFFFFFF
                            b = ram_low[(pc + 2) ^ 3]
                            res_s = a - b
                            res = res_s & 0xFFFFFFFF
                            psw &= ~0xF
                            if res_s >= 0:
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            if res & 0x80000000:
                                psw |= PSW_S
                            if ((a ^ b) & (a ^ res)) & 0x80000000:
                                psw |= PSW_O
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        if sub == 4:  # MOV.L #uimm8, Rd
                            r[rd] = ram_low[(pc + 2) ^ 3]
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        if sub == 1:  # MUL #imm8, Rd
                            imm = ram_low[(pc + 2) ^ 3]
                            if imm & 0x80:
                                imm -= 0x100
                            r[rd] = (r[rd] * imm) & 0xFFFFFFFF
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        if sub == 0:  # CMP #imm8, Rd
                            a = r[rd] & 0xFFFFFFFF
                            b = ram_low[(pc + 2) ^ 3]
                            if b & 0x80:
                                b = (b - 0x100) & 0xFFFFFFFF
                            res_s = a - b
                            res = res_s & 0xFFFFFFFF
                            psw &= ~0xF
                            if res_s >= 0:
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            if res & 0x80000000:
                                psw |= PSW_S
                            if ((a ^ b) & (a ^ res)) & 0x80000000:
                                psw |= PSW_O
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                    elif op == 0x66:  # MOV.L #uimm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        r[b1 & 0xF] = b1 >> 4
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x62:  # ADD #uimm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        rd = b1 & 0xF
                        a = r[rd] & 0xFFFFFFFF
                        b = b1 >> 4
                        res_u = a + b
                        res = res_u & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_u > 0xFFFFFFFF:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ res) & (b ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x7C:  # BTST #imm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        is_set = (r[b1 & 0xF] >> (b1 >> 4)) & 1
                        psw = (psw & ~(PSW_C | PSW_Z)) | (PSW_C if is_set else PSW_Z)
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x7A:  # BCLR #imm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        rd = b1 & 0xF
                        r[rd] = (r[rd] & ~(1 << (b1 >> 4))) & 0xFFFFFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x78:  # BSET #imm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        rd = b1 & 0xF
                        r[rd] = (r[rd] | (1 << (b1 >> 4))) & 0xFFFFFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x64:  # AND #uimm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        rd = b1 & 0xF
                        res = r[rd] & (b1 >> 4)
                        r[rd] = res
                        psw &= ~(PSW_Z | PSW_S)
                        if res == 0:
                            psw |= PSW_Z
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x60:  # SUB #uimm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        rd = b1 & 0xF
                        a = r[rd] & 0xFFFFFFFF
                        b = b1 >> 4
                        res_s = a - b
                        res = res_s & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_s >= 0:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ b) & (a ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x6E:  # PUSHM r_lo-r_hi
                        b1 = ram_low[(pc + 1) ^ 3]
                        hi = b1 >> 4
                        lo = b1 & 0xF
                        if not pushm_trace or pc not in pushm_trace:
                            sp = r[0] & 0xFFFFFFFF
                            nbytes = (lo - hi + 1) * 4
                            if nbytes > 0 and sp >= nbytes and sp <= ram_low_size:
                                for reg in range(lo, hi - 1, -1):
                                    sp -= 4
                                    v = r[reg] & 0xFFFFFFFF
                                    ram_low[sp] = v >> 24
                                    ram_low[sp + 1] = (v >> 16) & 0xFF
                                    ram_low[sp + 2] = (v >> 8) & 0xFF
                                    ram_low[sp + 3] = v & 0xFF
                                r[0] = sp
                                pc = (pc + 2) & 0xFFFFFFFF
                                continue
                    elif op == 0x68:  # SHLR #imm4, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        rd = b1 & 0xF
                        cnt = b1 >> 4
                        val = r[rd] & 0xFFFFFFFF
                        res = val >> cnt
                        psw &= ~(PSW_C | PSW_Z | PSW_S)
                        if cnt and ((val >> (cnt - 1)) & 1):
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        elif res & 0x80000000:
                            psw |= PSW_S
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0xEC:  # MOV.L [Rs], Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            r[b1 & 0xF] = (
                                (ram_low[ea] << 24)
                                | (ram_low[ea + 1] << 16)
                                | (ram_low[ea + 2] << 8)
                                | ram_low[ea + 3]
                            )
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u32(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x7D:  # BTST #imm5_hi, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        is_set = (r[b1 & 0xF] >> (0x10 | (b1 >> 4))) & 1
                        psw = (psw & ~(PSW_C | PSW_Z)) | (PSW_C if is_set else PSW_Z)
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0xA9:  # MOV.L dsp5[Rn], Rm
                        b1 = ram_low[(pc + 1) ^ 3]
                        dsp = (0x04 | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * 4
                        ea = (r[(b1 >> 4) & 0x7] + dsp) & 0xFFFFFFFF
                        if ea <= ram_low_u32_limit:
                            r[b1 & 0x7] = (
                                (ram_low[ea] << 24)
                                | (ram_low[ea + 1] << 16)
                                | (ram_low[ea + 2] << 8)
                                | ram_low[ea + 3]
                            )
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0x7] = mem.read_u32(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0xFD:  # hot 0xFD sub-ops (BMCnd, ROTR/ROTL, MOVU.B [Rs+], MVFC PSW)
                        b1 = ram_low[(pc + 1) ^ 3]
                        b2 = ram_low[(pc + 2) ^ 3]
                        if 0xE0 <= b1 <= 0xFF:
                            cc = b2 >> 4
                            rd = b2 & 0xF
                            mask = 1 << (b1 & 0x1F)
                            if cc == 0xF:
                                r[rd] = (r[rd] ^ mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x2:
                                r[rd] = (r[rd] | mask) & 0xFFFFFFFF if (psw & PSW_C) else (r[rd] & ~mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x3:
                                r[rd] = (r[rd] & ~mask) & 0xFFFFFFFF if (psw & PSW_C) else (r[rd] | mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x0:
                                r[rd] = (r[rd] | mask) & 0xFFFFFFFF if (psw & PSW_Z) else (r[rd] & ~mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                            if cc == 0x1:
                                r[rd] = (r[rd] & ~mask) & 0xFFFFFFFF if (psw & PSW_Z) else (r[rd] | mask) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif 0x6C <= b1 <= 0x6F:
                            cnt = ((b1 & 1) << 4) | (b2 >> 4)
                            rd = b2 & 0xF
                            val = r[rd] & 0xFFFFFFFF
                            if cnt == 0:
                                res = val
                                c = psw & PSW_C
                            elif b1 < 0x6E:
                                res = ((val >> cnt) | (val << (32 - cnt))) & 0xFFFFFFFF
                                c = (res >> 31) & 1
                            else:
                                res = ((val << cnt) | (val >> (32 - cnt))) & 0xFFFFFFFF
                                c = res & 1
                            r[rd] = res
                            psw &= ~(PSW_C | PSW_Z | PSW_S)
                            if c:
                                psw |= PSW_C
                            if res == 0:
                                psw |= PSW_Z
                            elif res & 0x80000000:
                                psw |= PSW_S
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        elif b1 == 0x38:
                            rs = b2 >> 4
                            ea = r[rs] & 0xFFFFFFFF
                            if ea < ram_low_size:
                                r[b2 & 0xF] = ram_low[ea]
                                r[rs] = (ea + 1) & 0xFFFFFFFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif b1 == 0x6A and (b2 >> 4) == 0:
                            r[b2 & 0xF] = psw
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                    elif op == 0xFE:  # MOV/MOVU [Ri, Rb]
                        b1 = ram_low[(pc + 1) ^ 3]
                        b2 = ram_low[(pc + 2) ^ 3]
                        sub = b1 >> 4
                        if sub == 0xC:
                            ea = (r[b1 & 0xF] + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea < ram_low_size:
                                r[b2 & 0xF] = ram_low[ea]
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif sub == 0x0:
                            ea = (r[b1 & 0xF] + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea < ram_low_size:
                                ram_low[ea] = r[b2 & 0xF] & 0xFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif sub == 0x6:
                            ea = ((r[b1 & 0xF] << 2) + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea <= ram_low_u32_limit:
                                r[b2 & 0xF] = (
                                    (ram_low[ea] << 24)
                                    | (ram_low[ea + 1] << 16)
                                    | (ram_low[ea + 2] << 8)
                                    | ram_low[ea + 3]
                                )
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                        elif sub == 0x2:
                            ea = ((r[b1 & 0xF] << 2) + r[b2 >> 4]) & 0xFFFFFFFF
                            if ea <= ram_low_u32_limit:
                                v = r[b2 & 0xF] & 0xFFFFFFFF
                                ram_low[ea] = v >> 24
                                ram_low[ea + 1] = (v >> 16) & 0xFF
                                ram_low[ea + 2] = (v >> 8) & 0xFF
                                ram_low[ea + 3] = v & 0xFF
                                pc = (pc + 3) & 0xFFFFFFFF
                                continue
                    elif op == 0x71:  # ADD #imm8, Rs, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        a = r[b1 >> 4] & 0xFFFFFFFF
                        b = ram_low[(pc + 2) ^ 3]
                        if b & 0x80:
                            b = (b - 0x100) & 0xFFFFFFFF
                        res_u = a + b
                        res = res_u & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_u > 0xFFFFFFFF:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ res) & (b ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[b1 & 0xF] = res
                        pc = (pc + 3) & 0xFFFFFFFF
                        continue
                    elif 0xB0 <= op <= 0xB7:  # MOVU.B dsp5[Rs], Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        dsp = ((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)
                        ea = (r[(b1 >> 4) & 0x7] + dsp) & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0x7] = ram_low[ea]
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                else:
                    if op == 0x58:  # MOVU.B [Rs], Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = r[b1 >> 4] & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0xF] = ram_low[ea]
                            pc = (pc + 2) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 2) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u8(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x20:  # BEQ.B disp8
                        if psw & PSW_Z:
                            disp = ram_low[(pc + 1) ^ 3]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x21:  # BNE.B disp8
                        if not (psw & PSW_Z):
                            disp = ram_low[(pc + 1) ^ 3]
                            pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x02:  # RTS
                        sp = r[0] & 0xFFFFFFFF
                        if sp <= ram_low_u32_limit:
                            pc = (
                                (ram_low[sp] << 24)
                                | (ram_low[sp + 1] << 16)
                                | (ram_low[sp + 2] << 8)
                                | ram_low[sp + 3]
                            )
                            r[0] = (sp + 4) & 0xFFFFFFFF
                            continue
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        pc = mem.read_u32(sp) & 0xFFFFFFFF
                        r[0] = (sp + 4) & 0xFFFFFFFF
                        self.pc = pc
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        continue
                    elif op == 0x5B:  # MOVU.B Rs, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        r[b1 & 0xF] = r[b1 >> 4] & 0xFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x05:  # BSR.A disp24
                        disp = (
                            ram_low[(pc + 1) ^ 3]
                            | (ram_low[(pc + 2) ^ 3] << 8)
                            | (ram_low[(pc + 3) ^ 3] << 16)
                        )
                        if disp & 0x800000:
                            disp -= 0x1000000
                        ret_pc = (pc + 4) & 0xFFFFFFFF
                        sp = (r[0] - 4) & 0xFFFFFFFF
                        r[0] = sp
                        if sp <= ram_low_u32_limit:
                            ram_low[sp] = ret_pc >> 24
                            ram_low[sp + 1] = (ret_pc >> 16) & 0xFF
                            ram_low[sp + 2] = (ret_pc >> 8) & 0xFF
                            ram_low[sp + 3] = ret_pc & 0xFF
                            pc = (pc + disp) & 0xFFFFFFFF
                            continue
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u32(sp, ret_pc)
                        pc = (pc + disp) & 0xFFFFFFFF
                        self.pc = pc
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        continue
                    elif op == 0x03:  # NOP
                        if not breakpoints and not hook_map:
                            if ram_low[(pc + 1) ^ 3] != 0x03:
                                pc = (pc + 1) & 0xFFFFFFFF
                                continue
                    elif op == 0x39:  # BSR.W disp16
                        disp = ram_low[(pc + 1) ^ 3] | (ram_low[(pc + 2) ^ 3] << 8)
                        if disp & 0x8000:
                            disp -= 0x10000
                        ret_pc = (pc + 3) & 0xFFFFFFFF
                        sp = (r[0] - 4) & 0xFFFFFFFF
                        r[0] = sp
                        if sp <= ram_low_u32_limit:
                            ram_low[sp] = ret_pc >> 24
                            ram_low[sp + 1] = (ret_pc >> 16) & 0xFF
                            ram_low[sp + 2] = (ret_pc >> 8) & 0xFF
                            ram_low[sp + 3] = ret_pc & 0xFF
                            pc = (pc + disp) & 0xFFFFFFFF
                            continue
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        mem.write_u32(sp, ret_pc)
                        pc = (pc + disp) & 0xFFFFFFFF
                        self.pc = pc
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        continue
                    elif op == 0x4B:  # ADD.L Rs, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        rd = b1 & 0xF
                        a = r[rd] & 0xFFFFFFFF
                        b = r[b1 >> 4] & 0xFFFFFFFF
                        res_u = a + b
                        res = res_u & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_u > 0xFFFFFFFF:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ res) & (b ^ res)) & 0x80000000:
                            psw |= PSW_O
                        r[rd] = res
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x47:  # CMP.L Rs, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        a = r[b1 & 0xF] & 0xFFFFFFFF
                        b = r[b1 >> 4] & 0xFFFFFFFF
                        res_s = a - b
                        res = res_s & 0xFFFFFFFF
                        psw &= ~0xF
                        if res_s >= 0:
                            psw |= PSW_C
                        if res == 0:
                            psw |= PSW_Z
                        if res & 0x80000000:
                            psw |= PSW_S
                        if ((a ^ b) & (a ^ res)) & 0x80000000:
                            psw |= PSW_O
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x2E:  # BRA.B disp8
                        disp = ram_low[(pc + 1) ^ 3]
                        pc = (pc + (disp - 0x100 if disp & 0x80 else disp)) & 0xFFFFFFFF
                        continue
                    elif op == 0x5A:  # MOVU.B dsp16[Rs], Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = (
                            r[b1 >> 4]
                            + (ram_low[(pc + 2) ^ 3] | (ram_low[(pc + 3) ^ 3] << 8))
                        ) & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0xF] = ram_low[ea]
                            pc = (pc + 4) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 4) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u8(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x59:  # MOVU.B dsp8[Rs], Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        ea = (r[b1 >> 4] + ram_low[(pc + 2) ^ 3]) & 0xFFFFFFFF
                        if ea < ram_low_size:
                            r[b1 & 0xF] = ram_low[ea]
                            pc = (pc + 3) & 0xFFFFFFFF
                            continue
                        self.pc = (pc + 3) & 0xFFFFFFFF
                        self.psw = psw
                        self.steps = steps
                        mem.current_pc = pc
                        r[b1 & 0xF] = mem.read_u8(ea)
                        if self.reschedule_requested:
                            self.reschedule_requested = False
                            return "reschedule"
                        pc = self.pc & 0xFFFFFFFF
                        psw = self.psw
                        steps = self.steps
                        continue
                    elif op == 0x5F:  # MOVU.W Rs, Rd
                        b1 = ram_low[(pc + 1) ^ 3]
                        r[b1 & 0xF] = r[b1 >> 4] & 0xFFFF
                        pc = (pc + 2) & 0xFFFFFFFF
                        continue
                    elif op == 0x3F:  # RTSD #imm8, Rlo-Rhi
                        b1 = ram_low[(pc + 1) ^ 3]
                        imm = ram_low[(pc + 2) ^ 3] * 4
                        r_lo = b1 >> 4
                        r_hi = b1 & 0xF
                        nregs = r_hi - r_lo + 1
                        sp = (r[0] + imm - nregs * 4) & 0xFFFFFFFF
                        if nregs >= 0 and sp + (nregs + 1) * 4 <= ram_low_size:
                            for reg in range(r_lo, r_hi + 1):
                                r[reg] = (
                                    (ram_low[sp] << 24)
                                    | (ram_low[sp + 1] << 16)
                                    | (ram_low[sp + 2] << 8)
                                    | ram_low[sp + 3]
                                )
                                sp += 4
                            pc = (
                                (ram_low[sp] << 24)
                                | (ram_low[sp + 1] << 16)
                                | (ram_low[sp + 2] << 8)
                                | ram_low[sp + 3]
                            )
                            r[0] = (sp + 4) & 0xFFFFFFFF
                            continue
                    elif op == 0x3B:  # BNE.W disp16
                        if not (psw & PSW_Z):
                            disp = ram_low[(pc + 1) ^ 3] | (ram_low[(pc + 2) ^ 3] << 8)
                            pc = (pc + (disp - 0x10000 if disp & 0x8000 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 3) & 0xFFFFFFFF
                        continue
                    elif op == 0x3A:  # BEQ.W disp16
                        if psw & PSW_Z:
                            disp = ram_low[(pc + 1) ^ 3] | (ram_low[(pc + 2) ^ 3] << 8)
                            pc = (pc + (disp - 0x10000 if disp & 0x8000 else disp)) & 0xFFFFFFFF
                        else:
                            pc = (pc + 3) & 0xFFFFFFFF
                        continue
                    elif op == 0x38:  # BRA.W disp16
                        disp = ram_low[(pc + 1) ^ 3] | (ram_low[(pc + 2) ^ 3] << 8)
                        pc = (pc + (disp - 0x10000 if disp & 0x8000 else disp)) & 0xFFFFFFFF
                        continue

                self.pc = pc
                self.psw = psw
                self.steps = steps
                mem.current_pc = pc
                self._step_general(pc, op)
                if self.reschedule_requested:
                    self.reschedule_requested = False
                    return "reschedule"
                if self.waiting:
                    return "waiting"
                pc = self.pc & 0xFFFFFFFF
                psw = self.psw
                steps = self.steps
                continue

            # Non-ROM or near-end-of-ROM fallback.
            self.pc = pc
            self.psw = psw
            self.steps = steps
            if pc in batch_pcs:
                mem.current_pc = pc
                skipped = 0
                if pc in self._display_pcs and remaining >= 12 and "display_blit" not in disabled:
                    skipped = self._batch_display_blit(pc, remaining)
                elif pc in self._poll_pcs and remaining >= 2 and "poll" not in disabled:
                    skipped = self._batch_poll(pc, remaining)
                elif pc in self._wait_loop_pcs and remaining >= 3 and "startup_wait" not in disabled:
                    skipped = self._batch_startup_wait(pc, remaining)
                elif pc in self._compare_loop_pcs and remaining >= 7 and "byte_compare" not in disabled:
                    skipped = self._batch_byte_compare(pc, remaining)
                if self.reschedule_requested:
                    self.reschedule_requested = False
                    return "reschedule"
                if skipped:
                    remaining -= skipped
                    pc = self.pc & 0xFFFFFFFF
                    psw = self.psw
                    steps = self.steps
                    last_pc = mem.current_pc
                    continue
            remaining -= 1
            if hook_map and pc in hook_map:
                mem.current_pc = pc
                if self.hooks.dispatch(pc, self, mem):
                    mem.access_origin = "cpu"
                    self.steps += 1
                    if self.reschedule_requested:
                        self.reschedule_requested = False
                        return "reschedule"
                    if self.waiting:
                        return "waiting"
                    pc = self.pc & 0xFFFFFFFF
                    psw = self.psw
                    steps = self.steps
                    last_pc = mem.current_pc
                    continue
            self.step()
            if self.reschedule_requested:
                self.reschedule_requested = False
                return "reschedule"
            if self.waiting:
                return "waiting"
            pc = self.pc & 0xFFFFFFFF
            psw = self.psw
            steps = self.steps
            last_pc = mem.current_pc

        self.pc = pc
        self.psw = psw
        self.steps = steps
        mem.current_pc = last_pc
        return "max_steps"

    def step(self) -> None:
        if self.waiting:
            return
        pc = self.pc & 0xFFFFFFFF
        mem = self.mem
        mem.current_pc = pc
        mem.access_origin = "cpu"
        op = self._f8(pc)
        self.steps += 1
        self._step_general(pc, op)

    def _step_general(self, pc: int, op: int) -> None:
        mem = self.mem
        # Order general decoder by steady-state fallback frequency.
        if op == 0xFD:
            self._exec_fd(pc)
            return
        if 0x60 <= op <= 0x6F:
            self._exec_60_6f(pc, op)
            return
        if 0x70 <= op <= 0x7F:
            self._exec_70_7f(pc, op)
            return
        if 0xC0 <= op <= 0xEF:
            self._exec_c0_ef(pc, op)
            return
        if 0x80 <= op <= 0xAF:
            self._exec_80_af(pc, op)
            return
        if 0x40 <= op <= 0x5F:
            self._exec_40_5f(pc, op)
            return
        if op == 0xFE:
            self._exec_fe(pc)
            return
        if op == 0xFC:
            self._exec_fc(pc)
            return
        if 0xB0 <= op <= 0xBF:
            self._exec_b0_bf(pc, op)
            return
        if op == 0xFF:
            self._exec_ff(pc)
            return

        # 0x00..0x0F
        if op == 0x00:  # BRK
            raise RxTrap(f"BRK at 0x{pc:08X}")
        if op == 0x02:  # RTS
            sp = self.r[0]
            self.pc = self.mem.read_u32(sp)
            self.r[0] = (sp + 4) & 0xFFFFFFFF
            return
        if op == 0x03:  # NOP (fast-skip NOP sleds unless a breakpoint/hook is inside)
            nxt = (pc + 1) & 0xFFFFFFFF
            if not self.breakpoints and not self.hooks._hooks and mem.ROM_BASE <= nxt < mem.code_end:
                code = mem.code
                off = nxt - mem.ROM_BASE
                if code[off] != 0x03:
                    self.pc = nxt
                    return
                cached = self._nop_ends.get(pc)
                if cached is not None:
                    self.pc = cached
                    return
                off += 1
                while off < mem.code_len and code[off] == 0x03:
                    off += 1
                self.pc = (mem.ROM_BASE + off) & 0xFFFFFFFF
                self._nop_ends[pc] = self.pc
                return
            while (
                nxt not in self.breakpoints
                and nxt not in self.hooks._hooks
                and self.mem.fetch_u8(nxt) == 0x03
            ):
                nxt = (nxt + 1) & 0xFFFFFFFF
            self.pc = nxt
            return
        if op == 0x04:  # BRA.A disp24
            disp = _s24(self._f_le24(pc + 1))
            self.pc = (pc + disp) & 0xFFFFFFFF
            return
        if op == 0x05:  # BSR.A disp24
            disp = _s24(self._f_le24(pc + 1))
            self._push32((pc + 4) & 0xFFFFFFFF)
            self.pc = (pc + disp) & 0xFFFFFFFF
            return
        if op == 0x06:  # op[0x06]: SUB / CMP / ADD / ... (Wait: 0x06 is 2-op reg/mem)
            self._exec_06(pc)
            return

        # 0x08..0x0F: BRA.S (0x08..0x0F) -> disp3 (3..10)
        if 0x08 <= op <= 0x0F:
            disp = op & 0x7
            if disp < 3:
                disp += 8
            self.pc = (pc + disp) & 0xFFFFFFFF
            return

        # 0x10..0x1F: BEQ.S (0x10..0x17), BNE.S (0x18..0x1F)
        if 0x10 <= op <= 0x1F:
            cond = (op >> 3) & 1  # 0=EQ, 1=NE
            disp = op & 0x7
            if disp < 3:
                disp += 8
            if self._cond_rx(cond):
                self.pc = (pc + disp) & 0xFFFFFFFF
            else:
                self.pc = (pc + 1) & 0xFFFFFFFF
            return

        # 0x20..0x2F: BCnd.B (0x20..0x2D), BRA.B (0x2E), BN.B/reserved (0x2F)
        if 0x20 <= op <= 0x2E:
            cc = op & 0xF
            disp = _s8(self._f8(pc + 1))
            if self._cond_rx(cc):
                self.pc = (pc + disp) & 0xFFFFFFFF
            else:
                self.pc = (pc + 2) & 0xFFFFFFFF
            return

        # 0x38..0x3F: BRA.W (0x38), BSR.W (0x39), BEQ.W (0x3A), BNE.W (0x3B),
        if op == 0x38:  # BRA.W
            disp = _s16(self._f_le16(pc + 1))
            self.pc = (pc + disp) & 0xFFFFFFFF
            return
        if op == 0x39:  # BSR.W
            disp = _s16(self._f_le16(pc + 1))
            self._push32((pc + 3) & 0xFFFFFFFF)
            self.pc = (pc + disp) & 0xFFFFFFFF
            return
        if op == 0x3A:  # BEQ.W
            disp = _s16(self._f_le16(pc + 1))
            self.pc = ((pc + disp) if self._cond_rx(0) else (pc + 3)) & 0xFFFFFFFF
            return
        if op == 0x3B:  # BNE.W
            disp = _s16(self._f_le16(pc + 1))
            self.pc = ((pc + disp) if self._cond_rx(1) else (pc + 3)) & 0xFFFFFFFF
            return
        if 0x3C <= op <= 0x3E:  # MOV.B/W/L #uimm8, dsp5[Rd]
            size = op - 0x3C
            rd, dsp = mov_imm_destination(self._f8(pc + 1), size)
            self._write_sz((self.r[rd] + dsp) & 0xFFFFFFFF, size, self._f8(pc + 2))
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if op == 0x3F:  # RTSD #imm8, Rdest-Rdest2
            b1 = self._f8(pc + 1)
            imm = self._f8(pc + 2) * 4
            r_lo = (b1 >> 4) & 0xF
            r_hi = b1 & 0xF
            self.r[0] = (self.r[0] + imm - (r_hi - r_lo + 1) * 4) & 0xFFFFFFFF
            # Wait: RTSD adds (imm - 4*count) BEFORE popping, or pops then adds?
            # RX Manual: SP = SP + uimm8 * 4 - 4 * n_regs; POPM r_lo-r_hi; RTS!
            # Let's check: PUSHM R6-R10 pushes R10..R6 (R6 at lowest addr).
            # SUB #N, R0 allocates N bytes.
            # RTSD #(N + 4*5), R6-R10: adds N to SP, then pops R6..R10, then pops PC!
            # Wait: if SP was at (frame_bottom), SP + imm8*4 is ABOVE saved regs (at return addr)!
            # So SP + (imm - 4*count) is at R6! Then POP R6..R10 moves SP to return addr, then RTS pops PC!
            for reg in range(r_lo, r_hi + 1):
                self.r[reg] = self._pop32()
            self.pc = self._pop32()
            return

        # 0x40..0x5F: 2-op memory/reg ALU (SUB, CMP, ADD, MUL, AND, OR, MOVU)
        if 0x40 <= op <= 0x5F:
            self._exec_40_5f(pc, op)
            return

        # 0x60..0x6F
        if 0x60 <= op <= 0x6F:
            self._exec_60_6f(pc, op)
            return

        # 0x70..0x7F
        if 0x70 <= op <= 0x7F:
            self._exec_70_7f(pc, op)
            return

        # 0x80..0xBF: MOV / MOVU short-displacement
        if 0x80 <= op <= 0xAF:
            self._exec_80_af(pc, op)
            return
        if 0xB0 <= op <= 0xBF:
            self._exec_b0_bf(pc, op)
            return

        # 0xC0..0xEF: MOV.B/W/L mem<->reg, mem<->mem, etc.
        if 0xC0 <= op <= 0xEF:
            self._exec_c0_ef(pc, op)
            return

        # 0xF0..0xFF
        if 0xF0 <= op <= 0xF2:  # BSET / BCLR #imm3, [Rd]/dsp8[Rd]/dsp16[Rd]
            ld = op & 3
            b1 = self._f8(pc + 1)
            rd = (b1 >> 4) & 0xF
            is_clr = bool(b1 & 0x08)
            bit = b1 & 7
            ea, elen = self._ea_ld(pc + 2, ld, rd, 1)
            val = self.mem.read_u8(ea)
            if is_clr:
                val &= ~(1 << bit)
            else:
                val |= 1 << bit
            self.mem.write_u8(ea, val)
            self.pc = (pc + 2 + elen) & 0xFFFFFFFF
            return

        if 0xF4 <= op <= 0xF6:  # BTST #imm3, [Rd]/dsp8[Rd]/dsp16[Rd]
            ld = op & 3
            b1 = self._f8(pc + 1)
            rd = (b1 >> 4) & 0xF
            bit = b1 & 7
            ea, elen = self._ea_ld(pc + 2, ld, rd, 1)
            val = self.mem.read_u8(ea)
            is_set = bool((val >> bit) & 1)
            self.psw = (self.psw & ~(PSW_C | PSW_Z)) | (PSW_C if is_set else PSW_Z)
            self.pc = (pc + 2 + elen) & 0xFFFFFFFF
            return

        if 0xF8 <= op <= 0xFA:  # MOV.sz #imm, [Rd]/dsp8[Rd]/dsp16[Rd]
            ld = op & 3
            b1 = self._f8(pc + 1)
            rd = (b1 >> 4) & 0xF
            li = (b1 >> 2) & 3
            sz = b1 & 3
            scale = 1 << sz
            ea, elen = self._ea_ld(pc + 2, ld, rd, scale)
            imm, ilen = self._f_imm(pc + 2 + elen, li)
            self._write_sz(ea, sz, imm)
            self.pc = (pc + 2 + elen + ilen) & 0xFFFFFFFF
            return

        if op == 0xFB:  # MOV.L #imm, Rd (0xFB Rd_li ...)
            b1 = self._f8(pc + 1)
            rd = (b1 >> 4) & 0xF
            li = (b1 >> 2) & 0x3
            # Wait: 0xFB | rd[3:0] li[1:0] 10 -> bit 1..0 = 10 (2) for MOV.L!
            # What if bit 1..0 != 2? 00=SUB?, 01=CMP?, 10=MOV.L, 11=MUL?
            # Actually in RX: 0xFB | rd[3:0] li[1:0] op[1:0]:
            # Wait: 0xFB is ALWAYS `MOV.L #imm, Rd` with bits 1..0 = 10 (`li` in 3..2? No: `b1 = (rd << 4) | (li << 2) | 2`, wait: earlier we saw `fb 62 c3 a7 ff 00` -> `b1=0x62` -> `rd=6, lo=2`!).
            # In `fb 62 c3 a7 ff 00`, `li` is `(b1 & 3)`? No, `0x62`: `6` is `R6`, `2` is `0010`!
            # `0xc3 0xa7 0xff 0x00` is 4 bytes (imm32 = 0x00FFA7C3)!
            # So in `0xFB`: `b1` has `rd = (b1 >> 4) & 0xF`, `li = (b1 >> 2) & 0x3` (0 -> 4 bytes!), and `(b1 & 3) == 2`!
            # Wait: what if `b1 & 3` is 0, 1, 3? Let's check: 0xFB is ONLY `MOV.L #imm, Rd` (where bits 1..0 = 2, or bit 3..2 = li, bit 1..0 = 2).
            # Let's also support `0xFA`/`0xF8`/`0xF9` if needed, or check `(b1 & 3)`:
            sub = b1 & 3
            imm, ilen = self._f_imm(pc + 2, li)
            if sub == 2:
                self.r[rd] = imm & 0xFFFFFFFF
                self.pc = (pc + 2 + ilen) & 0xFFFFFFFF
                return
            raise RxTrap(f"Unhandled 0xFB sub={sub} at 0x{pc:08X}")

        if op == 0xFC:
            self._exec_fc(pc)
            return
        if op == 0xFD:
            self._exec_fd(pc)
            return
        if op == 0xFE:
            self._exec_fe(pc)
            return
        if op == 0xFF:
            self._exec_ff(pc)
            return

        raise RxTrap(f"Unhandled opcode 0x{op:02X} at 0x{pc:08X}")

    # -- Sub-decoders ---------------------------------------------------------

    def _exec_06(self, pc: int) -> None:
        b1 = self._f8(pc + 1)
        mi, subop, ld = b1 >> 6, (b1 >> 2) & 15, b1 & 3
        sz = (0, 1, 2, 1)[mi]
        extended = subop == 8
        if extended:
            subop = self._f8(pc + 2)
            if subop not in EXT_ALU or (subop == 2 and mi != 2):
                raise RxTrap(f"Unhandled 0x06 extension 0x{subop:02X} at 0x{pc:08X}")
        length = 4 if extended else 3
        regs = self._f8(pc + length - 1)
        rs, rd = regs >> 4, regs & 15
        ea = None
        if ld == 3:
            val = self.r[rs]
        else:
            ea, n = self._ea_ld(pc + length, ld, rs, 1 << sz)
            val = self._read_sz(ea, sz, signed=mi < 2)
            length += n
        if extended:
            self._extended_alu(subop, rd, val, rs, ea, sz)
        else:
            self._alu_2op(subop, rd, val)
        self.pc = (pc + length) & 0xFFFFFFFF

    def _alu_2op(self, subop: int, rd: int, val: int) -> None:
        if subop == 0x0:  # SUB
            self.r[rd] = self._sub32(self.r[rd], val)
        elif subop == 0x1:  # CMP
            self._sub32(self.r[rd], val)
        elif subop == 0x2:  # ADD
            self.r[rd] = self._add32(self.r[rd], val)
        elif subop == 0x3:  # MUL
            self.r[rd] = (self.r[rd] * val) & 0xFFFFFFFF
        elif subop == 0x4:  # AND
            res = self.r[rd] & val
            self.r[rd] = res
            self._set_zs(res)
        elif subop == 0x5:  # OR
            res = self.r[rd] | val
            self.r[rd] = res
            self._set_zs(res)
        elif subop == 0x6:  # XCHG
            # XCHG mem, Rd or Rs, Rd
            raise RxTrap(f"Unhandled ALU subop XCHG at 0x{self.pc:08X}")
        elif subop == 0x7:  # SBB
            borrow = 0 if (self.psw & PSW_C) else 1
            self.r[rd] = self._sub32(self.r[rd], val, borrow)
        elif subop == 0x8:  # TST (0x06 with subop=8)
            self._set_zs(self.r[rd] & val)
        else:
            raise RxTrap(f"Unhandled 2-op ALU subop=0x{subop:X} at 0x{self.pc:08X}")

    def _exec_40_5f(self, pc: int, op: int) -> None:
        # 0x40..0x5F: 010 subop[2:0] ld[1:0] | rs[3:0] rd[3:0]
        # 0x40..0x43: SUB, 0x44..0x47: CMP, 0x48..0x4B: ADD, 0x4C..0x4F: MUL
        # 0x50..0x53: AND, 0x54..0x57: OR, 0x58..0x5B: MOVU? No:
        # 0x58..0x5B: MOVU.B? Wait: 0x58..0x5B is MOVU.B, 0x5C..0x5F is MOVU.W!
        subop = (op >> 2) & 0x7
        ld = op & 3
        b1 = self._f8(pc + 1)
        rs = (b1 >> 4) & 0xF
        rd = b1 & 0xF
        if subop == 6:  # MOVU.B
            if ld == 3:
                self.r[rd] = self.r[rs] & 0xFF
                self.pc = (pc + 2) & 0xFFFFFFFF
            else:
                ea, elen = self._ea_ld(pc + 2, ld, rs, 1)
                self.r[rd] = self.mem.read_u8(ea)
                self.pc = (pc + 2 + elen) & 0xFFFFFFFF
            return
        if subop == 7:  # MOVU.W
            if ld == 3:
                self.r[rd] = self.r[rs] & 0xFFFF
                self.pc = (pc + 2) & 0xFFFFFFFF
            else:
                ea, elen = self._ea_ld(pc + 2, ld, rs, 2)
                self.r[rd] = self.mem.read_u16(ea)
                self.pc = (pc + 2 + elen) & 0xFFFFFFFF
            return
        if ld == 3:
            val = self.r[rs]
            ilen = 2
        else:
            ea, elen = self._ea_ld(pc + 2, ld, rs, 1)
            val = self.mem.read_u8(ea)
            ilen = 2 + elen
        self._alu_2op(subop, rd, val)
        self.pc = (pc + ilen) & 0xFFFFFFFF

    def _exec_60_6f(self, pc: int, op: int) -> None:
        if op == 0x67:  # RTSD #imm8
            imm = self._f8(pc + 1) * 4
            self.r[0] = (self.r[0] + imm) & 0xFFFFFFFF
            self.pc = self._pop32()
            return
        b1 = self._f8(pc + 1)
        hi = (b1 >> 4) & 0xF
        lo = b1 & 0xF
        if op == 0x60:  # SUB #uimm4, Rd
            self.r[lo] = self._sub32(self.r[lo], hi)
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x61:  # CMP #uimm4, Rd
            self._sub32(self.r[lo], hi)
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x62:  # ADD #uimm4, Rd
            self.r[lo] = self._add32(self.r[lo], hi)
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x63:  # MUL #uimm4, Rd
            self.r[lo] = (self.r[lo] * hi) & 0xFFFFFFFF
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x64:  # AND #uimm4, Rd
            res = self.r[lo] & hi
            self.r[lo] = res
            self._set_zs(res)
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x65:  # OR #uimm4, Rd
            res = self.r[lo] | hi
            self.r[lo] = res
            self._set_zs(res)
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x66:  # MOV.L #uimm4, Rd
            self.r[lo] = hi
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if 0x68 <= op <= 0x6D:
            cnt = ((op & 1) << 4) | hi
            self.r[lo] = self._shift32((op - 0x68) >> 1, self.r[lo], cnt)
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x6E:  # PUSHM r_lo-r_hi
            if pc in self.pushm_trace:
                self.pushm_trace[pc](self.r[0], self.r[1], self.r[2])
            for reg in range(lo, hi - 1, -1):
                self._push32(self.r[reg])
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x6F:  # POPM r_lo-r_hi
            for reg in range(hi, lo + 1):
                self.r[reg] = self._pop32()
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        raise RxTrap(f"Unhandled 0x{op:02X} at 0x{pc:08X}")

    def _exec_70_7f(self, pc: int, op: int) -> None:
        if 0x70 <= op <= 0x73:  # ADD #imm, Rs, Rd
            li = op & 3
            b1 = self._f8(pc + 1)
            rs = (b1 >> 4) & 0xF
            rd = b1 & 0xF
            imm, ilen = self._f_imm(pc + 2, li)
            self.r[rd] = self._add32(self.r[rs], imm)
            self.pc = (pc + 2 + ilen) & 0xFFFFFFFF
            return
        if 0x74 <= op <= 0x77:
            # 0x74..0x77: CMP/MUL/AND/OR #imm, Rd (encoding: 0111 01 li[1:0] | 0 subop[2:0] rd[3:0])
            li = op & 3
            b1 = self._f8(pc + 1)
            sub = (b1 >> 4) & 0xF
            rd = b1 & 0xF
            imm, ilen = self._f_imm(pc + 2, li)
            if sub == 0x0:  # CMP #imm, Rd
                self._sub32(self.r[rd], imm)
            elif sub == 0x1:  # MUL #imm, Rd
                self.r[rd] = (self.r[rd] * imm) & 0xFFFFFFFF
            elif sub == 0x2:  # AND #imm, Rd
                res = self.r[rd] & (imm & 0xFFFFFFFF)
                self.r[rd] = res
                self._set_zs(res)
            elif sub == 0x3:  # OR #imm, Rd
                res = self.r[rd] | (imm & 0xFFFFFFFF)
                self.r[rd] = res
                self._set_zs(res)
            elif sub == 0x4 and li == 1:  # MOV.L #uimm8, Rd (0x75 0x4d only)
                self.r[rd] = self._f8(pc + 2) & 0xFFFFFFFF
            elif sub == 0x5 and li == 1:  # CMP #uimm8, Rd (0x75 0x5d only)
                self._sub32(self.r[rd], self._f8(pc + 2))
            else:
                raise RxTrap(f"Invalid 0x{op:02X} sub=0x{sub:X} at 0x{pc:08X}")
            self.pc = (pc + 2 + ilen) & 0xFFFFFFFF
            return
        if 0x78 <= op <= 0x7D:  # BSET (78-79), BCLR (7A-7B), BTST (7C-7D) #imm5, Rd
            b1 = self._f8(pc + 1)
            imm5 = ((op & 1) << 4) | ((b1 >> 4) & 0xF)
            rd = b1 & 0xF
            kind = (op - 0x78) >> 1
            if kind == 0:  # BSET
                self.r[rd] = (self.r[rd] | (1 << imm5)) & 0xFFFFFFFF
            elif kind == 1:  # BCLR
                self.r[rd] = (self.r[rd] & ~(1 << imm5)) & 0xFFFFFFFF
            else:  # BTST
                is_set = bool((self.r[rd] >> imm5) & 1)
                self.psw = (self.psw & ~(PSW_C | PSW_Z)) | (PSW_C if is_set else PSW_Z)
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x7E:  # 1-op reg: NOT, NEG, ABS, PUSH, POP, etc.
            b1 = self._f8(pc + 1)
            sub = (b1 >> 4) & 0xF
            rd = b1 & 0xF
            if sub == 0x0:  # NOT Rd
                res = (~self.r[rd]) & 0xFFFFFFFF
                self.r[rd] = res
                self._set_zs(res)
            elif sub == 0x1:  # NEG Rd
                self.r[rd] = self._sub32(0, self.r[rd])
            elif sub == 0x2:  # ABS Rd
                sval = _s32(self.r[rd])
                res = (-sval if sval < 0 else sval) & 0xFFFFFFFF
                self.r[rd] = res
                self._set_zs(res)
            elif sub == 0x3:  # SAT Rd
                if (self.psw & PSW_O) and (self.psw & PSW_S):
                    self.r[rd] = 0x7FFFFFFF
                elif (self.psw & PSW_O) and not (self.psw & PSW_S):
                    self.r[rd] = 0x80000000
            elif sub == 0x4:  # RORC Rd
                cin = 1 if (self.psw & PSW_C) else 0
                v = self.r[rd]
                res = ((v >> 1) | (cin << 31)) & 0xFFFFFFFF
                self.psw = (self.psw & ~PSW_C) | (PSW_C if (v & 1) else 0)
                self._set_zs(res)
                self.r[rd] = res
            elif sub == 0x5:  # ROLC Rd
                cin = 1 if (self.psw & PSW_C) else 0
                v = self.r[rd]
                res = ((v << 1) | cin) & 0xFFFFFFFF
                self.psw = (self.psw & ~PSW_C) | (PSW_C if (v & 0x80000000) else 0)
                self._set_zs(res)
                self.r[rd] = res
            elif sub == 0x8:  # PUSH.B
                self.r[0] = (self.r[0] - 4) & 0xFFFFFFFF
                self.mem.write_u8(self.r[0], self.r[rd] & 0xFF)
            elif sub == 0x9:  # PUSH.W
                self.r[0] = (self.r[0] - 4) & 0xFFFFFFFF
                self.mem.write_u16(self.r[0], self.r[rd] & 0xFFFF)
            elif sub == 0xA:  # PUSH.L
                self._push32(self.r[rd])
            elif sub == 0xB:  # POP
                self.r[rd] = self._pop32()
            elif sub == 0xC:  # PUSHC CR
                self._push32(self._read_cr(rd))
            elif sub == 0xE:  # POPC CR
                self._write_cr(rd, self._pop32())
            else:
                raise RxTrap(f"Unhandled 0x7E sub=0x{sub:X} at 0x{pc:08X}")
            self.pc = (pc + 2) & 0xFFFFFFFF
            return
        if op == 0x7F:  # JMP / JSR / BRA.L / BSR.L
            b1 = self._f8(pc + 1)
            sub = (b1 >> 4) & 0xF
            rs = b1 & 0xF
            if sub == 0x0:  # JMP Rs
                self.pc = self.r[rs] & 0xFFFFFFFF
                return
            if sub == 0x1:  # JSR Rs
                self._push32((pc + 2) & 0xFFFFFFFF)
                self.pc = self.r[rs] & 0xFFFFFFFF
                return
            if sub == 0x4:  # BRA.L Rs
                self.pc = (pc + _s32(self.r[rs])) & 0xFFFFFFFF
                return
            if sub == 0x5:  # BSR.L Rs
                self._push32((pc + 2) & 0xFFFFFFFF)
                self.pc = (pc + _s32(self.r[rs])) & 0xFFFFFFFF
                return
            if b1 in (0x80, 0x81, 0x82):  # SUNTIL.B / .W / .L
                sz = b1 - 0x80
                scale = 1 << sz
                cnt = self.r[3] & 0xFFFFFFFF
                s1 = self.r[1] & 0xFFFFFFFF
                target = self.r[2] & ((1 << (8 * scale)) - 1)
                found = False
                while cnt > 0:
                    val = self._read_sz(s1, sz, signed=False)
                    s1 = (s1 + scale) & 0xFFFFFFFF
                    cnt -= 1
                    if val == target:
                        found = True
                        break
                self.r[1], self.r[3] = s1, cnt
                self.psw = (self.psw & ~PSW_Z) | (PSW_Z if found else 0)
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if b1 in (0x84, 0x85, 0x86):  # SWHILE.B / .W / .L
                sz = b1 - 0x84
                scale = 1 << sz
                cnt = self.r[3] & 0xFFFFFFFF
                s1 = self.r[1] & 0xFFFFFFFF
                target = self.r[2] & ((1 << (8 * scale)) - 1)
                mismatch = False
                while cnt > 0:
                    val = self._read_sz(s1, sz, signed=False)
                    s1 = (s1 + scale) & 0xFFFFFFFF
                    cnt -= 1
                    if val != target:
                        mismatch = True
                        break
                self.r[1], self.r[3] = s1, cnt
                self.psw = (self.psw & ~PSW_Z) | (PSW_Z if not mismatch else 0)
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if b1 == 0x83:  # SCMPU
                cnt = self.r[3] & 0xFFFFFFFF
                s1 = self.r[1] & 0xFFFFFFFF
                s2 = self.r[2] & 0xFFFFFFFF
                c_flag, z_flag = True, True
                while cnt > 0:
                    b_a = self.mem.read_u8(s1)
                    b_b = self.mem.read_u8(s2)
                    s1 = (s1 + 1) & 0xFFFFFFFF
                    s2 = (s2 + 1) & 0xFFFFFFFF
                    cnt -= 1
                    if b_a != b_b:
                        z_flag = False
                        c_flag = b_a >= b_b
                        break
                    if b_a == 0:
                        break
                self.r[1], self.r[2], self.r[3] = s1, s2, cnt
                self.psw = (self.psw & ~(PSW_C | PSW_Z)) | (PSW_C if c_flag else 0) | (PSW_Z if z_flag else 0)
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if b1 == 0x87:  # SMOVU (copy until NUL or R3==0)
                cnt = self.r[3] & 0xFFFFFFFF
                src = self.r[2] & 0xFFFFFFFF
                dst = self.r[1] & 0xFFFFFFFF
                while cnt > 0:
                    ch = self.mem.read_u8(src)
                    self.mem.write_u8(dst, ch)
                    src = (src + 1) & 0xFFFFFFFF
                    dst = (dst + 1) & 0xFFFFFFFF
                    cnt -= 1
                    if ch == 0:
                        break
                self.r[1], self.r[2], self.r[3] = dst, src, cnt
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if b1 in (0x88, 0x89, 0x8A):  # SSTR.B / SSTR.W / SSTR.L
                sz = b1 - 0x88
                cnt = self.r[3] & 0xFFFFFFFF
                val = self.r[2]
                dst = self.r[1] & 0xFFFFFFFF
                scale = 1 << sz
                if cnt > 0x1000000:
                    raise RxTrap(f"SSTR count too large: 0x{cnt:X} at 0x{pc:08X}")
                if cnt:
                    buf, off = self.mem._resolve(dst, cnt * scale, write=True)
                    if buf is not None:
                        if sz == 0:
                            buf[off : off + cnt] = bytes([val & 0xFF]) * cnt
                        elif sz == 1:
                            buf[off : off + cnt * 2] = bytes([(val >> 8) & 0xFF, val & 0xFF]) * cnt
                        else:
                            buf[off : off + cnt * 4] = val.to_bytes(4, "big") * cnt
                    elif cnt * scale <= 0x10000:
                        if sz == 0:
                            self.mem.write_bytes(dst, bytes([val & 0xFF]) * cnt)
                        elif sz == 1:
                            self.mem.write_bytes(dst, bytes([(val >> 8) & 0xFF, val & 0xFF]) * cnt)
                        else:
                            self.mem.write_bytes(dst, val.to_bytes(4, "big") * cnt)
                    dst = (dst + cnt * scale) & 0xFFFFFFFF
                self.r[1] = dst
                self.r[3] = 0
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if b1 == 0x8F:  # SMOVF
                cnt = self.r[3] & 0xFFFFFFFF
                src = self.r[2] & 0xFFFFFFFF
                dst = self.r[1] & 0xFFFFFFFF
                if cnt > 0x1000000:
                    raise RxTrap(f"SMOVF count too large: 0x{cnt:X} at 0x{pc:08X}")
                if cnt:
                    if 0 < (dst - src) & 0xFFFFFFFF < cnt:
                        # Forward copies can read bytes written earlier in this instruction.
                        for i in range(cnt):
                            self.mem.write_u8((dst + i) & 0xFFFFFFFF, self.mem.read_u8((src + i) & 0xFFFFFFFF))
                    else:
                        self.mem.write_bytes(dst, self.mem.read_bytes(src, cnt))
                    dst = (dst + cnt) & 0xFFFFFFFF
                    src = (src + cnt) & 0xFFFFFFFF
                self.r[1] = dst
                self.r[2] = src
                self.r[3] = 0
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if b1 == 0x8B:  # SMOVB
                cnt = self.r[3] & 0xFFFFFFFF
                src = self.r[2] & 0xFFFFFFFF
                dst = self.r[1] & 0xFFFFFFFF
                for _ in range(cnt):
                    self.mem.write_u8(dst, self.mem.read_u8(src))
                    dst = (dst - 1) & 0xFFFFFFFF
                    src = (src - 1) & 0xFFFFFFFF
                self.r[1] = dst
                self.r[2] = src
                self.r[3] = 0
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if sub == 0xA:  # SETPSW
                bit = b1 & 0xF
                if bit == 0x8:  # I
                    self.psw |= PSW_I
                elif bit == 0x9:  # U
                    self._write_cr(0, self.psw | PSW_U)
                elif bit == 0x0:  # C
                    self.psw |= PSW_C
                elif bit == 0x1:  # Z
                    self.psw |= PSW_Z
                elif bit == 0x2:  # S
                    self.psw |= PSW_S
                elif bit == 0x3:  # O
                    self.psw |= PSW_O
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if sub == 0xB:  # CLRPSW
                bit = b1 & 0xF
                if bit == 0x8:  # I
                    self.psw &= ~PSW_I
                elif bit == 0x9:  # U
                    self._write_cr(0, self.psw & ~PSW_U)
                elif bit == 0x0:  # C
                    self.psw &= ~PSW_C
                elif bit == 0x1:  # Z
                    self.psw &= ~PSW_Z
                elif bit == 0x2:  # S
                    self.psw &= ~PSW_S
                elif bit == 0x3:  # O
                    self.psw &= ~PSW_O
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            if b1 == 0x95:  # RTE
                new_pc = self._pop32()
                new_psw = self._pop32()
                self.pc = new_pc
                self._write_cr(0, new_psw)
                return
            if b1 == 0x96:  # WAIT
                self.psw |= PSW_I
                self.waiting = True
                self.pc = (pc + 2) & 0xFFFFFFFF
                return
            raise RxTrap(f"Unhandled 0x7F sub=0x{sub:X} at 0x{pc:08X}")
        raise RxTrap(f"Unhandled 0x{op:02X} at 0x{pc:08X}")

    def _exec_80_af(self, pc: int, op: int) -> None:
        # 0x80..0x8F: MOV.B Rs, dsp5[Rd] (0x80..0x87) / dsp5[Rs], Rd (0x88..0x8F)
        # 0x90..0x9F: MOV.W Rs, dsp5[Rd] (0x90..0x97) / dsp5[Rs], Rd (0x98..0x9F)
        # 0xA0..0xAF: MOV.L Rs, dsp5[Rd] (0xA0..0xA7) / dsp5[Rs], Rd (0xA8..0xAF)
        sz = (op >> 4) - 8  # 0=B, 1=W, 2=L
        scale = 1 << sz
        is_load = bool(op & 0x08)
        b1 = self._f8(pc + 1)
        # Let's be exact:
        # Byte 0: 10 sz[1:0] dir[1] d[4] d[2:0]? No:
        # Byte 0: 1 0 sz[1:0] dir d[4] d[3] d[2]? Wait:
        # In RX: 10 sz[1:0] dir d4 d3 | d2? No, op has 3 bits for d: op[2:0] = d4, d3, d2?
        # Byte 1: d1[1] d0[1] rs[2:0] rd[2:0] -> 3-bit registers R0..R7!
        # Let's check! In `10 sz dir d4 d3 d2 | d1 d0 rs[2:0] rd[2:0]`:
        # dsp5 = ((op & 0x07) << 2) | ((b1 >> 6) & 0x03)
        # Wait: in `MOV.B/W/L Rs, dsp:5[Rd]`: rs = (b1 >> 3) & 7, rd = b1 & 7?
        # OR rd = (b1 >> 3) & 7, rs = b1 & 7?
        # Let's verify against RX manual:
        # Store (dir=0): `MOV.sz Rs, dsp:5[Rd]` -> bits 5..3 = Rd, bits 2..0 = Rs?
        # Load (dir=1): `MOV.sz dsp:5[Rs], Rd` -> bits 5..3 = Rs, bits 2..0 = Rd!
        # WAIT: Let's verify on `draw_text` or `pixel_writer` in `component1.bin`!
        dsp = (((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * scale
        r_hi = (b1 >> 4) & 0x7
        r_lo = b1 & 0x7
        if is_load:
            # MOV dsp[Rs], Rd -> Rs = r_hi, Rd = r_lo
            self.r[r_lo] = self._read_sz(self.r[r_hi] + dsp, sz, signed=True)
        else:
            # MOV Rs, dsp[Rd] -> Rs = r_lo, Rd = r_hi? Wait: let's check both!
            # In RX manual:
            # 10 sz 0 d4 d3 d2 | d1 d0 rd2 rd1 rd0 rs2 rs1 rs0 -> Rd is bits 5..3, Rs is bits 2..0!
            # Wait: `r_hi` = Rd, `r_lo` = Rs!
            self._write_sz(self.r[r_hi] + dsp, sz, self.r[r_lo])
        self.pc = (pc + 2) & 0xFFFFFFFF

    def _exec_b0_bf(self, pc: int, op: int) -> None:
        # 0xB0..0xB7: MOVU.B dsp5[Rs], Rd
        # 0xB8..0xBF: MOVU.W dsp5[Rs], Rd
        sz = 1 if (op & 0x08) else 0
        scale = 1 << sz
        b1 = self._f8(pc + 1)
        dsp = (((op & 0x07) << 2) | ((b1 >> 6) & 0x02) | ((b1 >> 3) & 0x01)) * scale
        rs = (b1 >> 4) & 0x7
        rd = b1 & 0x7
        self.r[rd] = self._read_sz(self.r[rs] + dsp, sz, signed=False)
        self.pc = (pc + 2) & 0xFFFFFFFF

    def _exec_c0_ef(self, pc: int, op: int) -> None:
        sz = (op >> 4) - 0xC
        scale = 1 << sz
        ldd = (op >> 2) & 3
        lds = op & 3
        b1 = self._f8(pc + 1)
        if lds == 3 and ldd != 3:
            rd = (b1 >> 4) & 0xF
            rs = b1 & 0xF
        else:
            rs = (b1 >> 4) & 0xF
            rd = b1 & 0xF
        pos = pc + 2
        mem = self.mem
        r = self.r
        if lds == 3:
            val = r[rs]
            if sz == 0:
                val = (val & 0xFF) - 256 if (val & 0x80) else (val & 0xFF)
                val &= 0xFFFFFFFF
            elif sz == 1:
                val = (val & 0xFFFF) - 65536 if (val & 0x8000) else (val & 0xFFFF)
                val &= 0xFFFFFFFF
        else:
            if lds == 0:
                ea_s = r[rs]
            elif lds == 1:
                ea_s = (r[rs] + self._f8(pos) * scale) & 0xFFFFFFFF
                pos += 1
            else:
                ea_s = (r[rs] + self._f_le16(pos) * scale) & 0xFFFFFFFF
                pos += 2
            if sz == 2:
                val = mem.read_u32(ea_s)
            elif sz == 0:
                v = mem.read_u8(ea_s)
                val = (v - 256) & 0xFFFFFFFF if (v & 0x80) else v
            else:
                v = mem.read_u16(ea_s)
                val = (v - 65536) & 0xFFFFFFFF if (v & 0x8000) else v
        if ldd == 3:
            r[rd] = val & 0xFFFFFFFF
        else:
            if ldd == 0:
                ea_d = r[rd]
            elif ldd == 1:
                ea_d = (r[rd] + self._f8(pos) * scale) & 0xFFFFFFFF
                pos += 1
            else:
                ea_d = (r[rd] + self._f_le16(pos) * scale) & 0xFFFFFFFF
                pos += 2
            if sz == 2:
                mem.write_u32(ea_d, val)
            elif sz == 0:
                mem.write_u8(ea_d, val)
            else:
                mem.write_u16(ea_d, val)
        self.pc = pos & 0xFFFFFFFF

    def _float_op(self, op: int, rd: int, src: int) -> None:
        """Finite single-precision operations used during clock setup, without FPSW."""
        if op in (0x11, 0x15):  # ITOF / UTOF
            result = float(_s32(src) if op == 0x11 else src)
        elif op in (0x25, 0x29):  # FTOI / FTOU
            b = _F32_UNPACK(_U32_PACK(src & 0xFFFFFFFF))[0]
            if not math.isfinite(b):
                raise RxTrap(f"Unsupported float operation 0x{op:X} at 0x{self.pc:08X}")
            res = int(b) & 0xFFFFFFFF
            self.r[rd] = res
            self._set_zs(res)
            return
        else:
            a = _F32_UNPACK(_U32_PACK(self.r[rd] & 0xFFFFFFFF))[0]
            b = _F32_UNPACK(_U32_PACK(src & 0xFFFFFFFF))[0]
            if op == 0x21:  # FCMP
                self.psw &= ~(PSW_S | PSW_Z | PSW_O)
                if math.isnan(a) or math.isnan(b):
                    self.psw |= PSW_O
                elif a == b:
                    self.psw |= PSW_Z
                elif a < b:
                    self.psw |= PSW_S
                return
            if op == 0x22:
                result = a + b
            elif op == 0x23:
                result = a * b
            elif op == 0x24 and b != 0:
                result = a / b
            else:
                raise RxTrap(f"Unsupported float operation 0x{op:X} at 0x{self.pc:08X}")
        try:
            res = _U32_UNPACK(_F32_PACK(result))[0]
        except OverflowError as exc:
            raise RxTrap(f"Float overflow at 0x{self.pc:08X}") from exc
        self.r[rd] = res
        self._set_zs(res)

    def _divu32(self, rd: int, divisor: int) -> None:
        if divisor == 0:
            # RXv2 leaves the destination undefined. Model a zero quotient.
            self.r[rd] = 0
            self.psw |= PSW_O
        else:
            self.r[rd] = (self.r[rd] & 0xFFFFFFFF) // divisor
            self.psw &= ~PSW_O

    def _div32(self, rd: int, val: int) -> None:
        dividend, divisor = _s32(self.r[rd]), _s32(val)
        if divisor == 0 or (dividend == -0x80000000 and divisor == -1):
            self.psw |= PSW_O
        else:
            quotient = abs(dividend) // abs(divisor)
            if (dividend < 0) != (divisor < 0):
                quotient = -quotient
            self.r[rd] = quotient & 0xFFFFFFFF
            self.psw &= ~PSW_O

    def _extended_alu(self, subop: int, rd: int, val: int, rs: int, ea: int | None, sz: int) -> None:
        if subop == 0:  # SBB
            self.r[rd] = self._sub32(self.r[rd], val, int(not (self.psw & PSW_C)))
        elif subop == 2:  # ADC
            self.r[rd] = self._add32(self.r[rd], val, self.psw & PSW_C)
        elif subop == 0x04:  # MAX (0xFC 0x10..0x13)
            if _s32(val) > _s32(self.r[rd]):
                self.r[rd] = val & 0xFFFFFFFF
        elif subop == 0x05:  # MIN (0xFC 0x14..0x17)
            if _s32(val) < _s32(self.r[rd]):
                self.r[rd] = val & 0xFFFFFFFF
        elif subop == 0x06:  # EMUL (signed 32x32 -> 64 in Rd:Rd+1)
            res = _s32(self.r[rd]) * _s32(val)
            self.r[rd] = res & 0xFFFFFFFF
            self.r[(rd + 1) & 0xF] = (res >> 32) & 0xFFFFFFFF
        elif subop == 0x07:  # EMULU (unsigned 32x32 -> 64 in Rd:Rd+1)
            res = (self.r[rd] & 0xFFFFFFFF) * (val & 0xFFFFFFFF)
            self.r[rd] = res & 0xFFFFFFFF
            self.r[(rd + 1) & 0xF] = (res >> 32) & 0xFFFFFFFF
        elif subop == 0x08:  # DIV
            self._div32(rd, val)
        elif subop == 0x09:  # DIVU
            self._divu32(rd, val)
        elif subop == 0x0C:  # TST
            self._set_zs(self.r[rd] & val)
        elif subop == 0x0D:  # XOR (0xFC 0x34..0x37)
            res = self.r[rd] ^ val
            self.r[rd] = res
            self._set_zs(res)
        elif subop == 0x10:  # XCHG
            tmp = self.r[rd]
            if ea is None:
                self.r[rs] = tmp
            else:
                self._write_sz(ea, sz, tmp)
            self.r[rd] = val
        elif subop in (0x11, 0x15):
            self._float_op(subop, rd, val)
        else:
            raise RxTrap(f"Unhandled ALU extension 0x{subop:X} at 0x{self.pc:08X}")

    def _exec_fc(self, pc: int) -> None:
        b1 = self._f8(pc + 1)
        b2 = self._f8(pc + 2)
        subop, ld = b1 >> 2, b1 & 3
        rs, rd = b2 >> 4, b2 & 15
        ilen = 3
        ea = None
        if 0x18 <= subop <= 0x1B:
            # Bit operations encode the destination in the high nibble.
            rd, rs = rs, rd
            bit = self.r[rs] & (31 if ld == 3 else 7)
            if ld == 3:
                val = self.r[rd]
            else:
                ea, n = self._ea_ld(pc + 3, ld, rd, 1)
                ilen += n
                val = self.mem.read_u8(ea)
            mask = 1 << bit
            if subop == 0x1A:  # BTST
                self.psw = (self.psw & ~(PSW_C | PSW_Z)) | (PSW_C if val & mask else PSW_Z)
            else:
                if subop == 0x18:
                    val |= mask
                elif subop == 0x19:
                    val &= ~mask
                else:
                    val ^= mask
                if ea is None:
                    self.r[rd] = val
                else:
                    self.mem.write_u8(ea, val)
            self.pc = (pc + ilen) & 0xFFFFFFFF
            return
        if subop >= 0x34:
            self._exec_fc_condition(pc, subop, ld, rs, rd)
            return

        sz = 0 if subop in EXT_ALU else 2
        if ld == 3:
            val = self.r[rs]
        else:
            ea, n = self._ea_ld(pc + 3, ld, rs, 1 << sz)
            ilen += n
            val = self._read_sz(ea, sz, signed=False)
        if subop in EXT_ALU and (ld == 3 or subop not in (0, 2)):
            self._extended_alu(subop, rd, val, rs, ea, sz)
        elif b1 == 0x07:  # NEG
            self.r[rd] = self._sub32(0, val)
        elif b1 == 0x0F:  # ABS
            self.r[rd] = abs(_s32(val))
        elif subop == 0x0E:  # NOT
            self.r[rd] = (~val) & 0xFFFFFFFF
            self._set_zs(self.r[rd])
        elif subop == 0x12:  # STZ (0xFC 0x48..0x4B): Z 置位时写 Rs
            if self.psw & PSW_Z:
                self.r[rd] = val & 0xFFFFFFFF
        elif subop == 0x13:  # STNZ (0xFC 0x4C..0x4F): Z 清零时写 Rs
            if not (self.psw & PSW_Z):
                self.r[rd] = val & 0xFFFFFFFF
        elif b1 == 0x57 or subop in (0x21, 0x22, 0x23, 0x24, 0x25, 0x29):
            self._float_op(subop, rd, val)
        else:
            raise RxTrap(f"Unhandled 0xFC b1=0x{b1:02X} at 0x{pc:08X}")
        self.pc = (pc + ilen) & 0xFFFFFFFF

    def _exec_fc_condition(self, pc: int, subop: int, ld: int, dest: int, cc: int) -> None:
        if 0x34 <= subop <= 0x36:  # SCCnd
            sz = subop - 0x34
            res = 1 if self._cond_rx(cc) else 0
            if ld == 3:
                if sz == 0:
                    self.r[dest] = (self.r[dest] & 0xFFFFFF00) | res
                elif sz == 1:
                    self.r[dest] = (self.r[dest] & 0xFFFF0000) | res
                else:
                    self.r[dest] = res
                ilen = 3
            else:
                ea, elen = self._ea_ld(pc + 3, ld, dest, 1 << sz)
                self._write_sz(ea, sz, res)
                ilen = 3 + elen
        elif 0x38 <= subop <= 0x3F:  # BMCnd #bit3, [Rd]/dsp[Rd] (0xFC 0xE0..0xFF)
            bit = subop & 7
            ea_b, elen = self._ea_ld(pc + 3, ld, dest, 1)
            cur = self.mem.read_u8(ea_b)
            if cc == 0xF:  # BNOT
                cur ^= 1 << bit
            elif self._cond_rx(cc):
                cur |= 1 << bit
            else:
                cur &= ~(1 << bit)
            self.mem.write_u8(ea_b, cur)
            ilen = 3 + elen
        else:
            raise RxTrap(f"Unhandled 0xFC subop=0x{subop:02X} at 0x{pc:08X}")
        self.pc = (pc + ilen) & 0xFFFFFFFF

    def _exec_fd(self, pc: int) -> None:
        b1 = self._f8(pc + 1)
        b2 = self._f8(pc + 2)
        if 0xE0 <= b1 <= 0xFF:  # BMCnd #bit, Rd (cc=0xF -> BNOT #bit, Rd)
            bit = b1 & 0x1F
            rd = b2 & 0xF
            cc = (b2 >> 4) & 0xF
            if cc == 0xF:
                self.r[rd] = (self.r[rd] ^ (1 << bit)) & 0xFFFFFFFF
            elif self._cond_rx(cc):
                self.r[rd] = (self.r[rd] | (1 << bit)) & 0xFFFFFFFF
            else:
                self.r[rd] = (self.r[rd] & ~(1 << bit)) & 0xFFFFFFFF
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if 0x6C <= b1 <= 0x6F:  # ROTR / ROTL #imm, Rd
            cnt = ((b1 & 1) << 4) | ((b2 >> 4) & 0xF)
            rd = b2 & 0xF
            val = self.r[rd] & 0xFFFFFFFF
            if cnt == 0:
                res = val
                c = self.psw & PSW_C
            elif b1 < 0x6E:  # ROTR
                res = ((val >> cnt) | (val << (32 - cnt))) & 0xFFFFFFFF
                c = (res >> 31) & 1
            else:  # ROTL
                res = ((val << cnt) | (val >> (32 - cnt))) & 0xFFFFFFFF
                c = res & 1
            self.r[rd] = res
            self._set_zs(res)
            if c:
                self.psw |= PSW_C
            else:
                self.psw &= ~PSW_C
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if b1 == 0x6A:  # MVFC CR, Rd
            cr = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            self.r[rd] = self._read_cr(cr)
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if b1 == 0x68:  # MVTC Rs, CR
            rs = (b2 >> 4) & 0xF
            cr = b2 & 0xF
            self._write_cr(cr, self.r[rs])
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if b1 in (0x38, 0x39):  # MOVU.B/W [Rs+], Rd
            sz = b1 - 0x38
            rs = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            self.r[rd] = self._read_sz(self.r[rs], sz, signed=False)
            self.r[rs] = (self.r[rs] + (1 << sz)) & 0xFFFFFFFF
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if 0x80 <= b1 <= 0xDF:  # 3-op shifts with #imm5: SHLR / SHAR / SHLL
            cnt = b1 & 0x1F
            rs = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            self.r[rd] = self._shift32((b1 - 0x80) >> 5, self.r[rs], cnt)
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if b1 == 0x72 and (b2 >> 4) in (1, 2, 3):
            self._float_op(0x20 + (b2 >> 4), b2 & 15, self._f_le32(pc + 3))
            self.pc = (pc + 7) & 0xFFFFFFFF
            return
        # 0xFD 0x17 / 0xFD 0x1F: ACC move (MVTACHI/MVTACLO, MVFACHI/MVFACMI/MVFACLO)
        if b1 == 0x17:
            sub = (b2 >> 4) & 0xF
            rs = b2 & 0xF
            if sub == 0:  # MVTACHI
                self.acc = (self.acc & 0xFFFFFFFF) | ((self.r[rs] & 0xFFFFFFFF) << 32)
            elif sub == 1:  # MVTACLO
                self.acc = (self.acc & 0xFFFFFFFF00000000) | (self.r[rs] & 0xFFFFFFFF)
            else:
                raise RxTrap(f"Unhandled 0xFD 0x17 sub=0x{sub:X} at 0x{pc:08X}")
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if b1 == 0x1F:
            sub = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            if sub == 0:  # MVFACHI
                self.r[rd] = (self.acc >> 32) & 0xFFFFFFFF
            elif sub == 1:  # MVFACLO
                self.r[rd] = self.acc & 0xFFFFFFFF
            elif sub == 2:  # MVFACMI
                self.r[rd] = (self.acc >> 16) & 0xFFFFFFFF
            else:
                raise RxTrap(f"Unhandled 0xFD 0x1F sub=0x{sub:X} at 0x{pc:08X}")
            self.pc = (pc + 3) & 0xFFFFFFFF
            return

        # 0xFD 0x20..0x2F: post-increment / pre-decrement MOV.B/W/L
        # bit3: 0=store, 1=load; bit2: 0=[R+], 1=[-R]; bits1..0: sz
        if 0x20 <= b1 <= 0x22:  # MOV.sz Rs, [Rd+]
            sz = b1 - 0x20
            rd = (b2 >> 4) & 0xF
            rs = b2 & 0xF
            self._write_sz(self.r[rd], sz, self.r[rs])
            self.r[rd] = (self.r[rd] + (1 << sz)) & 0xFFFFFFFF
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if 0x24 <= b1 <= 0x26:  # MOV.sz Rs, [-Rd]
            sz = b1 - 0x24
            rd = (b2 >> 4) & 0xF
            rs = b2 & 0xF
            self.r[rd] = (self.r[rd] - (1 << sz)) & 0xFFFFFFFF
            self._write_sz(self.r[rd], sz, self.r[rs])
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if 0x28 <= b1 <= 0x2A:  # MOV.sz [Rs+], Rd
            sz = b1 - 0x28
            rs = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            self.r[rd] = self._read_sz(self.r[rs], sz, signed=True)
            self.r[rs] = (self.r[rs] + (1 << sz)) & 0xFFFFFFFF
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if 0x2C <= b1 <= 0x2E:  # MOV.sz [-Rs], Rd
            sz = b1 - 0x2C
            rs = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            self.r[rs] = (self.r[rs] - (1 << sz)) & 0xFFFFFFFF
            self.r[rd] = self._read_sz(self.r[rs], sz, signed=True)
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if b1 in (0x3C, 0x3D):  # MOVU.B/W [-Rs], Rd
            sz = b1 - 0x3C
            rs = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            self.r[rs] = (self.r[rs] - (1 << sz)) & 0xFFFFFFFF
            self.r[rd] = self._read_sz(self.r[rs], sz, signed=False)
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if 0x70 <= b1 <= 0x7F and (b1 & 0x03) in (0, 3):
            li = (b1 >> 2) & 3
            imm, ilen = self._f_imm(pc + 3, li)
            if (b1 & 0x03) == 3:  # MVTC #imm, CR (high nibble of b2 must be 0)
                if (b2 >> 4) != 0:
                    raise RxTrap(f"Invalid/unhandled 0xFD 0x{b1:02X} b2=0x{b2:02X} at 0x{pc:08X}")
                cr = b2 & 0xF
                self._write_cr(cr, imm & 0xFFFFFFFF)
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            op_hi = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            if op_hi == 0x2:  # ADC #imm, Rd
                self.r[rd] = self._add32(self.r[rd], imm & 0xFFFFFFFF, self.psw & PSW_C)
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0x4:  # MAX #imm, Rd
                if imm > _s32(self.r[rd]):
                    self.r[rd] = imm & 0xFFFFFFFF
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0x5:  # MIN #imm, Rd
                if imm < _s32(self.r[rd]):
                    self.r[rd] = imm & 0xFFFFFFFF
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0x6:  # EMUL #imm, Rd
                res = _s32(self.r[rd]) * imm
                self.r[rd] = res & 0xFFFFFFFF
                self.r[(rd + 1) & 0xF] = (res >> 32) & 0xFFFFFFFF
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0x7:  # EMULU #imm, Rd
                uimm = self._f8(pc + 3) if li == 1 else (imm & 0xFFFFFFFF)
                res = (self.r[rd] & 0xFFFFFFFF) * uimm
                self.r[rd] = res & 0xFFFFFFFF
                self.r[(rd + 1) & 0xF] = (res >> 32) & 0xFFFFFFFF
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0x8:  # DIV #imm, Rd
                self._div32(rd, imm)
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0x9:  # DIVU #imm, Rd
                uimm = self._f8(pc + 3) if li == 1 else (imm & 0xFFFFFFFF)
                self._divu32(rd, uimm)
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0xC:  # TST #imm, Rd
                uimm = self._f8(pc + 3) if li == 1 else (imm & 0xFFFFFFFF)
                self._set_zs(self.r[rd] & uimm)
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0xD:  # XOR #imm, Rd
                uimm = self._f8(pc + 3) if li == 1 else (imm & 0xFFFFFFFF)
                res = self.r[rd] ^ uimm
                self.r[rd] = res
                self._set_zs(res)
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0xE:  # STZ #imm, Rd
                if self.psw & PSW_Z:
                    self.r[rd] = imm & 0xFFFFFFFF
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
            if op_hi == 0xF:  # STNZ #imm, Rd
                if not (self.psw & PSW_Z):
                    self.r[rd] = imm & 0xFFFFFFFF
                self.pc = (pc + 3 + ilen) & 0xFFFFFFFF
                return
        # Shifts/rotates with register count:
        # 0xFD 0x60: SHLR Rs, Rd; 0xFD 0x61: SHAR Rs, Rd; 0xFD 0x62: SHLL Rs, Rd
        # 0xFD 0x64: ROTR Rs, Rd; 0xFD 0x66: ROTL Rs, Rd
        # 0xFD 0x65: REVW Rs, Rd; 0xFD 0x67: REVL Rs, Rd
        if b1 in (0x60, 0x61, 0x62, 0x64, 0x65, 0x66, 0x67):
            rs = (b2 >> 4) & 0xF
            rd = b2 & 0xF
            cnt = self.r[rs] & 0x1F
            if b1 <= 0x62:
                self.r[rd] = self._shift32(b1 - 0x60, self.r[rd], cnt)
            elif b1 in (0x64, 0x66):  # ROTR / ROTL
                v = self.r[rd]
                left = cnt if b1 == 0x66 else (-cnt & 31)
                res = ((v << left) | (v >> (32 - left))) & 0xFFFFFFFF
                carry = res & 1 if b1 == 0x66 else res >> 31
                self.psw = (self.psw & ~PSW_C) | carry
                self._set_zs(res)
                self.r[rd] = res
            elif b1 == 0x65:  # REVW
                v = self.r[rs] & 0xFFFFFFFF
                self.r[rd] = ((v & 0x00FF00FF) << 8) | ((v & 0xFF00FF00) >> 8)
            elif b1 == 0x67:  # REVL
                v = self.r[rs] & 0xFFFFFFFF
                self.r[rd] = (
                    ((v & 0xFF) << 24)
                    | ((v & 0xFF00) << 8)
                    | ((v & 0xFF0000) >> 8)
                    | ((v >> 24) & 0xFF)
                )
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        # SCCnd 在 0xFC 上（见 _exec_fc）；`0xFD 0xD0..0xDF` 不是 SCCnd，而是
        # `SHLL #imm5, Rs, Rd`（imm = 16..31），由下面的 0x80..0xDF 分支处理。

        raise RxTrap(f"Unhandled 0xFD b1=0x{b1:02X} b2=0x{b2:02X} at 0x{pc:08X}")

    def _exec_fe(self, pc: int) -> None:
        # 0xFE: 3-byte [Ri, Rb] indexed addressing
        # Byte 1: op[3:0] ri[3:0]
        # Byte 2: rb[3:0] rd[3:0]
        b1 = self._f8(pc + 1)
        b2 = self._f8(pc + 2)
        op = (b1 >> 4) & 0xF
        ri = b1 & 0xF
        rb = (b2 >> 4) & 0xF
        rd = b2 & 0xF
        if op in (0x0, 0x1, 0x2):  # MOV.B/W/L Rs, [Ri, Rb]
            sz = op
            ea = ((self.r[ri] << sz) + self.r[rb]) & 0xFFFFFFFF
            self._write_sz(ea, sz, self.r[rd])
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if op in (0x4, 0x5, 0x6):  # MOV.B/W/L [Ri, Rb], Rd
            sz = op - 4
            ea = ((self.r[ri] << sz) + self.r[rb]) & 0xFFFFFFFF
            self.r[rd] = self._read_sz(ea, sz, signed=True)
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        if op in (0xC, 0xD):  # MOVU.B/W [Ri, Rb], Rd
            sz = op - 0xC
            ea = ((self.r[ri] << sz) + self.r[rb]) & 0xFFFFFFFF
            self.r[rd] = self._read_sz(ea, sz, signed=False)
            self.pc = (pc + 3) & 0xFFFFFFFF
            return
        raise RxTrap(f"Unhandled 0xFE b1=0x{b1:02X} b2=0x{b2:02X} at 0x{pc:08X}")

    def _exec_ff(self, pc: int) -> None:
        # 0xFF: 3-operand reg instructions
        # Byte 1: subop[3:0] rd[3:0]
        # Byte 2: rs1[3:0] rs2[3:0]
        b1 = self._f8(pc + 1)
        b2 = self._f8(pc + 2)
        sub = (b1 >> 4) & 0xF
        rd = b1 & 0xF
        rs1 = (b2 >> 4) & 0xF
        rs2 = b2 & 0xF
        if sub == 0x0:  # SUB Rs, Rs2, Rd (Rd = Rs2 - Rs; rs1=Rs, rs2=Rs2)
            self.r[rd] = self._sub32(self.r[rs2], self.r[rs1])
        elif sub == 0x2:  # ADD Rs2, Rs1, Rd (Rd = Rs1 + Rs2)
            self.r[rd] = self._add32(self.r[rs1], self.r[rs2])
        elif sub == 0x3:  # MUL Rs2, Rs1, Rd
            self.r[rd] = (self.r[rs1] * self.r[rs2]) & 0xFFFFFFFF
        elif sub == 0x4:  # AND Rs2, Rs1, Rd
            res = self.r[rs1] & self.r[rs2]
            self.r[rd] = res
            self._set_zs(res)
        elif sub == 0x5:  # OR Rs2, Rs1, Rd
            res = self.r[rs1] | self.r[rs2]
            self.r[rd] = res
            self._set_zs(res)
        else:
            raise RxTrap(f"Unhandled 0xFF sub=0x{sub:X} at 0x{pc:08X}")
        self.pc = (pc + 3) & 0xFFFFFFFF

    def _read_cr(self, cr: int) -> int:
        if cr == 0:
            return self.psw
        if cr == 2:
            return self.r[0] if (self.psw & PSW_U) else self.usp
        if cr == 3:
            return self.fpsw
        if cr == 8:
            return self.bpsw
        if cr == 9:
            return self.bpc
        if cr == 10:
            return self.isp if (self.psw & PSW_U) else self.r[0]
        if cr == 11:
            return self.fintv
        if cr == 12:
            return self.intb
        return 0

    def _write_cr(self, cr: int, val: int) -> None:
        val &= 0xFFFFFFFF
        if cr == 0:
            old_u = bool(self.psw & PSW_U)
            new_u = bool(val & PSW_U)
            if old_u != new_u:
                if old_u:
                    self.usp = self.r[0]
                    self.r[0] = self.isp
                else:
                    self.isp = self.r[0]
                    self.r[0] = self.usp
            self.psw = val
        elif cr == 2:
            self.usp = val
            if self.psw & PSW_U:
                self.r[0] = val
        elif cr == 3:
            self.fpsw = val
        elif cr == 8:
            self.bpsw = val
        elif cr == 9:
            self.bpc = val
        elif cr == 10:
            self.isp = val
            if not (self.psw & PSW_U):
                self.r[0] = val
        elif cr == 11:
            self.fintv = val
        elif cr == 12:
            self.intb = val
