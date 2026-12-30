"""ID-52E (v1.27) Multi-App Hub: unified Flash/NOR/RAM allocator, metadata headers & DAT bundler.

Implements the four-tier storage architecture documented in docs/app-dev-guide.md and
integrates all firmware mods under one optional-module installer & resource manager:
  - zh_cn       (app_id=0): Simplified Chinese UI + font glyphs (comp1 Data Pool + comp4 0xD40000+)
  - screensaver (app_id=1): PLUS Screen Saver (comp1 0x1A2000..0x1A9FFF + comp4 NOR logos)
  - mem_scope   (app_id=2): PLUS Memory Channel Scope (comp1 0x1AA000..0x1AAFFF + RAM)
  - game_2048   (app_id=3): Dual-theme 2048 game (comp1 Code Pool + comp4 NOR sprites + RAM)
  - app_info    (app_id=4): Native-menu installed modules status screen (SET->Others->Information->App Hub)

Address Map (ID-52E v1.22–v1.27 unified aligned layout):
  - component1.bin (VA 0xFFE00000):
      0x18FE00..0x19FFFF (64.50 KiB): Factory growth safety buffer (untouched 0xFF)
      0x1A0000..0x1A0FFF (4 KiB)    : AppTableHeader (32 B) + up to 31 x 64 B AppDescriptors (64 KiB aligned)
      0x1A1000..0x1A17FF (2 KiB)    : Hub shared data (relocated Main MENU table, direction table)
      0x1A1800..0x1A1FFF (2 KiB)    : Hub dispatcher code reserve
      0x1A2000..0x1AFFFF (56 KiB)   : Relocated settings table, Screen Saver menu/RX, Memory Scope & system tables
      0x1B0000..0x1BFFFF (64 KiB)   : Unified Data / String Pool (64 KiB aligned, 16 B alloc align)
      0x1C0000..0x1FBFFF (240 KiB)  : Unified RX Code Pool (256 KiB aligned, 256 B alloc align)
      0x1FC000..0x1FFFFF (16 KiB)   : Stock Bootloader (untouched)
  - component4.bin (VA 0x05000000, external 16 MiB parallel NOR Flash):
      0xD3808C..0xD3FFFF (31.86 KiB): Factory growth safety buffer (untouched 0xFF)
      0xD40000..0xEFFFEF (1.75 MiB) : Unified App Hub NOR Resource Pool (64 KiB aligned, includes zh_cn font)
      0xEFFFF0..0xEFFFFF (16 B)     : Bank 1 boot version marker (untouched)
  - Heap RAM (0x5F300..0x7D300, aligned from STOCK_HEAP_ORIG):
      0x5F300..0x63FFF (19.25 KiB)  : Factory growth safety buffer (to 16 KiB boundary 0x64000)
      0x64000..0x6BFFF (32 KiB)     : Zone 3 - Foreground Shared Scratchpad (16 KiB aligned)
      0x6C000..0x73FFF (32 KiB)     : Dedicated SD App Execution Arena (APP_LOAD_BASE, 16 KiB aligned)
      0x74000..0x740FF (256 B)      : Zone 1 - App Hub Control Block (16 KiB aligned)
      0x74100..0x75FFF (7.75 KiB)   : Zone 2 - Unified Per-App Static State Pool (256 B aligned)
      0x76000..0x7D2FF (28.75 KiB)  : Stock firmware dynamic heap (4 KiB aligned, ROM 0x51FF0)
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import sys
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into, unpack_from
from typing import Any

from tools._id52 import dat
from tools._id52 import update as update_tool
from tools.analysis.paths import bundle_output
from tools.apps import bundle_tui, fw_resolve
from tools.apps.rx_asm import BASE
from tools.apps.screensaver import TABLE as SETTINGS_TABLE_OFF

# =============================================================================
# Address Map Constants (ID-52E v1.22–v1.27 unified aligned layout)
# =============================================================================
NOR_BASE = 0x05000000

# component1.bin offsets (64.50 KiB factory buffer: 0x18FE00..0x19FFFF)
APP_TABLE_OFF = 0x1A0000         # 64 KiB aligned
APP_TABLE_LIMIT = 0x1A1000       # 4 KiB for AppTableHeader (32 B) + up to 31 x 64 B AppDescriptors
HUB_DATA_OFF = 0x1A1000          # 2 KiB shared hub data (e.g. relocated Main MENU table, direction table)
HUB_CODE_OFF = 0x1A1800          # 2 KiB reserved for App Hub dispatcher code
# 0x1A2000..0x1AFFFF (56 KiB): Relocated settings table, Screen Saver (0x1A2000..0x1A9FFF), Memory Scope (0x1AA000..0x1AAFFF)
DATA_POOL_START = 0x1B0000       # 64 KiB unified data/string pool (64 KiB aligned)
DATA_POOL_END = 0x1C0000
CODE_POOL_START = 0x1C0000       # 240 KiB unified RX code pool (256 KiB aligned)
CODE_POOL_END = 0x1FC000
CODE_ALIGN = 0x100               # 256 B alignment per app

# component4.bin (external 16 MiB parallel NOR Flash) offsets
# 31.86 KiB factory buffer: 0xD3808C..0xD3FFFF
NOR_POOL_START = 0xD40000        # 64 KiB aligned unified NOR pool (includes zh_cn font + all module assets)
NOR_POOL_END = 0xEFFFF0          # 1.75 MiB continuous free Bank 1 tail
NOR_ALIGN = 0x1000               # 4 KiB NOR sector alignment

# Internal Heap RAM (aligned, 19.25 KiB factory buffer: 0x5F300..0x63FFF)
STOCK_HEAP_ORIG = 0x5F300        # Stock firmware heap start pointer (v1.22–v1.27)
SCRATCHPAD_SIZE = 0x8000                             # 32 KiB
SCRATCHPAD_ADDR = 0x64000                            # Zone 3: 0x64000..0x6BFFF (16 KiB aligned)
APP_ARENA_SIZE = 0x8000                              # 32 KiB
APP_ARENA_ADDR = SCRATCHPAD_ADDR + SCRATCHPAD_SIZE   # 0x6C000..0x73FFF (16 KiB aligned)
HUB_RAM_CTRL = APP_ARENA_ADDR + APP_ARENA_SIZE       # Zone 1: 0x74000..0x740FF (256 B, 16 KiB aligned)
RAM_STATE_START = HUB_RAM_CTRL + 0x100               # Zone 2: 0x74100..0x75FFF (7.75 KiB, 256 B aligned)
RAM_STATE_END = 0x76000
SS_RAM_STATE = RAM_STATE_START                       # 0x74100..0x7410F (16 B)
SCOPE_RAM_STATE = SS_RAM_STATE + 16                  # 0x74110..0x742FF (496 B)
STOCK_HEAP_START = RAM_STATE_END                     # 0x76000 (28.75 KiB elastic heap, 4 KiB aligned)

# Metadata Header Constants
APP_TABLE_MAGIC = b"ID52APPS"
APP_TABLE_VER = 1
HUB_VER = 0x00010200             # v1.2.0
APP_TABLE_HDR_FMT = ">8sHHIIIII"
APP_TABLE_HDR_SIZE = 32

APP_DESC_FMT = ">HHI12sIIIIIHHIIIII"
APP_DESC_SIZE = 64

NOR_RES_MAGIC = b"ID52RES\x00"
NOR_RES_HDR_FMT = ">8sHHIIIII"
NOR_RES_HDR_SIZE = 32

# App Descriptor Flags
FLAG_MAIN_MENU = 1 << 0
FLAG_DUAL_THEME = 1 << 1
FLAG_USES_EEPROM = 1 << 2
FLAG_USES_SCRATCHPAD = 1 << 3
FLAG_SYSTEM_LAYER = 1 << 4       # System-level patch (e.g. zh_cn localization)
FLAG_RAW_NOR_RANGE = 1 << 5      # NOR range is raw firmware data (no NorResHeader wrapper)

# NOR Resource Flags
NOR_FLAG_RGB565_DIRECT = 1 << 0
NOR_FLAG_PALETTE_RLE = 1 << 1
NOR_FLAG_PACKBITS16 = 1 << 2

# Native ID-52E Main MENU rounded focus frame colors (extracted from component4.bin)
MENU_SEL_CORE_LIGHT = 0x02D9
MENU_SEL_AA_LIGHT = 0xB67E
MENU_SEL_CORE_DARK = 0x661F
MENU_SEL_AA_DARK = 0x19C9


def emit_menu_border(c: Any, prefix: str, scratchpad: int = SCRATCHPAD_ADDR) -> int:
    """Emit RX71M code to draw the native-style rounded 3px-core + 1px-AA focus frame.

    Routine ABI:
      Inputs:  R1 = is_label (0 = 106x55 icon, 1 = 106x24 label)
               R2 = core RGB565 (e.g. MENU_SEL_CORE_LIGHT / MENU_SEL_CORE_DARK)
               R3 = AA fringe RGB565 (e.g. MENU_SEL_AA_LIGHT / MENU_SEL_AA_DARK)
      Preserves: R6..R13. Clobbers: R1..R5, R14, R15.
    """
    from tools.apps.rx_asm import R1, R2, R3, R4, R5, R14, R15, disp, ind

    lbl_lbl = f"{prefix}_lbl"
    lbl_draw = f"{prefix}_draw"
    lbl_span_l = f"{prefix}_sl"
    lbl_span_r = f"{prefix}_sr"
    lbl_sides = f"{prefix}_sides"

    entry_pc = c.pc
    c.cmp(0, R1)
    c.bne(lbl_lbl)
    # Icon (106x55): start at row 0, step +212 bytes/row, 48 straight side rows (rows 7..54)
    c.mov_l(scratchpad, R4)
    c.mov_l(212, R14)
    c.mov_l(48, R5)
    c.bra(lbl_draw)
    c.label(lbl_lbl)
    # Label (106x24): start at row 23, step -212 bytes/row, 17 straight side rows (rows 16..0)
    c.mov_l(scratchpad + 23 * 212, R4)
    c.mov_l(-212, R14)
    c.mov_l(17, R5)

    c.label(lbl_draw)

    def _pair(x: int, color_reg: int) -> None:
        c.mov_w(color_reg, disp(R4, x * 2))
        c.mov_w(color_reg, disp(R4, (105 - x) * 2))

    # Row-fill helper: fills [x0 .. 105-x0] (count = 106 - 2*x0) with color_reg using R1/R15
    def _hspan(x0: int, color_reg: int, lbl: str) -> None:
        cnt = 106 - 2 * x0
        c.mov_l(R4, R1)
        c.add(x0 * 2, R1)
        c.mov_l(cnt, R15)
        c.label(lbl)
        c.mov_w(color_reg, disp(R1, 0))
        c.add(2, R1)
        c.sub(1, R15)
        c.bne(lbl)

    # Row 0 (outermost): x=5..100 AA
    _hspan(5, R3, f"{prefix}_r0")
    c.add(R14, R4)

    # Row 1: x=4..5 AA, x=6..99 core
    _pair(4, R3)
    _pair(5, R3)
    _hspan(6, R2, f"{prefix}_r1")
    c.add(R14, R4)

    # Row 2: x=3 AA, x=4..101 core
    _pair(3, R3)
    _hspan(4, R2, f"{prefix}_r2")
    c.add(R14, R4)

    # Row 3: x=2 AA, x=3..102 core
    _pair(2, R3)
    _hspan(3, R2, f"{prefix}_r3")
    c.add(R14, R4)

    # Row 4: x=1 AA, x=2..5 core, x=6..99 inner AA
    _pair(1, R3)
    for x in (2, 3, 4, 5):
        _pair(x, R2)
    _hspan(6, R3, f"{prefix}_r4")
    c.add(R14, R4)

    # Row 5: x=0 AA, x=1..4 core, x=5 inner AA
    _pair(0, R3)
    for x in (1, 2, 3, 4):
        _pair(x, R2)
    _pair(5, R3)
    c.add(R14, R4)

    # Row 6: x=0 AA, x=1..3 core, x=4 inner AA
    _pair(0, R3)
    for x in (1, 2, 3):
        _pair(x, R2)
    _pair(4, R3)
    c.add(R14, R4)

    # Rows 7..H-1: straight 3px core + 1px outer/inner AA
    c.label(lbl_sides)
    _pair(0, R3)
    for x in (1, 2, 3):
        _pair(x, R2)
    _pair(4, R3)
    c.add(R14, R4)
    c.sub(1, R5)
    c.bne(lbl_sides)
    c.rts()
    return entry_pc


def packbits16_encode(raw: bytes) -> bytes:
    """Losslessly compress big-endian RGB565 pixels using PackBits16.

    Stream format:
      - ctrl byte 0x00..0x7F: literal run of (ctrl + 1) pixels (2 bytes each)
      - ctrl byte 0x80..0xFF: repeat run of ((ctrl & 0x7F) + 1) copies of next 2-byte pixel
    """
    if len(raw) % 2:
        raise ValueError(f"PackBits16 input length must be even, got {len(raw)}")
    out = bytearray()
    n = len(raw) // 2
    i = 0
    while i < n:
        p = raw[2 * i : 2 * i + 2]
        j = i + 1
        while j < n and j - i < 128 and raw[2 * j : 2 * j + 2] == p:
            j += 1
        if j - i >= 2:
            out.append(0x80 | (j - i - 1))
            out.extend(p)
            i = j
        else:
            start = i
            while i < n and i - start < 128:
                if i + 1 < n and raw[2 * i : 2 * i + 2] == raw[2 * (i + 1) : 2 * (i + 1) + 2]:
                    break
                i += 1
            out.append(i - start - 1)
            out.extend(raw[2 * start : 2 * i])
    return bytes(out)


def packbits16_decode(src: bytes, pixel_count: int) -> bytes:
    """Decode `pixel_count` big-endian RGB565 pixels from a PackBits16 stream."""
    out = bytearray()
    i = 0
    remaining = pixel_count
    while remaining > 0:
        ctrl = src[i]
        i += 1
        if ctrl & 0x80:
            cnt = (ctrl & 0x7F) + 1
            out.extend(src[i : i + 2] * cnt)
            i += 2
        else:
            cnt = ctrl + 1
            out.extend(src[i : i + cnt * 2])
            i += cnt * 2
        remaining -= cnt
    if remaining != 0:
        raise ValueError(f"PackBits16 decoded past pixel_count ({pixel_count})")
    return bytes(out)

STOCK_52E127_SHA256 = "e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce"
STOCK_52J127_SHA256 = "71e687641ce217711c93b8f6689c1b2cbc00e0e2bd1ec325a806cf9a1506eb11"
SUPPORTED_ZH_CN_SHA256 = frozenset({STOCK_52E127_SHA256, STOCK_52J127_SHA256})


def _align_up(val: int, align: int) -> int:
    return (val + align - 1) & ~(align - 1)


@dataclass(frozen=True)
class ModuleSpec:
    name: str
    app_id: int
    priority: int
    deps: tuple[str, ...]
    summary: str
    installer: Callable[[BundleContext], None]
    required: bool = False
    default_selected: bool = True
    tag: str = "可选"
    migrating_to_sd: bool = False


@dataclass
class AppDescriptor:
    """64-byte self-describing entry stored in component1.bin @ 0x1A0020+."""

    app_id: int
    flags: int
    app_ver: int
    slug: str
    code_start: int
    code_size: int
    nor_res_addr: int = 0
    nor_res_size: int = 0
    ram_state_addr: int = 0
    ram_state_size: int = 0
    eeprom_slot: int = 0xFFFF
    fn_on_enter: int = 0
    fn_on_key: int = 0
    fn_on_render: int = 0
    icon_table_addr: int = 0

    def pack(self) -> bytes:
        slug_b = self.slug.encode("ascii")[:11].ljust(12, b"\x00")
        raw = pack(
            APP_DESC_FMT,
            self.app_id,
            self.flags,
            self.app_ver,
            slug_b,
            self.code_start,
            self.code_size,
            self.nor_res_addr,
            self.nor_res_size,
            self.ram_state_addr,
            self.ram_state_size,
            self.eeprom_slot,
            self.fn_on_enter,
            self.fn_on_key,
            self.fn_on_render,
            self.icon_table_addr,
            0,  # reserved (4 B) -> 64 B total
        )
        assert len(raw) == APP_DESC_SIZE
        return raw

    @classmethod
    def unpack(cls, buf: bytes, offset: int = 0) -> AppDescriptor:
        fields = unpack_from(APP_DESC_FMT, buf, offset)
        return cls(
            app_id=fields[0],
            flags=fields[1],
            app_ver=fields[2],
            slug=fields[3].split(b"\x00", 1)[0].decode("ascii", "replace"),
            code_start=fields[4],
            code_size=fields[5],
            nor_res_addr=fields[6],
            nor_res_size=fields[7],
            ram_state_addr=fields[8],
            ram_state_size=fields[9],
            eeprom_slot=fields[10],
            fn_on_enter=fields[11],
            fn_on_key=fields[12],
            fn_on_render=fields[13],
            icon_table_addr=fields[14],
        )


def pack_nor_resource(
    app_id: int,
    res_ver: int,
    payload: bytes,
    *,
    theme_stride: int = 0,
    flags: int = NOR_FLAG_RGB565_DIRECT,
) -> bytes:
    """Wrap raw resource payload with a 32-byte NorResHeader + CRC32."""
    total_size = NOR_RES_HDR_SIZE + len(payload)
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    hdr = pack(
        NOR_RES_HDR_FMT,
        NOR_RES_MAGIC,
        app_id,
        res_ver,
        total_size,
        theme_stride,
        flags,
        0,
        crc,
    )
    assert len(hdr) == NOR_RES_HDR_SIZE
    return hdr + payload


class BundleContext:
    """Centralized anti-conflict allocator for component1 (code/data), component4 (NOR), and Heap RAM."""

    def __init__(
        self,
        comp1: bytearray,
        comp4: bytearray,
        *,
        dat_path: Path = Path("52E127.dat"),
        dat_sha256: str = STOCK_52E127_SHA256,
        stock_comp4: bytes | None = None,
        base_bank1_version: str = "3.31",
        bank1_version_override: str | None = None,
    ) -> None:
        self.comp1 = comp1
        self.comp4 = comp4
        self.dat_path = dat_path
        self.dat_sha256 = dat_sha256
        self._stock_comp4 = stock_comp4 if stock_comp4 is not None else bytes(comp4)
        self._base_bank1_version = base_bank1_version
        self._bank1_version_override = bank1_version_override
        self.data_cursor = DATA_POOL_START
        self.code_cursor = CODE_POOL_START
        self.nor_cursor = NOR_POOL_START
        self.ram_cursor = RAM_STATE_START
        self.allocations: list[tuple[str, int, int, str]] = []
        self.descriptors: list[AppDescriptor] = []
        self.zh_mapping: dict[str, int] | None = None
        self.app_labels: dict[str, dict[bytes, bytes]] = {}
        self.profile: fw_resolve.FirmwareProfile = fw_resolve.resolve_profile(self.comp1)
        self.settings_table_relocated = False
        self.next_setting_idx = self.profile.settings_count
        self.screen_tables_relocated = False
        self.node_tbl_off = self.profile.node_tbl
        self.scr_tbl_off = self.profile.scr_tbl
        self.next_screen_id = self.profile.scr_count
        self.next_app_screen_id = self.profile.scr_count + EXTRA_SCREEN_SLOTS - 1
        self.next_menu_id = 173
        self.next_app_id = 0

        # Runtime hook-chaining state
        self.startup_next: int | None = None
        self.lcd_cmp_next: int = self.profile.ss_lcd_cmp_target
        self.lcd_draw_next: int | None = None
        self.key_hook_next: int | None = None
        self.menu_ent_next: int = self.profile.menu_ent_target
        self.on_activity_fns: list[int] = []
        self.sd_loader_sid: int | None = None
        self.sd_loader_sid_patch_off: int | None = None

        # Composable Main MENU (menu[0]) Page 2 slot & hook-chaining state
        self.main_menu_count: int = 10
        self.main_menu_id_next: int | None = None
        self.main_menu_ico_next: int | None = None
        self.main_menu_slots: dict[str, int] = {}

        # Push stock firmware heap start past the 3-zone Hub RAM layout
        pack_into(">I", self.comp1, self.profile.heap_start_ptr, STOCK_HEAP_START)

    def alloc_app_id(self) -> int:
        """Allocate the next contiguous app_id based on installation order."""
        app_id = self.next_app_id
        self.next_app_id += 1
        return app_id

    def preview_bank1_version(self) -> str:
        """Compute the final Bank 1 version string based on current comp4 changes."""
        payload = bytes(self.comp4[update_tool.BANK1_START : update_tool.BANK1_RESOURCE_MARKER])
        bank1_changed = (
            payload != self._stock_comp4[update_tool.BANK1_START : update_tool.BANK1_RESOURCE_MARKER]
        )
        return update_tool.resolve_bank1_version(
            self._base_bank1_version,
            self._bank1_version_override,
            bank1_changed,
            bank1_payload=payload,
        )

    def _record(self, region: str, start: int, end: int, owner: str) -> None:
        for r, s, e, o in self.allocations:
            if r == region and not (end <= s or start >= e):
                raise ValueError(
                    f"Allocation overlap in {region}: {owner} [{start:#x}..{end:#x}) "
                    f"collides with {o} [{s:#x}..{e:#x})"
                )
        self.allocations.append((region, start, end, owner))

    def has_app(self, app_id: int) -> bool:
        return any(d.app_id == app_id for d in self.descriptors)

    def has_slug(self, slug: str) -> bool:
        return any(d.slug == slug for d in self.descriptors)

    def reserve_comp1(self, start: int, end: int, owner: str, *, require_empty: bool = True) -> None:
        """Reserve a fixed component1.bin range (e.g. Screen Saver / Memory Scope) with overlap guard."""
        if require_empty and self.comp1[start:end].strip(b"\xff"):
            raise ValueError(f"component1 region [{start:#x}..{end:#x}) for {owner} is not empty (0xFF)")
        self._record("comp1", start, end, owner)

    def reserve_comp4(self, start: int, end: int, owner: str) -> None:
        """Record an already-placed component4.bin region (e.g. zh_cn font glyphs) for overlap guard."""
        self._record("comp4", start, end, owner)

    def reserve_ram(self, start: int, end: int, owner: str) -> None:
        """Reserve a fixed internal RAM range (e.g. 0x5F300..0x5F4FF) with overlap guard."""
        self._record("ram", start, end, owner)

    def alloc_data(self, size: int, owner: str, *, align: int = 16) -> int:
        """Allocate from the 64 KiB component1.bin relocatable data/string pool (0x1B0000..0x1C0000)."""
        start = _align_up(self.data_cursor, align)
        end = _align_up(start + size, align)
        if end > DATA_POOL_END:
            raise ValueError(f"component1 data pool exhausted for {owner}: {end:#x} > {DATA_POOL_END:#x}")
        if self.comp1[start:end].strip(b"\xff"):
            raise ValueError(f"component1 data region [{start:#x}..{end:#x}) for {owner} is not empty (0xFF)")
        self._record("comp1", start, end, owner)
        self.data_cursor = end
        return start

    def alloc_code(self, size: int, owner: str) -> int:
        start = _align_up(self.code_cursor, CODE_ALIGN)
        end = _align_up(start + size, CODE_ALIGN)
        if end > CODE_POOL_END:
            raise ValueError(f"component1 code pool exhausted for {owner}: {end:#x} > {CODE_POOL_END:#x}")
        if self.comp1[start:end].strip(b"\xff"):
            raise ValueError(f"component1 region [{start:#x}..{end:#x}) for {owner} is not empty (0xFF)")
        self._record("comp1", start, end, owner)
        self.code_cursor = end
        return start

    def alloc_nor(self, blob: bytes, owner: str) -> tuple[int, int]:
        """Allocate and write a 4 KiB-aligned resource block into component4.bin; return (va, size)."""
        start = _align_up(self.nor_cursor, NOR_ALIGN)
        end = _align_up(start + len(blob), NOR_ALIGN)
        if end > NOR_POOL_END:
            raise ValueError(f"component4 NOR pool exhausted for {owner}: {end:#x} > {NOR_POOL_END:#x}")
        if self.comp4[start:end].strip(b"\xff"):
            raise ValueError(f"component4 region [{start:#x}..{end:#x}) for {owner} is not empty (0xFF)")
        self._record("comp4", start, end, owner)
        self.comp4[start : start + len(blob)] = blob
        self.nor_cursor = end
        return NOR_BASE + start, len(blob)

    def alloc_ram_state(self, size: int, owner: str) -> int:
        start = _align_up(self.ram_cursor, 4)
        end = _align_up(start + size, 4)
        if end > RAM_STATE_END:
            raise ValueError(f"Zone 2 RAM state pool exhausted for {owner}: {end:#x} > {RAM_STATE_END:#x}")
        self._record("ram", start, end, owner)
        self.ram_cursor = end
        return start

    def alloc_app_screen_id(self) -> int:
        """Relocate NODE_TBL/SCR_TBL if needed and reserve a unique top-down screen ID for an app."""
        ensure_screen_tables_relocated(self)
        sid = self.next_app_screen_id
        if sid < self.next_screen_id:
            raise ValueError("No free App Hub screen ID slot")
        self.next_app_screen_id -= 1
        return sid

    def alloc_main_menu_slot(self, slug: str, *, screen_id: int = 30) -> tuple[int, int]:
        """Append an app to Main MENU (menu[0]) Page 2; return ``(slot_idx, icon_id)``."""
        if self.main_menu_count >= 15:
            raise ValueError(f"Main MENU slot table full (max 15 items) when adding {slug}")
        p = self.profile
        menu0_off = HUB_DATA_OFF + 0x20
        slot_idx = self.main_menu_count
        icon_id = slot_idx + 1
        if slot_idx == 10:
            if self.comp1[menu0_off : menu0_off + 33].strip(b"\xff"):
                raise ValueError("Hub Main MENU data area occupied")
            self.comp1[menu0_off : menu0_off + 30] = self.comp1[p.menu0_items : p.menu0_items + 30]
        entry_off = menu0_off + slot_idx * 3
        if self.comp1[entry_off : entry_off + 3].strip(b"\xff"):
            raise ValueError(f"Hub Main MENU entry slot {slot_idx} occupied")
        self.comp1[entry_off : entry_off + 3] = pack(">BH", 1, screen_id)
        self.main_menu_count += 1
        pack_into(">B3xI", self.comp1, p.menu_tbl, self.main_menu_count, BASE + menu0_off)
        self.main_menu_slots[slug] = slot_idx
        return slot_idx, icon_id

    def patch_main_menu_count(self, rx: bytearray) -> None:
        """Patch Main MENU item count and left/right wrap bounds in word-swapped ``rx``."""
        n = self.main_menu_count
        if not (10 <= n <= 15):
            raise ValueError(f"Unsupported Main MENU item count: {n}")
        p = self.profile
        rx[p.g2048_menu_cnt : p.g2048_menu_cnt + 2] = bytes([0x66, (n << 4) | 0x0F])
        rx[p.g2048_menu_rwrap : p.g2048_menu_rwrap + 2] = bytes([0x61, ((n - 1) << 4) | 0x03])
        rx[p.g2048_menu_lwrap : p.g2048_menu_lwrap + 2] = bytes([0x66, ((n - 1) << 4) | 0x04])

    def register_app(self, desc: AppDescriptor) -> None:
        if any(d.app_id == desc.app_id for d in self.descriptors):
            raise ValueError(f"Duplicate app_id {desc.app_id} ({desc.slug})")
        self.descriptors.append(desc)

    def write_app_table(self, timestamp: int | None = None) -> None:
        """Serialize AppTableHeader + AppDescriptors with CRC32 into component1.bin @ 0x1A0000."""
        ts = int(time.time()) if timestamp is None else timestamp
        desc_blob = b"".join(d.pack() for d in self.descriptors)
        total_len = APP_TABLE_HDR_SIZE + len(desc_blob)
        if APP_TABLE_OFF + total_len > APP_TABLE_LIMIT:
            raise ValueError(f"App table overflow: {total_len} B > {APP_TABLE_LIMIT - APP_TABLE_OFF} B")
        if self.comp1[APP_TABLE_OFF : APP_TABLE_OFF + total_len].strip(b"\xff"):
            raise ValueError(f"App table region [{APP_TABLE_OFF:#x}..{APP_TABLE_OFF + total_len:#x}) occupied")

        hdr_zero = pack(
            APP_TABLE_HDR_FMT,
            APP_TABLE_MAGIC,
            APP_TABLE_VER,
            len(self.descriptors),
            HUB_VER,
            ts,
            BASE + self.code_cursor,
            NOR_BASE + self.nor_cursor,
            0,
        )
        crc = zlib.crc32(hdr_zero + desc_blob) & 0xFFFFFFFF
        hdr_final = pack(
            APP_TABLE_HDR_FMT,
            APP_TABLE_MAGIC,
            APP_TABLE_VER,
            len(self.descriptors),
            HUB_VER,
            ts,
            BASE + self.code_cursor,
            NOR_BASE + self.nor_cursor,
            crc,
        )
        self.comp1[APP_TABLE_OFF : APP_TABLE_OFF + total_len] = hdr_final + desc_blob


def ensure_settings_table_relocated(ctx: BundleContext) -> None:
    """Relocate the settings descriptor table into SETTINGS_TABLE_OFF (0x1A2000) using dynamically resolved offsets."""
    if ctx.settings_table_relocated:
        return
    p = ctx.profile
    tbl_size = p.settings_count * 68
    ctx.reserve_comp1(SETTINGS_TABLE_OFF, SETTINGS_TABLE_OFF + 0x6000, "settings_table")
    ctx.comp1[SETTINGS_TABLE_OFF : SETTINGS_TABLE_OFF + tbl_size] = ctx.comp1[
        p.settings_tbl : p.settings_tbl + tbl_size
    ]
    rx = bytearray(dat.word_swap(ctx.comp1))
    old_base = pack("<I", BASE + p.settings_tbl)
    sites = list(re.finditer(re.escape(old_base), rx[:SETTINGS_TABLE_OFF]))
    if len(sites) != p.settings_refs:
        raise ValueError(
            f"Unexpected settings descriptor reference count: {len(sites)} != {p.settings_refs}"
        )
    for match in sites:
        pc = match.start()
        if rx[pc - 2] != 0xFB or rx[pc - 1] & 15 != 2:
            raise ValueError(f"Unexpected settings descriptor reference at {pc:#x}")
        pack_into("<I", rx, pc, BASE + SETTINGS_TABLE_OFF)
    ctx.comp1[:] = dat.word_swap(rx)
    ctx.settings_table_relocated = True
    ctx.next_setting_idx = p.settings_count


EXTRA_SCREEN_SLOTS = 16  # sid 274..289


def ensure_screen_tables_relocated(ctx: BundleContext) -> None:
    """Relocate NODE_TBL and SCR_TBL into DATA_POOL and allocate 16 extra screen IDs (sid 274..289)."""
    if ctx.screen_tables_relocated:
        return
    p = ctx.profile
    node_stock_size = p.node_count * 0x20
    scr_stock_size = p.scr_count * 0x14
    node_new_size = (p.node_count + EXTRA_SCREEN_SLOTS) * 0x20
    scr_new_size = (p.scr_count + EXTRA_SCREEN_SLOTS) * 0x14

    new_node_off = ctx.alloc_data(node_new_size, "node_table", align=16)
    new_scr_off = ctx.alloc_data(scr_new_size, "screen_table", align=16)

    ctx.comp1[new_node_off : new_node_off + node_new_size] = b"\x00" * node_new_size
    ctx.comp1[new_node_off : new_node_off + node_stock_size] = ctx.comp1[
        p.node_tbl : p.node_tbl + node_stock_size
    ]
    ctx.comp1[new_scr_off : new_scr_off + scr_new_size] = b"\x00" * scr_new_size
    ctx.comp1[new_scr_off : new_scr_off + scr_stock_size] = ctx.comp1[
        p.scr_tbl : p.scr_tbl + scr_stock_size
    ]

    rx = bytearray(dat.word_swap(ctx.comp1))
    for old_va, new_va, expected, label in [
        (BASE + p.node_tbl, BASE + new_node_off, p.node_refs, "NODE_TBL"),
        (BASE + p.scr_tbl, BASE + new_scr_off, p.scr_refs, "SCR_TBL"),
    ]:
        pat = pack("<I", old_va)
        sites = list(re.finditer(re.escape(pat), rx[:SETTINGS_TABLE_OFF]))
        if len(sites) != expected:
            raise ValueError(f"Unexpected {label} reference count: {len(sites)} != {expected}")
        for match in sites:
            pc = match.start()
            if rx[pc - 2] != 0xFB or rx[pc - 1] & 15 != 2:
                raise ValueError(f"Unexpected {label} reference at {pc:#x}")
            pack_into("<I", rx, pc, new_va)

    # Raise the native screen-ID upper-bound check (`CMP #273, R4` -> 273 + EXTRA_SCREEN_SLOTS)
    cmp_off = p.scr_id_bound_cmp
    if rx[cmp_off : cmp_off + 4] != b"\x76\x04\x11\x01":
        raise ValueError(f"Unexpected screen-ID bound instruction at {BASE + cmp_off:#x}: {rx[cmp_off:cmp_off+4].hex()}")
    pack_into("<H", rx, cmp_off + 2, p.node_count + EXTRA_SCREEN_SLOTS)

    ctx.comp1[:] = dat.word_swap(rx)
    ctx.node_tbl_off = new_node_off
    ctx.scr_tbl_off = new_scr_off
    ctx.screen_tables_relocated = True
    ctx.next_screen_id = p.scr_count


# =============================================================================
# Module Registry & Optional-Selection Resolver
# =============================================================================
def get_module_registry() -> dict[str, ModuleSpec]:
    """Return all registered optional modules keyed by slug."""
    from tools.apps import app_info, game_2048, memory_scope, screensaver, sd_loader, zh_cn

    specs = [
        ModuleSpec("zh_cn", zh_cn.APP_ID, 0, (), "简体中文界面", zh_cn.install_bundle, tag="系统"),
        ModuleSpec(
            "app_info",
            4,
            90,
            (),
            "应用安装状态页（SET->Others->Information->App Hub）",
            app_info.install_bundle,
            required=True,
            tag="必装",
        ),
        ModuleSpec(
            "sd_loader",
            7,
            25,
            (),
            "SD 卡动态应用加载器（运行 C:\\ID-52\\Apps\\*.APP）",
            sd_loader.install_bundle,
            tag="推荐",
        ),
        ModuleSpec("game_2048", 3, 30, (), "2048 游戏", game_2048.install_bundle, tag="内置"),
        ModuleSpec(
            "screensaver",
            1,
            10,
            (),
            "PLUS 屏幕保护",
            screensaver.install_bundle,
            default_selected=False,
            tag="可选",
        ),
        ModuleSpec(
            "mem_scope",
            2,
            20,
            (),
            "PLUS 存储频道频谱",
            memory_scope.install_bundle,
            default_selected=False,
            tag="可选",
        ),
    ]
    return {s.name: s for s in specs}


def resolve_modules(
    names: list[str] | None = None,
    *,
    skip: list[str] | None = None,
) -> list[Callable[[BundleContext], None]]:
    """Resolve module selection (`names` + `skip`), expand deps, and sort by priority.

    - Required modules (e.g. `app_info`) are always included and cannot be skipped.
    - At least one optional module must be selected in addition to required modules.
    - If `names` is None or contains `"all"`, starts from all registered modules; skipping a
      module that other implicitly-included modules depend on automatically cascade-skips those
      dependents (printing a notice).
    - If a user explicitly requests a module in `names` AND skips one of its dependencies in
      `skip`, raises ValueError with a clear dependency conflict message.
    """
    registry = get_module_registry()
    required_mods = {name for name, spec in registry.items() if spec.required}
    skip_set = set(skip or ())
    unknown_skip = skip_set - set(registry)
    if unknown_skip:
        raise ValueError(f"Unknown skipped module(s) {sorted(unknown_skip)}; available: {', '.join(registry)}")

    skipped_required = skip_set & required_mods
    if skipped_required:
        raise ValueError(f"Cannot skip required module(s): {', '.join(sorted(skipped_required))}")

    implicit_all = names is None or "all" in names
    explicit_req = set() if implicit_all or names is None else set(names)
    unknown_req = explicit_req - set(registry)
    if unknown_req:
        raise ValueError(f"Unknown module(s) {sorted(unknown_req)}; available: {', '.join(registry)}")

    # Check direct conflict between explicit requests and skip list
    direct_conflict = explicit_req & skip_set
    if direct_conflict:
        raise ValueError(f"Module(s) both requested and skipped: {', '.join(sorted(direct_conflict))}")

    if implicit_all:
        selected = set(registry) - skip_set
        # Cascade-skip modules whose dependency was skipped
        changed = True
        while changed:
            changed = False
            for name in list(selected):
                missing_deps = [d for d in registry[name].deps if d not in selected]
                if missing_deps:
                    selected.remove(name)
                    print(f"[App Hub] Auto-skipping {name!r} (requires skipped dependency: {', '.join(missing_deps)})")
                    changed = True
    else:
        selected = set()
        queue = list(explicit_req)
        while queue:
            name = queue.pop(0)
            if name in selected:
                continue
            selected.add(name)
            for dep in registry[name].deps:
                if dep in skip_set:
                    raise ValueError(
                        f"Dependency conflict: requested module {name!r} requires {dep!r}, which is skipped"
                    )
                if dep not in selected:
                    queue.append(dep)

    selected |= required_mods
    if not (selected - required_mods):
        raise ValueError(
            f"At least one optional module must be selected in addition to required module(s): "
            f"{', '.join(sorted(required_mods))}"
        )

    ordered = sorted(selected, key=lambda k: registry[k].priority)
    return [registry[k].installer for k in ordered]


def build_bundle_dat(
    out_path: Path,
    app_installers: list[Callable[[BundleContext], None]],
    *,
    base_dat: Path = Path("52E127.dat"),
    bank1_version: str | None = None,
    quiet: bool = False,
    capture_logs: bool = False,
) -> dict[str, Any]:
    """Rebuild a unified multi-app ID-52E .dat from a supported stock DAT (comp1 + comp4)."""
    raw = base_dat.read_bytes()
    actual_sha = sha256(raw).hexdigest()
    components, report = dat.unpack(raw)
    header_versions = list(report["header_versions"])
    images = [data for _, data in components]
    stock_c4 = images[3]
    base_bank1 = header_versions[update_tool.BANK1_FIELD]

    comp1 = bytearray(images[0])
    comp4 = bytearray(stock_c4)
    ctx = BundleContext(
        comp1,
        comp4,
        dat_path=base_dat,
        dat_sha256=actual_sha,
        stock_comp4=stock_c4,
        base_bank1_version=base_bank1,
        bank1_version_override=bank1_version,
    )

    captured_lines: list[str] = []
    for installer in app_installers:
        if capture_logs or quiet:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                installer(ctx)
            text = buf.getvalue().strip()
            if text and capture_logs:
                captured_lines.extend(line.strip() for line in text.splitlines() if line.strip())
        else:
            installer(ctx)
    ctx.write_app_table()

    images[0] = bytes(ctx.comp1)
    images[3] = bytes(ctx.comp4)

    # Auto-bump Bank 1 version whenever component4 Bank 1 changed (ensures SD-card updater flashes it)
    target_bank1 = ctx.preview_bank1_version()
    if target_bank1 != base_bank1 or bank1_version is not None:
        images, header_versions = update_tool.with_bank1_version(
            images, header_versions, version=target_bank1
        )

    blocks = [raw[c["offset"] : c["offset"] + c["stored_size"]] for c in report["components"]]
    out = dat.pack(images, header_versions, preserved=[None, blocks[1], blocks[2], None])
    if [data for _, data in dat.unpack(out)[0]] != images:
        raise ValueError("DAT readback mismatch")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(out)
    out_sha = sha256(out).hexdigest()
    data_free = DATA_POOL_END - ctx.data_cursor
    code_free = CODE_POOL_END - ctx.code_cursor
    nor_free = NOR_POOL_END - ctx.nor_cursor
    ram_free = RAM_STATE_END - ctx.ram_cursor
    if not quiet:
        print(
            f"{out_path}  SHA-256 {out_sha}\n"
            f"  [App Hub] {len(ctx.descriptors)} modules | Bank1: {base_bank1} -> {target_bank1}\n"
            f"  [Space]   comp1 data free: {data_free:,} B ({data_free/1024:.2f} KiB) | "
            f"comp1 code free: {code_free:,} B ({code_free/1024:.2f} KiB)\n"
            f"            comp4 NOR free : {nor_free:,} B ({nor_free/1024:.2f} KiB) | "
            f"RAM state free : {ram_free:,} B (+ {SCRATCHPAD_SIZE//1024} KiB scratchpad)"
        )
    return {
        "app_count": len(ctx.descriptors),
        "bank1_version": target_bank1,
        "base_bank1": base_bank1,
        "file_size": len(out),
        "sha256": out_sha,
        "data_free": data_free,
        "code_free": code_free,
        "nor_free": nor_free,
        "ram_state_free": ram_free,
        "logs": captured_lines,
    }


def inspect_dat(dat_path: Path) -> list[AppDescriptor]:
    """Verify boot markers, AppTableHeader and NorResHeader CRCs, and NOR ranges."""
    components, report = dat.unpack(dat_path.read_bytes())
    comp1, comp4 = components[0][1], components[3][1]

    magic, tbl_ver, count, hub_ver, ts, code_end, nor_end, stored_crc = unpack_from(
        APP_TABLE_HDR_FMT, comp1, APP_TABLE_OFF
    )
    if magic != APP_TABLE_MAGIC:
        raise ValueError(f"No AppTableHeader found at {APP_TABLE_OFF:#x} (got {magic!r})")

    expected = update_tool.marker(report["header_versions"][update_tool.BANK1_FIELD])
    offset = update_tool.BANK1_RESOURCE_MARKER
    if update_tool.main_bank_marker(comp1) != expected or comp4[offset:offset + 16] != expected:
        raise ValueError("Bank 1 boot markers disagree with DAT header")

    total_len = APP_TABLE_HDR_SIZE + count * APP_DESC_SIZE
    desc_blob = comp1[APP_TABLE_OFF + APP_TABLE_HDR_SIZE : APP_TABLE_OFF + total_len]
    hdr_zero = pack(APP_TABLE_HDR_FMT, magic, tbl_ver, count, hub_ver, ts, code_end, nor_end, 0)
    calc_crc = zlib.crc32(hdr_zero + desc_blob) & 0xFFFFFFFF
    if calc_crc != stored_crc:
        raise ValueError(f"AppTableHeader CRC32 mismatch: stored {stored_crc:#010x} != calc {calc_crc:#010x}")

    apps: list[AppDescriptor] = []
    nor_ranges: list[tuple[int, int, str]] = []
    for i in range(count):
        d = AppDescriptor.unpack(desc_blob, i * APP_DESC_SIZE)
        if d.nor_res_addr:
            off = d.nor_res_addr - NOR_BASE
            end = off + d.nor_res_size
            for s, e, o in nor_ranges:
                if not (end <= s or off >= e):
                    raise ValueError(
                        f"NOR overlap between {d.slug} [{off:#x}..{end:#x}) and {o} [{s:#x}..{e:#x})"
                    )
            nor_ranges.append((off, end, d.slug))
            if d.flags & FLAG_RAW_NOR_RANGE:
                if not comp4[off:end].strip(b"\xff"):
                    raise ValueError(f"Raw NOR region for {d.slug} at {off:#x} is empty")
            else:
                rmagic, rid, rver, rsize, rstride, rflags, _, rcrc = unpack_from(
                    NOR_RES_HDR_FMT, comp4, off
                )
                if rmagic != NOR_RES_MAGIC or rid != d.app_id:
                    raise ValueError(f"NOR header mismatch for {d.slug}: magic={rmagic!r}, id={rid}")
                payload = comp4[off + NOR_RES_HDR_SIZE : off + rsize]
                if (zlib.crc32(payload) & 0xFFFFFFFF) != rcrc:
                    raise ValueError(f"NOR resource CRC32 mismatch for {d.slug}")
        apps.append(d)
    return apps


def _build_pool_stats(
    *,
    code_end: int,
    nor_end: int,
    data_free: int | None = None,
    ram_free: int | None = None,
) -> list[tuple[str, int, int, str]]:
    data_total = DATA_POOL_END - DATA_POOL_START
    code_total = CODE_POOL_END - CODE_POOL_START
    nor_total = NOR_POOL_END - NOR_POOL_START
    ram_total = RAM_STATE_END - RAM_STATE_START

    pools: list[tuple[str, int, int, str]] = []
    if data_free is not None:
        pools.append(("comp1 数据池", max(0, data_total - data_free), data_total, ""))
    code_free = (BASE + CODE_POOL_END) - code_end
    pools.append(("comp1 代码池", max(0, code_total - code_free), code_total, ""))
    nor_free = (NOR_BASE + NOR_POOL_END) - nor_end
    pools.append(("comp4 NOR 池", max(0, nor_total - nor_free), nor_total, ""))
    if ram_free is not None:
        pools.append(
            ("RAM 状态池", max(0, ram_total - ram_free), ram_total, f"(+{SCRATCHPAD_SIZE // 1024} KiB 共享草稿区)")
        )
    return pools


def print_inspect(
    dat_path: Path,
    *,
    build_stats: dict[str, Any] | None = None,
    plain: bool = False,
) -> None:
    raw = dat_path.read_bytes()
    components, report = dat.unpack(raw)
    comp1, _ = components[0][1], components[3][1]
    apps = inspect_dat(dat_path)
    _, _, _, hub_ver, _, code_end, nor_end, stored_crc = unpack_from(
        APP_TABLE_HDR_FMT, comp1, APP_TABLE_OFF
    )
    bank1_ver = report["header_versions"][update_tool.BANK1_FIELD]
    total_modules = len(get_module_registry())
    color = bundle_tui.supports_color(plain=plain)

    if build_stats is not None:
        base_bank1 = str(build_stats["base_bank1"])
        file_size = int(build_stats["file_size"])
        sha_hex = str(build_stats["sha256"])
        data_free = int(build_stats["data_free"])
        ram_free = int(build_stats["ram_state_free"])
        raw_logs = build_stats.get("logs")
        logs = raw_logs if isinstance(raw_logs, list) else None
    else:
        base_bank1 = None
        file_size = len(raw)
        sha_hex = sha256(raw).hexdigest()
        data_free = None
        ram_free = None
        logs = None

    pools = _build_pool_stats(
        code_end=code_end,
        nor_end=nor_end,
        data_free=data_free,
        ram_free=ram_free,
    )
    print(
        bundle_tui.render_bundle_report(
            dat_path=dat_path,
            apps=apps,
            hub_ver=hub_ver,
            stored_crc=stored_crc,
            bank1_ver=bank1_ver,
            base_bank1=base_bank1,
            file_size=file_size,
            sha256_hex=sha_hex,
            total_modules=total_modules,
            pools=pools,
            logs=logs,
            color=color,
        )
    )


def print_modules(*, plain: bool = False) -> None:
    registry = get_module_registry()
    color = bundle_tui.supports_color(plain=plain)
    print(bundle_tui.render_modules_table(registry, color=color))


def _parse_csv_arg(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or ():
        for part in v.split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="id52 bundle",
        description="ID-52 模块打包与安装工具",
    )
    ap.add_argument("-i", "-I", "--tui", action="store_true", help="启动交互式 TUI 勾选模块与配置路径")
    ap.add_argument("--list", "--list-modules", dest="list_modules", action="store_true", help="列出全部可选模块及依赖关系")
    ap.add_argument("--with", "--modules", dest="with_modules", action="append", help="仅安装指定模块（逗号分隔，可重复；默认全选）")
    ap.add_argument("--skip", "--without", dest="skip_modules", action="append", help="跳过指定模块（逗号分隔，可重复）")
    ap.add_argument("--all", action="store_true", help="安装全部模块（默认行为，可配合 --skip 使用）")
    ap.add_argument("--out", type=Path, help="输出路径（默认 build/bundles/<底包文件名去扩展名>-bundle.dat）")
    ap.add_argument("--base", type=Path, default=Path("52E127.dat"), help="原厂 DAT 路径（默认 %(default)s）")
    ap.add_argument("--bank1-version", help="显式指定 Bank 1 版本号")
    ap.add_argument("--inspect", type=Path, help="检查并校验已有 App Hub .dat 的模块清单与 CRC32")
    ap.add_argument("--plain", "--no-color", dest="plain", action="store_true", help="禁用 ANSI 颜色输出")
    args = ap.parse_args(argv)

    if args.list_modules:
        print_modules(plain=args.plain)
        return 0
    if args.inspect:
        print_inspect(args.inspect, plain=args.plain)
        return 0

    with_list = _parse_csv_arg(args.with_modules)
    skip_list = _parse_csv_arg(args.skip_modules)
    no_explicit_action = not (args.all or with_list or skip_list or args.list_modules or args.inspect)
    use_tui = args.tui or (no_explicit_action and sys.stdin.isatty() and sys.stdout.isatty())
    export_sd_apps_dir: Path | None = None

    if use_tui:
        registry = get_module_registry()
        initial_sel: list[str] | None = None
        if with_list:
            initial_sel = with_list
        elif skip_list:
            initial_sel = [k for k in registry if k not in set(skip_list)]
        elif args.all:
            initial_sel = list(registry)
        choice = bundle_tui.run_bundle_tui(
            registry,
            default_out=args.out,
            default_base=args.base,
            default_selected=initial_sel,
            default_bank1=args.bank1_version,
            plain=args.plain,
        )
        if choice is None:
            print("已取消打包。")
            return 0
        names = choice.modules
        skip_list = []
        out_path = choice.out_path
        base_dat = choice.base_dat
        bank1_version = choice.bank1_version
        export_sd_apps_dir = choice.export_sd_apps_dir
    else:
        names = ["all"] if (args.all or not with_list) else with_list
        out_path = args.out or bundle_output(args.base)
        base_dat = args.base
        bank1_version = args.bank1_version

    installers = resolve_modules(names, skip=skip_list)
    stats = build_bundle_dat(
        out_path,
        installers,
        base_dat=base_dat,
        bank1_version=bank1_version,
        quiet=True,
        capture_logs=True,
    )
    print_inspect(out_path, build_stats=stats, plain=args.plain)
    if export_sd_apps_dir is not None and "sd_loader" in names:
        from tools.apps.sd_loader import sd_app_tui

        ready_slugs = [k for k, s in sd_app_tui.get_sd_app_registry().items() if s.ready]
        if ready_slugs:
            reports = sd_app_tui.build_sd_apps(ready_slugs, out_dir=export_sd_apps_dir)
            print()
            print(
                sd_app_tui.render_sd_app_report(
                    reports,
                    out_dir=export_sd_apps_dir,
                    color=bundle_tui.supports_color(plain=args.plain),
                )
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
