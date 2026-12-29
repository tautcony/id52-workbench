"""Memory bus for ID-52 Renesas RX firmware (Big-Endian MDE=0)."""

from __future__ import annotations

import struct
import sys
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, overload

from . import faci, nor
from .storage import Chip

_U32_STRUCT = struct.Struct(">I")
_U32_UNPACK_FROM = _U32_STRUCT.unpack_from
_U32_PACK_INTO = _U32_STRUCT.pack_into


class MemoryErrorTrap(Exception):
    """Raised on unmapped/illegal device access when strict mode is enabled."""


class MmioAccessStat:
    """Per-address MMIO access summary used by Phase 0 diagnostics."""

    __slots__ = (
        "address",
        "reads",
        "writes",
        "first_pc",
        "last_pc",
        "first_tick",
        "last_tick",
        "last_value",
        "last_read_value",
        "same_value_reads",
        "consecutive_reads",
        "last_dir",
    )

    def __init__(self, address: int) -> None:
        self.address = address
        self.reads = 0
        self.writes = 0
        self.first_pc: int | None = None
        self.last_pc: int | None = None
        self.first_tick = 0
        self.last_tick = 0
        self.last_value = 0
        self.last_read_value: int | None = None
        self.same_value_reads = 0
        self.consecutive_reads = 0
        self.last_dir = ""

    def as_dict(self) -> dict[str, str | int | None]:
        return {
            "address": f"0x{self.address:08X}",
            "reads": self.reads,
            "writes": self.writes,
            "first_pc": None if self.first_pc is None else f"0x{self.first_pc:08X}",
            "last_pc": None if self.last_pc is None else f"0x{self.last_pc:08X}",
            "first_tick": self.first_tick,
            "last_tick": self.last_tick,
            "last_value": self.last_value,
            "same_value_reads": self.same_value_reads,
            "consecutive_reads": self.consecutive_reads,
        }


@dataclass
class PollWarning:
    """One bus-level high-frequency MMIO poll diagnostic."""

    pc: int | None
    address: int
    width: int
    count: int
    time_ms: int
    context: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "pc": None if self.pc is None else f"0x{self.pc:08X}",
            "address": f"0x{self.address:08X}",
            "width": self.width,
            "count": self.count,
            "time_ms": self.time_ms,
            "context": self.context,
        }


class _PollState:
    __slots__ = ("epoch", "window", "count", "value", "stable", "qualifying", "last_alert")

    def __init__(self, epoch: int, window: int, value: int) -> None:
        self.epoch = epoch
        self.window = window
        self.count = 0
        self.value = value
        self.stable = True
        self.qualifying = 0
        self.last_alert: int | None = None


class _RegisterBinding:
    __slots__ = (
        "base",
        "width",
        "get",
        "set",
        "name",
        "read_mask",
        "write_mask",
        "zero_clear_mask",
        "read_clear_mask",
        "on_read",
        "full_mask",
        "direct_write",
        "direct_read",
    )

    def __init__(
        self,
        base: int,
        width: int,
        get: Callable[[], int],
        set_: Callable[[int], None] | None,
        name: str,
        read_mask: int,
        write_mask: int,
        zero_clear_mask: int,
        read_clear_mask: int,
        on_read: Callable[[int, int, int], None] | None,
    ) -> None:
        self.base = base
        self.width = width
        self.get = get
        self.set = set_
        self.name = name
        self.read_mask = read_mask
        self.write_mask = write_mask
        self.zero_clear_mask = zero_clear_mask
        self.read_clear_mask = read_clear_mask
        self.on_read = on_read
        full = (1 << (width * 8)) - 1
        self.full_mask = full
        self.direct_write = write_mask == full and zero_clear_mask == 0
        self.direct_read = on_read is None and read_clear_mask == 0


class _DeviceRegion:
    __slots__ = ("start", "end", "read", "write", "name")

    def __init__(
        self,
        start: int,
        size: int,
        read: Callable[[int, int], int] | None,
        write: Callable[[int, int, int], None] | None,
        name: str,
    ) -> None:
        self.start = start
        self.end = start + size
        self.read = read
        self.write = write
        self.name = name


class MemoryBus:
    """Flat 32-bit address space for ID-52 component1 + component4 + RX RAM.

    Data accesses are Big-Endian (MDE=0). Instruction fetches use ``addr ^ 3``
    to match Renesas RX big-endian 32-bit word-swapped instruction fetch.
    """

    RAM_LOW_BASE = 0x00000000
    RAM_LOW_SIZE = 0x00080000  # 512 KB

    MMIO_BASE = 0x00080000
    MMIO_SIZE = 0x00080000     # 0x00080000..0x000FFFFF

    RAM_HIGH_BASE = 0x00FF0000
    RAM_HIGH_SIZE = 0x00010000 # 64 KB (0x00FF0000..0x00FFFFFF)

    EXT_FLASH_BASE = 0x05000000
    EXT_RAM_BASE = 0x07000000
    EXT_RAM_SIZE = 0x00200000  # IC28: 1M x 16
    DISPLAY_IO_BASE = 0x06000000
    DISPLAY_IO_SIZE = 0x00020000  # output-only LCD data ports
    CODE_FLASH_BASE = 0xFFC00000
    ROM_BASE = 0xFFE00000
    # The update image contains only the upper half of the on-chip code flash.
    _ERASED_CODE_FLASH = b"\xff" * (ROM_BASE - CODE_FLASH_BASE)

    # Bus-level high-frequency poll policy (Phase 0 diagnostics).
    POLL_WINDOW_MS = 10
    POLL_THRESHOLD = 256
    POLL_ALERT_INTERVAL_MS = 1000
    RECENT_MMIO_LIMIT = 64

    def __init__(
        self,
        rom: bytes,
        ext_flash: bytes = b"",
        *,
        strict: bool = False,
        strict_devices: bool = False,
        has_psram: bool = True,
        diagnostics: bool = False,
    ) -> None:
        self.faci: faci.FlashController | None = None
        self.invalidate_code: Callable[[], None] | None = None
        self.nor_page = 0
        self.rom = bytearray(rom)
        # Keep data reads in bus order and precompute instruction order for
        # complete RX words. Partial trailing words use the bus fallback.
        code = bytearray(len(rom) & ~3)
        for lane in range(4):
            code[lane::4] = self.rom[3 - lane : len(code) : 4]
        self.code = code
        self.code_len = len(code)
        self.code_end = self.ROM_BASE + len(code)
        self.rom_end = self.ROM_BASE + len(self.rom)
        self.ext_flash = bytearray(ext_flash)
        self.nor = nor.ParallelNor(self.ext_flash) if len(ext_flash) == nor.END else None
        self.ext_flash_end = self.EXT_FLASH_BASE + len(self.ext_flash)
        self.code_chip = Chip(self.rom)
        self.ram_low = bytearray(self.RAM_LOW_SIZE)
        self.ram_high = bytearray(self.RAM_HIGH_SIZE)
        self.ext_ram = bytearray(self.EXT_RAM_SIZE if has_psram else 0)
        self.strict = strict
        self.strict_devices = strict_devices
        self.diagnostics_enabled = diagnostics

        # Legacy exact-address callbacks retained for the transitional HLE
        # path and existing tests.
        self.mmio_reads: dict[int, Callable[[int, int], int]] = {}
        self.mmio_writes: dict[int, Callable[[int, int, int], None]] = {}
        self.unmapped_accesses: list[tuple[str, int, int]] = []
        self.invalid_accesses: list[tuple[str, int, int, int]] = []

        # New big-endian register / device-region registration API.
        self._registers: list[_RegisterBinding] = []
        self._register_at: dict[int, tuple[_RegisterBinding, int]] = {}
        self._regions: list[_DeviceRegion] = []
        self._mmio_pages: list[_DeviceRegion | tuple[_DeviceRegion, ...] | None] = [None] * (
            self.MMIO_SIZE >> 8
        )
        self._display_regions: list[_DeviceRegion] = []
        self._display_write: Callable[[int, int, int], None] | None = None

        # Phase 0 diagnostics state.
        self.current_pc: int | None = None
        self.access_origin = "cpu"
        self.now_ms: Callable[[], int] | None = None
        self.current_tick = 0
        self.poll_log: Callable[[str], None] | None = None
        self.unimpl_log: Callable[[str], None] | None = None
        self.diagnostic_context: Callable[[], dict] | None = None
        self.mmio_stats: dict[int, MmioAccessStat] = {}
        self.unimplemented_mmio: dict[int, MmioAccessStat] = {}
        self.recent_mmio: deque[tuple[int | None, int, int, bool, int, int]] = deque(
            maxlen=self.RECENT_MMIO_LIMIT
        )
        self.poll_warnings: list[PollWarning] = []
        self._poll_state: dict[tuple[int | None, int, int], _PollState] = {}
        self._unimpl_logged: set[tuple[int, bool]] = set()
        self._progress_epoch = 0

    # -- Register / region registration --------------------------------------

    @staticmethod
    def _full_mask(width: int) -> int:
        return (1 << (width * 8)) - 1

    def _validate_device_range(self, start: int, size: int, what: str, alignment: int) -> None:
        if size <= 0:
            raise ValueError(f"{what} 长度必须大于 0")
        end = start + size
        in_mmio = self.MMIO_BASE <= start and end <= self.MMIO_BASE + self.MMIO_SIZE
        in_display = (
            self.DISPLAY_IO_BASE <= start
            and end <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE
        )
        if not (in_mmio or in_display):
            raise ValueError(
                f"{what} 必须完整落在 MMIO 或 DISPLAY_IO 区间: 0x{start:08X}..0x{end:08X}"
            )
        if start % alignment:
            raise ValueError(
                f"{what} 起始地址未按 {alignment} 字节对齐: 0x{start:08X}"
            )

    def attach_flash(self, code: Chip, data: Chip) -> None:
        self.code_chip = code
        self.rom = code.data[0x200000:]
        self.code_len = len(self.rom)
        self.code = bytearray(self.code_len)
        self.code_end = self.rom_end = self.ROM_BASE + self.code_len
        self.faci = faci.FlashController(self, code, data)
        self.refresh_code(0x200000, self.code_len)

    def refresh_code(self, offset: int, size: int) -> None:
        if self.faci is None or offset < 0x200000:
            return
        start = offset - 0x200000
        self.rom[start:start+size] = self.faci.code.data[offset:offset+size]
        offset = start
        for lane in range(4):
            self.code[offset+lane:offset+size:4] = self.rom[offset+3-lane:offset+size:4]
        if self.invalidate_code:
            self.invalidate_code()

    def _region_at(self, addr: int) -> _DeviceRegion | None:
        if 0x00080000 <= addr < 0x00100000:
            entry = self._mmio_pages[(addr - 0x00080000) >> 8]
            if entry is None:
                return None
            if isinstance(entry, _DeviceRegion):
                return entry if entry.start <= addr < entry.end else None
            for region in entry:
                if region.start <= addr < region.end:
                    return region
            return None
        for region in self._display_regions:
            if region.start <= addr < region.end:
                return region
        return None

    def bind_register(
        self,
        base: int,
        width: int,
        get: Callable[[], int],
        set_: Callable[[int], None] | None = None,
        *,
        name: str = "",
        read_mask: int | None = None,
        write_mask: int | None = None,
        zero_clear_mask: int = 0,
        read_clear_mask: int = 0,
        on_read: Callable[[int, int, int], None] | None = None,
    ) -> None:
        """Bind a big-endian register of ``width`` bytes at ``base``.

        Reads/writes at sub-word addresses are shifted by their big-endian
        position. Partial writes are merged from the pure storage getter and
        never invoke ``on_read``/read-clear side effects. ``write_mask`` makes
        the complement read-only; ``zero_clear_mask`` bits clear when written
        as 0; ``read_clear_mask`` bits clear after their byte is read.
        """
        base &= 0xFFFFFFFF
        if width not in (1, 2, 4):
            raise ValueError(f"不支持的寄存器宽度: {width}")
        if base % width:
            raise ValueError(f"寄存器地址未按宽度对齐: 0x{base:08X} width={width}")
        self._validate_device_range(base, width, f"寄存器 {name or hex(base)}", width)
        full = self._full_mask(width)
        if read_mask is None:
            read_mask = full
        read_mask &= full
        if write_mask is None:
            write_mask = full
        write_mask &= full
        zero_clear_mask &= full
        read_clear_mask &= full
        for addr in range(base, base + width):
            if addr in self._register_at or addr in self.mmio_reads or addr in self.mmio_writes:
                raise ValueError(f"寄存器/回调重叠绑定: 0x{addr:08X}")
            region = self._region_at(addr)
            if region is not None:
                raise ValueError(f"寄存器与区间重叠绑定: 0x{addr:08X} ({region.name})")
        binding = _RegisterBinding(
            base,
            width,
            get,
            set_,
            name,
            read_mask,
            write_mask,
            zero_clear_mask,
            read_clear_mask,
            on_read,
        )
        self._registers.append(binding)
        for addr in range(base, base + width):
            self._register_at[addr] = (binding, addr - base)

    def bind_region(
        self,
        start: int,
        size: int,
        *,
        read: Callable[[int, int], int] | None = None,
        write: Callable[[int, int, int], None] | None = None,
        name: str = "",
    ) -> None:
        """Bind a device callback region (usable for MMIO or DISPLAY_IO)."""
        start &= 0xFFFFFFFF
        self._validate_device_range(start, size, f"区间 {name or hex(start)}", 4)
        end = start + size
        for region in self._regions:
            if start < region.end and region.start < end:
                raise ValueError(
                    f"区间重叠绑定: 0x{start:08X}..0x{end:08X} 与 {region.name}"
                )
        for addr in range(start, end):
            if addr in self._register_at:
                raise ValueError(f"区间与寄存器重叠绑定: 0x{addr:08X}")
        for addr in self.mmio_reads.keys() | self.mmio_writes.keys():
            if start <= addr < end:
                raise ValueError(f"区间与回调重叠绑定: 0x{addr:08X}")
        region = _DeviceRegion(start, size, read, write, name)
        self._regions.append(region)
        if self.MMIO_BASE <= start and end <= self.MMIO_BASE + self.MMIO_SIZE:
            p0 = (start - self.MMIO_BASE) >> 8
            p1 = (end - 1 - self.MMIO_BASE) >> 8
            pages = self._mmio_pages
            for p in range(p0, p1 + 1):
                cur = pages[p]
                if cur is None:
                    pages[p] = region
                elif isinstance(cur, _DeviceRegion):
                    pages[p] = (cur, region)
                else:
                    pages[p] = cur + (region,)
        else:
            self._display_regions.append(region)
            if (
                len(self._display_regions) == 1
                and start == self.DISPLAY_IO_BASE
                and size == self.DISPLAY_IO_SIZE
            ):
                self._display_write = write
            else:
                self._display_write = None

    def bind_display_io(
        self,
        read: Callable[[int, int], int] | None = None,
        write: Callable[[int, int, int], None] | None = None,
        *,
        name: str = "display",
    ) -> None:
        """Bind the parallel LCD I/O window at DISPLAY_IO_BASE."""
        self.bind_region(self.DISPLAY_IO_BASE, self.DISPLAY_IO_SIZE, read=read, write=write, name=name)

    def is_mmio_bound(self, addr: int) -> bool:
        """Return True when a device callback/register handles ``addr``."""
        addr &= 0xFFFFFFFF
        if addr in self.mmio_reads or addr in self.mmio_writes:
            return True
        if addr in self._register_at:
            return True
        return self._region_at(addr) is not None

    # -- Diagnostics ---------------------------------------------------------

    def _now_ms(self) -> int:
        now = self.now_ms
        return int(now()) if now is not None else self.current_tick

    def _emit_log(self, message: str) -> None:
        if self.poll_log is not None:
            self.poll_log(message)
        else:
            print(message, file=sys.stderr, flush=True)

    def _emit_poll(self, warning: PollWarning) -> None:
        self._emit_log(
            f"[MMIO-POLL] addr=0x{warning.address:08X} "
            f"op=read{warning.width * 8} "
            f"pc=0x{(warning.pc or 0):08X} count={warning.count}"
        )

    def _emit_unimplemented(
        self, addr: int, size: int, write: bool, pc: int | None, count: int
    ) -> None:
        if self.unimpl_log is None:
            return
        op = f"{'write' if write else 'read'}{size * 8}"
        self.unimpl_log(
            f"[MMIO-UNIMPL] addr=0x{addr:08X} op={op} "
            f"pc=0x{(pc or 0):08X} count={count}"
        )

    def _track_poll_read(self, pc: int | None, addr: int, size: int, value: int, now: int) -> None:
        key = (pc, addr, size)
        window = now // self.POLL_WINDOW_MS
        poll_state = self._poll_state
        state = poll_state.get(key)
        epoch = self._progress_epoch
        if state is None or state.epoch != epoch:
            state = _PollState(epoch, window, value)
            poll_state[key] = state
        elif window != state.window:
            previous_qualified = (
                state.window == window - 1
                and state.count >= self.POLL_THRESHOLD
                and state.stable
            )
            if previous_qualified:
                state.qualifying += 1
            else:
                state.qualifying = 0
            state.window = window
            state.count = 0
            state.value = value
            state.stable = True
        state.count += 1
        if value != state.value:
            state.stable = False
        if (
            state.stable
            and state.count >= self.POLL_THRESHOLD
            and state.qualifying >= 1
            and (state.last_alert is None or now - state.last_alert >= self.POLL_ALERT_INTERVAL_MS)
        ):
            state.last_alert = now
            context = self.diagnostic_context() if self.diagnostic_context is not None else {}
            warning = PollWarning(pc, addr, size, state.count, now, context)
            self.poll_warnings.append(warning)
            self._emit_poll(warning)

    def _record_mmio_access(
        self,
        addr: int,
        size: int,
        write: bool,
        value: int,
        *,
        implemented: bool,
    ) -> None:
        if not self.diagnostics_enabled:
            return
        pc = self.current_pc
        now = self.current_tick if self.now_ms is None else self.now_ms()
        stat = self.mmio_stats.get(addr)
        if stat is None:
            stat = MmioAccessStat(addr)
            stat.first_pc = pc
            stat.first_tick = now
            self.mmio_stats[addr] = stat
        stat.last_pc = pc
        stat.last_tick = now
        stat.last_value = value
        if write:
            stat.writes += 1
            stat.consecutive_reads = 0
            stat.last_dir = "w"
            self._progress_epoch += 1
        else:
            stat.reads += 1
            stat.consecutive_reads = stat.consecutive_reads + 1 if stat.last_dir == "r" else 1
            if stat.last_read_value == value:
                stat.same_value_reads += 1
            else:
                stat.same_value_reads = 1
            stat.last_read_value = value
            stat.last_dir = "r"
        if not implemented:
            self.unimplemented_mmio[addr] = stat
            key = (addr, write)
            if key not in self._unimpl_logged:
                self._unimpl_logged.add(key)
                count = stat.writes if write else stat.reads
                self._emit_unimplemented(addr, size, write, pc, count)
        self.recent_mmio.append((pc, addr, size, write, value, now))
        if not write:
            self._track_poll_read(pc, addr, size, value, now)

    def _illegal_access(
        self, addr: int, size: int, write: bool, value: int = 0
    ) -> int:
        kind = "w" if write else "r"
        self.invalid_accesses.append((kind, addr, size, value))
        message = (
            f"Illegal device access {kind}{size * 8} at 0x{addr:08X}"
            f" (origin={self.access_origin}, pc={self.current_pc})"
        )
        if self.strict_devices:
            raise MemoryErrorTrap(message)
        return 0

    def diagnostics_snapshot(self) -> dict:
        """Return bounded, JSON-friendly diagnostic state."""
        unimplemented = {
            f"0x{addr:08X}": stat.as_dict()
            for addr, stat in sorted(self.unimplemented_mmio.items())
        }
        top_reads = sorted(
            self.mmio_stats.values(), key=lambda stat: stat.reads + stat.writes, reverse=True
        )[:32]
        return {
            "unimplemented_mmio": unimplemented,
            "poll_warnings": [warning.as_dict() for warning in self.poll_warnings],
            "invalid_accesses": [
                {"kind": kind, "address": f"0x{addr:08X}", "size": size, "value": value}
                for kind, addr, size, value in self.invalid_accesses
            ],
            "recent_mmio": [
                {
                    "pc": None if pc is None else f"0x{pc:08X}",
                    "address": f"0x{addr:08X}",
                    "size": size,
                    "write": write,
                    "value": value,
                    "time_ms": now,
                }
                for pc, addr, size, write, value, now in self.recent_mmio
            ],
            "mmio_hotspots": [
                {
                    "address": f"0x{stat.address:08X}",
                    "reads": stat.reads,
                    "writes": stat.writes,
                    "consecutive_reads": stat.consecutive_reads,
                }
                for stat in top_reads
            ],
        }

    # -- Device dispatch -----------------------------------------------------

    def _read_mmio(self, addr: int, size: int) -> int:
        if self.mmio_reads:
            cb = self.mmio_reads.get(addr)
            if cb is not None:
                value = cb(addr, size) & ((1 << (size * 8)) - 1)
                if self.diagnostics_enabled:
                    self._record_mmio_access(addr, size, False, value, implemented=True)
                return value
        mapped = self._register_at.get(addr)
        if mapped is not None:
            binding, offset = mapped
            if offset == 0 and size == binding.width and binding.direct_read:
                value = binding.get() & binding.read_mask
                if self.diagnostics_enabled:
                    self._record_mmio_access(addr, size, False, value, implemented=True)
                return value
            if offset + size > binding.width:
                return self._illegal_access(addr, size, False)
            mask = (1 << (size * 8)) - 1
            shift = (binding.width - offset - size) * 8
            raw = binding.get() & binding.full_mask
            value = (raw >> shift) & mask & (
                (binding.read_mask >> shift) & mask
            )
            if binding.on_read is not None:
                binding.on_read(addr, size, value)
            clear_bits = binding.read_clear_mask & (mask << shift)
            if clear_bits and binding.set is not None:
                binding.set(binding.get() & ~clear_bits)
            if self.diagnostics_enabled:
                self._record_mmio_access(addr, size, False, value, implemented=True)
            return value
        region = self._region_at(addr)
        if region is not None:
            if addr + size > region.end:
                return self._illegal_access(addr, size, False)
            mask = (1 << (size * 8)) - 1
            value = region.read(addr, size) & mask if region.read is not None else 0
            if self.diagnostics_enabled:
                self._record_mmio_access(addr, size, False, value, implemented=True)
            return value
        for other in self._regions:
            if other.start < addr + size and addr < other.end:
                return self._illegal_access(addr, size, False)
        # Mapped MMIO range with no device bound: record as unimplemented.
        if self.diagnostics_enabled:
            self._record_mmio_access(addr, size, False, 0, implemented=False)
        if self.strict_devices:
            raise MemoryErrorTrap(
                f"Unimplemented MMIO read{size * 8} at 0x{addr:08X} "
                f"(origin={self.access_origin}, pc={self.current_pc})"
            )
        return 0

    def _write_mmio(self, addr: int, size: int, value: int) -> None:
        if self.mmio_writes:
            cb = self.mmio_writes.get(addr)
            if cb is not None:
                cb(addr, size, value)
                if self.diagnostics_enabled:
                    self._record_mmio_access(addr, size, True, value, implemented=True)
                return
        mapped = self._register_at.get(addr)
        if mapped is not None:
            binding, offset = mapped
            if offset == 0 and size == binding.width and binding.direct_write:
                if binding.set is not None:
                    binding.set(value & binding.full_mask)
                if self.diagnostics_enabled:
                    self._record_mmio_access(addr, size, True, value, implemented=True)
                return
            if offset + size > binding.width:
                self._illegal_access(addr, size, True, value)
                return
            if binding.set is not None:
                shift = (binding.width - offset - size) * 8
                full = binding.full_mask
                val_mask = ((1 << (size * 8)) - 1) << shift
                raw_written = (value << shift) & val_mask
                effective = val_mask & binding.write_mask
                current = binding.get() & full
                updated = (current & ~effective) | (raw_written & effective)
                zero_clear = val_mask & binding.zero_clear_mask
                if zero_clear:
                    updated &= ~(zero_clear & ~raw_written)
                binding.set(updated & full)
            if self.diagnostics_enabled:
                self._record_mmio_access(addr, size, True, value, implemented=True)
            return
        region = self._region_at(addr)
        if region is not None:
            if addr + size > region.end:
                self._illegal_access(addr, size, True, value)
                return
            if region.write is not None:
                region.write(addr, size, value)
            if self.diagnostics_enabled:
                self._record_mmio_access(addr, size, True, value, implemented=True)
            return
        for other in self._regions:
            if other.start < addr + size and addr < other.end:
                self._illegal_access(addr, size, True, value)
                return
        if self.diagnostics_enabled:
            self._record_mmio_access(addr, size, True, value, implemented=False)
        if self.strict_devices:
            raise MemoryErrorTrap(
                f"Unimplemented MMIO write{size * 8} 0x{value:X} at 0x{addr:08X} "
                f"(origin={self.access_origin}, pc={self.current_pc})"
            )

    # -- Bus accesses --------------------------------------------------------

    @overload
    def _resolve(self, addr: int, size: int, write: Literal[True]) -> tuple[bytearray | None, int]: ...

    @overload
    def _resolve(self, addr: int, size: int, write: Literal[False] = False) -> tuple[bytes | bytearray | None, int]: ...

    def _resolve(self, addr: int, size: int, write: bool = False) -> tuple[bytes | bytearray | None, int]:
        if addr < self.RAM_LOW_SIZE and addr + size <= self.RAM_LOW_SIZE:
            return self.ram_low, addr
        if self.RAM_HIGH_BASE <= addr and addr + size <= self.RAM_HIGH_BASE + self.RAM_HIGH_SIZE:
            return self.ram_high, addr - self.RAM_HIGH_BASE
        if self.EXT_RAM_BASE <= addr and addr + size <= self.EXT_RAM_BASE + len(self.ext_ram):
            return self.ext_ram, addr - self.EXT_RAM_BASE
        if not write:
            if self.ROM_BASE <= addr and addr + size <= self.rom_end:
                self.code_chip.record_read(size)
                return self.rom, addr - self.ROM_BASE
            if self.CODE_FLASH_BASE <= addr and addr + size <= self.ROM_BASE:
                self.code_chip.record_read(size)
                return (self.faci.code.data if self.faci else self._ERASED_CODE_FLASH), addr - self.CODE_FLASH_BASE
            if self.EXT_FLASH_BASE <= addr and addr + size <= self.ext_flash_end:
                if self.nor is not None:
                    self.nor.chip.record_read(size)
                return self.ext_flash, addr - self.EXT_FLASH_BASE + self.nor_page * nor.END
            if self.faci and faci.DATA <= addr and addr + size <= faci.DATA + 0x10000:
                self.faci.data.record_read(size)
                return self.faci.data.data, addr - faci.DATA
        return None, 0

    def read_u8(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        if addr < self.RAM_LOW_SIZE:
            return self.ram_low[addr]
        buf, off = self._resolve(addr, 1, write=False)
        if buf is not None:
            return buf[off]
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            return self._read_mmio(addr, 1)
        if self.DISPLAY_IO_BASE <= addr and addr + 1 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            region = self._region_at(addr)
            if region is not None and region.read is not None:
                return region.read(addr, 1) & 0xFF
            return 0
        if self.faci:
            if faci.REG <= addr < faci.REG + 256:
                return self.faci.read(addr, 1)
            if faci.FCU_ROM <= addr < faci.FCU_ROM + faci.FCU_SIZE:
                return self.faci.read_fcu_rom(addr, 1)
            if faci.FCU_RAM <= addr < faci.FCU_RAM + faci.FCU_SIZE:
                return self.faci.read_fcu_ram(addr, 1)
        self.unmapped_accesses.append(("r8", addr, 0))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped read8 at 0x{addr:08X}")
        return 0

    def read_u16(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        if addr <= self.RAM_LOW_SIZE - 2:
            ram = self.ram_low
            return (ram[addr] << 8) | ram[addr + 1]
        buf, off = self._resolve(addr, 2, write=False)
        if buf is not None:
            return (buf[off] << 8) | buf[off + 1]
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            return self._read_mmio(addr, 2)
        if self.DISPLAY_IO_BASE <= addr and addr + 2 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            region = self._region_at(addr)
            if region is not None:
                if addr + 2 > region.end:
                    return self._illegal_access(addr, 2, False)
                if region.read is not None:
                    return region.read(addr, 2) & 0xFFFF
            return 0
        if self.faci:
            if faci.REG <= addr < faci.REG + 256:
                return self.faci.read(addr, 2)
            if faci.FCU_ROM <= addr and addr + 2 <= faci.FCU_ROM + faci.FCU_SIZE:
                return self.faci.read_fcu_rom(addr, 2)
            if faci.FCU_RAM <= addr and addr + 2 <= faci.FCU_RAM + faci.FCU_SIZE:
                return self.faci.read_fcu_ram(addr, 2)
        self.unmapped_accesses.append(("r16", addr, 0))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped read16 at 0x{addr:08X}")
        return 0

    def read_u32(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        if addr <= self.RAM_LOW_SIZE - 4:
            ram = self.ram_low
            return (
                (ram[addr] << 24)
                | (ram[addr + 1] << 16)
                | (ram[addr + 2] << 8)
                | ram[addr + 3]
            )
        buf, off = self._resolve(addr, 4, write=False)
        if buf is not None:
            return (
                (buf[off] << 24)
                | (buf[off + 1] << 16)
                | (buf[off + 2] << 8)
                | buf[off + 3]
            )
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            return self._read_mmio(addr, 4)
        if self.DISPLAY_IO_BASE <= addr and addr + 4 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            region = self._region_at(addr)
            if region is not None:
                if addr + 4 > region.end:
                    return self._illegal_access(addr, 4, False)
                if region.read is not None:
                    return region.read(addr, 4) & 0xFFFFFFFF
            return 0
        if self.faci:
            if faci.REG <= addr < faci.REG + 256:
                return self.faci.read(addr, 4)
            if faci.FCU_ROM <= addr and addr + 4 <= faci.FCU_ROM + faci.FCU_SIZE:
                return self.faci.read_fcu_rom(addr, 4)
            if faci.FCU_RAM <= addr and addr + 4 <= faci.FCU_RAM + faci.FCU_SIZE:
                return self.faci.read_fcu_ram(addr, 4)
        self.unmapped_accesses.append(("r32", addr, 0))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped read32 at 0x{addr:08X}")
        return 0

    def write_u8(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFF
        if addr < self.RAM_LOW_SIZE:
            self.ram_low[addr] = val
            return
        buf, off = self._resolve(addr, 1, write=True)
        if buf is not None:
            buf[off] = val
            return
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            self._write_mmio(addr, 1, val)
            return
        if self.DISPLAY_IO_BASE <= addr and addr + 1 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            region = self._region_at(addr)
            if region is not None and region.write is not None:
                region.write(addr, 1, val)
            return
        if self.faci:
            if addr == faci.COMMAND or faci.REG <= addr < faci.REG + 256:
                self.faci.write(addr, 1, val)
                return
            if faci.FCU_RAM <= addr < faci.FCU_RAM + faci.FCU_SIZE:
                self.faci.write_fcu_ram(addr, 1, val)
                return
        self.unmapped_accesses.append(("w8", addr, val))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped write8 0x{val:02X} at 0x{addr:08X}")

    def write_u16(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFFFF
        if addr <= self.RAM_LOW_SIZE - 2:
            ram = self.ram_low
            ram[addr] = val >> 8
            ram[addr + 1] = val & 0xFF
            return
        if (
            self._display_write is not None
            and self.DISPLAY_IO_BASE <= addr <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE - 2
        ):
            self._display_write(addr, 2, val)
            return
        buf, off = self._resolve(addr, 2, write=True)
        if buf is not None:
            buf[off] = (val >> 8) & 0xFF
            buf[off + 1] = val & 0xFF
            return
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            self._write_mmio(addr, 2, val)
            return
        if self.DISPLAY_IO_BASE <= addr and addr + 2 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            region = self._region_at(addr)
            if region is not None:
                if addr + 2 > region.end:
                    self._illegal_access(addr, 2, True, val)
                    return
                if region.write is not None:
                    region.write(addr, 2, val)
            return
        if self.nor is not None and self.EXT_FLASH_BASE <= addr < self.ext_flash_end:
            self.nor.write(addr - self.EXT_FLASH_BASE + self.nor_page * nor.END, val)
            return
        if self.faci:
            if addr == faci.COMMAND or faci.REG <= addr < faci.REG + 256:
                self.faci.write(addr, 2, val)
                return
            if faci.FCU_RAM <= addr and addr + 2 <= faci.FCU_RAM + faci.FCU_SIZE:
                self.faci.write_fcu_ram(addr, 2, val)
                return
        self.unmapped_accesses.append(("w16", addr, val))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped write16 0x{val:04X} at 0x{addr:08X}")

    def write_u32(self, addr: int, val: int) -> None:
        addr &= 0xFFFFFFFF
        val &= 0xFFFFFFFF
        if addr <= self.RAM_LOW_SIZE - 4:
            ram = self.ram_low
            ram[addr] = val >> 24
            ram[addr + 1] = (val >> 16) & 0xFF
            ram[addr + 2] = (val >> 8) & 0xFF
            ram[addr + 3] = val & 0xFF
            return
        buf, off = self._resolve(addr, 4, write=True)
        if buf is not None:
            buf[off] = val >> 24
            buf[off + 1] = (val >> 16) & 0xFF
            buf[off + 2] = (val >> 8) & 0xFF
            buf[off + 3] = val & 0xFF
            return
        if self.MMIO_BASE <= addr < self.MMIO_BASE + self.MMIO_SIZE:
            self._write_mmio(addr, 4, val)
            return
        if self.DISPLAY_IO_BASE <= addr and addr + 4 <= self.DISPLAY_IO_BASE + self.DISPLAY_IO_SIZE:
            region = self._region_at(addr)
            if region is not None:
                if addr + 4 > region.end:
                    self._illegal_access(addr, 4, True, val)
                    return
                if region.write is not None:
                    region.write(addr, 4, val)
            return
        if self.faci:
            if addr == faci.COMMAND or faci.REG <= addr < faci.REG + 256:
                self.faci.write(addr, 4, val)
                return
            if faci.FCU_RAM <= addr and addr + 4 <= faci.FCU_RAM + faci.FCU_SIZE:
                self.faci.write_fcu_ram(addr, 4, val)
                return
        self.unmapped_accesses.append(("w32", addr, val))
        if self.strict:
            raise MemoryErrorTrap(f"Unmapped write32 0x{val:08X} at 0x{addr:08X}")

    def read_bytes(self, addr: int, length: int) -> bytes:
        addr &= 0xFFFFFFFF
        buf, off = self._resolve(addr, length, write=False)
        if buf is not None:
            return bytes(buf[off : off + length])
        return bytes(self.read_u8(addr + i) for i in range(length))

    def write_bytes(self, addr: int, data: bytes) -> None:
        addr &= 0xFFFFFFFF
        buf, off = self._resolve(addr, len(data), write=True)
        if buf is not None:
            buf[off : off + len(data)] = data
            return
        for i, b in enumerate(data):
            self.write_u8(addr + i, b)

    def fetch_u8(self, addr: int) -> int:
        """Fetch one instruction byte using RX BE 32-bit word-swap (addr ^ 3)."""
        addr = (addr & 0xFFFFFFFF) ^ 3
        # Firmware instruction fetches overwhelmingly come from ROM. Bypass
        # the general data-memory router on this path; RAM, MMIO, and unmapped
        # fetches retain the same handling as read_u8.
        if self.ROM_BASE <= addr < self.rom_end:
            return self.rom[addr - self.ROM_BASE]
        return self.read_u8(addr)
