"""ID-52E (v1.27) Multi-App Hub: unified Flash/NOR/RAM allocator, metadata headers & DAT bundler.

Implements the four-tier storage architecture documented in docs/homebrew-app-dev-guide.md and
integrates all firmware mods under one optional-module installer & resource manager:
  - zh_cn       (app_id=0): Simplified Chinese UI + font glyphs (comp1 Data Pool + comp4 0xD3808C+)
  - screensaver (app_id=1): PLUS Screen Saver (comp1 0x190000..0x197FFF + comp4 NOR logos)
  - mem_scope   (app_id=2): PLUS Memory Channel Scope (comp1 0x1A8000..0x1A8FFF + RAM)
  - game_2048   (app_id=3): Dual-theme 2048 game (comp1 Code Pool + comp4 NOR sprites + RAM)
  - app_info    (app_id=4): Native-menu installed modules status screen (SET->Others->Information->App Hub)

Address Map (ID-52E v1.27):
  - component1.bin (VA 0xFFE00000):
      0x190000..0x197FFF (32 KiB) : Relocated settings table (311+ items), Screen Saver menu & RX code
      0x198000..0x1A7FFF (64 KiB) : Relocatable Data / String Pool (freed by moving SS logos to NOR)
      0x1A8000..0x1A8FFF (4 KiB)  : Memory Scope code & labels
      0x1AA000..0x1AA7FF (2 KiB)  : AppTableHeader (32 B) + up to 31 x 64 B AppDescriptors
      0x1AA800..0x1AAFFF (2 KiB)  : Hub shared data (relocated Main MENU table, direction table)
      0x1AB000..0x1ABFFF (4 KiB)  : Hub dispatcher code reserve
      0x1AC000..0x1FBFFF (320 KiB): Multi-App RX Code Pool (256 B aligned)
  - component4.bin (VA 0x05000000, external 16 MiB parallel NOR Flash):
      0xD3808C..0xDBFFFF (~544 KiB): Chinese font glyph region (guarded via reserve_comp4)
      0xDC0000..0xEFFFF0 (1.25 MiB): NOR Resource Pool (4 KiB aligned, 32 B NorResHeader + CRC32)
  - Heap RAM (0x5F300..0x7D300):
      0x5F300..0x5F4FF (512 B)  : Screen Saver (16 B) + Memory Scope (496 B)
      0x5F500..0x5F53F (64 B)   : Zone 1 - App Hub Control Block
      0x5F540..0x5FD3F (2 KiB)  : Zone 2 - Per-App Static State Pool
      0x5FD40..0x67D3F (32 KiB) : Zone 3 - Foreground Shared Scratchpad
      0x67D40..0x7D300 (~85 KiB): Stock firmware dynamic heap (ROM 0x51FF0)
"""

from __future__ import annotations

import argparse
import re
import time
import zlib
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into, unpack_from
from typing import Callable

from tools._id52 import build as zh_build
from tools._id52 import dat
from tools._id52 import update as update_tool
from tools.analysis.paths import PROBES
from tools.apps.screensaver import BASE, TABLE as SETTINGS_TABLE_OFF

# =============================================================================
# Address Map Constants (ID-52E v1.27)
# =============================================================================
NOR_BASE = 0x05000000

# component1.bin offsets
DATA_POOL_START = 0x198000       # 64 KiB freed by migrating Screen Saver logos to NOR
DATA_POOL_END = 0x1A8000
APP_TABLE_OFF = 0x1AA000
APP_TABLE_LIMIT = 0x1AA800       # 2 KiB for AppTableHeader (32 B) + up to 31 x 64 B AppDescriptors
HUB_DATA_OFF = 0x1AA800          # 2 KiB shared hub data (e.g. relocated Main MENU table)
HUB_CODE_OFF = 0x1AB000          # 4 KiB reserved for App Hub dispatcher code
CODE_POOL_START = 0x1AC000
CODE_POOL_END = 0x1FC000         # 320 KiB dedicated to multi-app RX code
CODE_ALIGN = 0x100               # 256 B alignment per app

# component4.bin (external 16 MiB parallel NOR Flash) offsets
NOR_POOL_START = 0xDC0000        # After CN font reserved region (0xD3808C..0xDBFFFF)
NOR_POOL_END = 0xEFFFF0          # 1,310,704 B (~1.25 MiB) continuous free Bank 1 tail
NOR_ALIGN = 0x1000               # 4 KiB NOR sector alignment

# Internal Heap RAM (3-zone layout)
HUB_RAM_CTRL = 0x5F500           # Zone 1: 64 B Hub control block
RAM_STATE_START = 0x5F540        # Zone 2: 2,048 B Per-App static state pool
RAM_STATE_END = 0x5FD40
SCRATCHPAD_ADDR = 0x5FD40        # Zone 3: 32 KiB Foreground shared scratchpad
SCRATCHPAD_SIZE = 0x8000
STOCK_HEAP_START = SCRATCHPAD_ADDR + SCRATCHPAD_SIZE  # 0x67D40 (~85.7 KiB left for stock firmware)

# Metadata Header Constants
APP_TABLE_MAGIC = b"ID52APPS"
APP_TABLE_VER = 1
HUB_VER = 0x00010200             # v1.2.0 (optional modules + native-menu app_info)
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

STOCK_52E127_SHA256 = "e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce"


def _align_up(val: int, align: int) -> int:
    return (val + align - 1) & ~(align - 1)


@dataclass(frozen=True)
class ModuleSpec:
    name: str
    app_id: int
    priority: int
    deps: tuple[str, ...]
    summary: str
    installer: Callable[["BundleContext"], None]


@dataclass
class AppDescriptor:
    """64-byte self-describing entry stored in component1.bin @ 0x1AA020+."""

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
    def unpack(cls, buf: bytes, offset: int = 0) -> "AppDescriptor":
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
        self.settings_table_relocated = False
        self.next_setting_idx = 311
        self.screen_tables_relocated = False
        self.node_tbl_off = 0x26348
        self.scr_tbl_off = 0x304CC
        self.next_screen_id = 274
        self.next_menu_id = 173

        # Push stock firmware heap start past the 3-zone Hub RAM layout
        pack_into(">I", self.comp1, 0x51FF0, STOCK_HEAP_START)

    def preview_bank1_version(self) -> str:
        """Compute the final Bank 1 version string based on current comp4 changes."""
        bank1_changed = (
            self.comp4[update_tool.BANK1_START : update_tool.BANK1_END]
            != self._stock_comp4[update_tool.BANK1_START : update_tool.BANK1_END]
        )
        return update_tool.resolve_bank1_version(
            self._base_bank1_version, self._bank1_version_override, bank1_changed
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

    def reserve_comp1(self, start: int, end: int, owner: str, *, require_empty: bool = True) -> None:
        """Reserve a fixed component1.bin range (e.g. Screen Saver / Memory Scope) with overlap guard."""
        if require_empty and self.comp1[start:end].strip(b"\xff"):
            raise ValueError(f"component1 region [{start:#x}..{end:#x}) for {owner} is not empty (0xFF)")
        self._record("comp1", start, end, owner)

    def reserve_comp4(self, start: int, end: int, owner: str) -> None:
        """Record an already-placed component4.bin region (e.g. zh_cn font glyphs) for overlap guard."""
        self._record("comp4", start, end, owner)

    def reserve_ram(self, start: int, end: int, owner: str) -> None:
        """Reserve a fixed internal RAM range (e.g. legacy 0x5F300..0x5F4FF) with overlap guard."""
        self._record("ram", start, end, owner)

    def alloc_data(self, size: int, owner: str, *, align: int = 16) -> int:
        """Allocate from the 64 KiB component1.bin relocatable data/string pool (0x198000..0x1A8000)."""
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

    def register_app(self, desc: AppDescriptor) -> None:
        if any(d.app_id == desc.app_id for d in self.descriptors):
            raise ValueError(f"Duplicate app_id {desc.app_id} ({desc.slug})")
        self.descriptors.append(desc)

    def write_app_table(self, timestamp: int | None = None) -> None:
        """Serialize AppTableHeader + AppDescriptors with CRC32 into component1.bin @ 0x1AA000."""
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
    """Relocate the 311-entry settings table (0x2AF58 -> 0x190000) if not already relocated."""
    if ctx.settings_table_relocated:
        return
    ctx.reserve_comp1(SETTINGS_TABLE_OFF, SETTINGS_TABLE_OFF + 0x6000, "settings_table")
    ctx.comp1[SETTINGS_TABLE_OFF : SETTINGS_TABLE_OFF + 311 * 68] = ctx.comp1[0x2AF58:0x301F4]
    rx = bytearray(dat.word_swap(ctx.comp1))
    old_base = pack("<I", 0xFFE2AF58)
    sites = list(re.finditer(re.escape(old_base), rx[:SETTINGS_TABLE_OFF]))
    if len(sites) != 56:
        raise ValueError(f"Unexpected settings descriptor reference count: {len(sites)} != 56")
    for match in sites:
        pc = match.start()
        if rx[pc - 2] != 0xFB or rx[pc - 1] & 15 != 2:
            raise ValueError(f"Unexpected settings descriptor reference at {pc:#x}")
        pack_into("<I", rx, pc, BASE + SETTINGS_TABLE_OFF)
    ctx.comp1[:] = dat.word_swap(rx)
    ctx.settings_table_relocated = True
    ctx.next_setting_idx = 311


EXTRA_SCREEN_SLOTS = 16  # sid 274..289 (16 brand-new native screens for homebrew apps)


def ensure_screen_tables_relocated(ctx: BundleContext) -> None:
    """Relocate NODE_TBL (0x26348, 273x32 B) and SCR_TBL (0x304CC, 274x20 B) into DATA_POOL.

    Allocates 16 extra native screen IDs (sid 274..289) without touching any stock screen
    (such as sid=271 SD Card Mode, sid=272 Charging, or sid=273 LCD Check).
    """
    if ctx.screen_tables_relocated:
        return
    node_stock_size = 273 * 0x20
    scr_stock_size = 274 * 0x14
    node_new_size = (273 + EXTRA_SCREEN_SLOTS) * 0x20
    scr_new_size = (274 + EXTRA_SCREEN_SLOTS) * 0x14

    new_node_off = ctx.alloc_data(node_new_size, "node_table", align=16)
    new_scr_off = ctx.alloc_data(scr_new_size, "screen_table", align=16)

    ctx.comp1[new_node_off : new_node_off + node_new_size] = b"\x00" * node_new_size
    ctx.comp1[new_node_off : new_node_off + node_stock_size] = ctx.comp1[0x26348 : 0x26348 + node_stock_size]
    ctx.comp1[new_scr_off : new_scr_off + scr_new_size] = b"\x00" * scr_new_size
    ctx.comp1[new_scr_off : new_scr_off + scr_stock_size] = ctx.comp1[0x304CC : 0x304CC + scr_stock_size]

    rx = bytearray(dat.word_swap(ctx.comp1))
    for old_va, new_va, expected, label in [
        (0xFFE26348, BASE + new_node_off, 12, "NODE_TBL"),
        (0xFFE304CC, BASE + new_scr_off, 13, "SCR_TBL"),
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

    # Raise the native screen-ID upper-bound check at 0xFFEC6D47 (`CMP #273, R4` -> 273 + EXTRA_SCREEN_SLOTS)
    cmp_off = 0xC6D47
    if rx[cmp_off : cmp_off + 4] != b"\x76\x04\x11\x01":
        raise ValueError(f"Unexpected screen-ID bound instruction at {BASE + cmp_off:#x}: {rx[cmp_off:cmp_off+4].hex()}")
    pack_into("<H", rx, cmp_off + 2, 273 + EXTRA_SCREEN_SLOTS)

    ctx.comp1[:] = dat.word_swap(rx)
    ctx.node_tbl_off = new_node_off
    ctx.scr_tbl_off = new_scr_off
    ctx.screen_tables_relocated = True
    ctx.next_screen_id = 274


# =============================================================================
# Built-in Module Installers & Optional-Selection Resolver
# =============================================================================
def install_zh_cn(ctx: BundleContext, *, words_path: Path | None = None) -> None:
    """Install Simplified Chinese localization via App Hub (Data Pool + guarded comp4 font)."""
    if ctx.descriptors:
        raise ValueError("zh_cn must be installed first (before Screen Saver clones settings table)")
    words = words_path or (zh_build.ROOT / "wordlists/zh_cn_menu.json")
    c1_start = _align_up(ctx.data_cursor, 16)
    info = zh_build.patch_in_memory(
        ctx.comp1,
        ctx.comp4,
        dat_path=ctx.dat_path,
        dat_sha256=ctx.dat_sha256,
        words_path=words,
        c1_alloc_start=c1_start,
        c1_alloc_end=DATA_POOL_END,
    )
    c1_end = _align_up(info["comp1_end"], 16)
    ctx.reserve_comp1(c1_start, c1_end, "zh_cn", require_empty=False)
    ctx.data_cursor = c1_end
    ctx.zh_mapping = info["zh_mapping"]

    font_start, font_end = info["comp4_font_start"], info["comp4_font_end"]
    if font_end > NOR_POOL_START:
        raise ValueError(
            f"zh_cn font region [{font_start:#x}..{font_end:#x}) overflows into NOR_POOL_START ({NOR_POOL_START:#x})"
        )
    ctx.reserve_comp4(font_start, font_end, "zh_cn")

    ctx.register_app(
        AppDescriptor(
            app_id=0,
            flags=FLAG_SYSTEM_LAYER | FLAG_RAW_NOR_RANGE,
            app_ver=0x00010000,
            slug="zh_cn",
            code_start=BASE + c1_start,
            code_size=info["comp1_end"] - c1_start,
            nor_res_addr=NOR_BASE + font_start,
            nor_res_size=font_end - font_start,
        )
    )
    print(
        f"zh_cn (App Hub): comp1 relocated strings={info['comp1_end'] - c1_start} B @ {BASE + c1_start:#010x}, "
        f"comp4 font={info['comp4_font_bytes']:,} B @ {NOR_BASE + font_start:#010x}..{NOR_BASE + font_end:#010x} "
        f"({info['hanzi_count']} hanzi, {info['written']} strings, {info['tiles_redrawn']} tiles)"
    )


def get_module_registry() -> dict[str, ModuleSpec]:
    """Return all registered optional modules keyed by slug."""
    from tools.apps import app_info, game_2048, memory_scope, screensaver

    specs = [
        ModuleSpec("zh_cn", 0, 0, (), "简体中文界面与 559 字库汉化", install_zh_cn),
        ModuleSpec("screensaver", 1, 10, (), "PLUS 屏幕保护（NOR 徽标，释放 64 KiB comp1）", screensaver.install_bundle),
        ModuleSpec("mem_scope", 2, 20, ("screensaver",), "PLUS 存储频道频谱", memory_scope.install_bundle),
        ModuleSpec("game_2048", 3, 30, ("screensaver",), "主菜单第 2 页双主题 2048 游戏", game_2048.install_bundle),
        ModuleSpec("app_info", 4, 90, (), "原生菜单模块状态页（SET->Others->Information->App Hub）", app_info.install_bundle),
    ]
    return {s.name: s for s in specs}


def resolve_modules(
    names: list[str] | None = None,
    *,
    skip: list[str] | None = None,
) -> list[Callable[[BundleContext], None]]:
    """Resolve optional module selection (`names` + `skip`), expand deps, and sort by priority.

    - If `names` is None or contains `"all"`, starts from all registered modules; skipping a
      module that other implicitly-included modules depend on automatically cascade-skips those
      dependents (printing a notice).
    - If a user explicitly requests a module in `names` AND skips one of its dependencies in
      `skip`, raises ValueError with a clear dependency conflict message.
    """
    registry = get_module_registry()
    skip_set = set(skip or ())
    unknown_skip = skip_set - set(registry)
    if unknown_skip:
        raise ValueError(f"Unknown skipped module(s) {sorted(unknown_skip)}; available: {', '.join(registry)}")

    implicit_all = names is None or "all" in names
    explicit_req = set() if implicit_all else set(names)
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

    ordered = sorted(selected, key=lambda k: registry[k].priority)
    return [registry[k].installer for k in ordered]


def build_bundle_dat(
    out_path: Path,
    app_installers: list[Callable[[BundleContext], None]],
    *,
    base_dat: Path = Path("52E127.dat"),
    bank1_version: str | None = None,
) -> dict[str, int | str]:
    """Rebuild a unified multi-app ID-52E .dat from clean stock 52E127.dat (comp1 + comp4)."""
    raw = base_dat.read_bytes()
    actual_sha = sha256(raw).hexdigest()
    if actual_sha != STOCK_52E127_SHA256:
        raise ValueError(f"Expected unmodified 52E127.dat at {base_dat}")
    components, report = dat.unpack(raw)
    images = [data for _, data in components]
    stock_c4 = images[3]
    header_versions = list(report["header_versions"])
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

    for installer in app_installers:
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
    data_free = DATA_POOL_END - ctx.data_cursor
    code_free = CODE_POOL_END - ctx.code_cursor
    nor_free = NOR_POOL_END - ctx.nor_cursor
    ram_free = RAM_STATE_END - ctx.ram_cursor
    print(
        f"{out_path}  SHA-256 {sha256(out).hexdigest()}\n"
        f"  [App Hub] {len(ctx.descriptors)} modules | Bank1: {base_bank1} -> {target_bank1}\n"
        f"  [Space]   comp1 data free: {data_free:,} B ({data_free/1024:.2f} KiB) | "
        f"comp1 code free: {code_free:,} B ({code_free/1024:.2f} KiB)\n"
        f"            comp4 NOR free : {nor_free:,} B ({nor_free/1024:.2f} KiB) | "
        f"RAM state free : {ram_free:,} B (+ {SCRATCHPAD_SIZE//1024} KiB scratchpad)"
    )
    return {
        "app_count": len(ctx.descriptors),
        "bank1_version": target_bank1,
        "data_free": data_free,
        "code_free": code_free,
        "nor_free": nor_free,
        "ram_state_free": ram_free,
    }


def inspect_dat(dat_path: Path) -> list[AppDescriptor]:
    """Verify AppTableHeader + NorResHeader CRCs & NOR non-overlap in any .dat."""
    components, _ = dat.unpack(dat_path.read_bytes())
    comp1, comp4 = components[0][1], components[3][1]

    magic, tbl_ver, count, hub_ver, ts, code_end, nor_end, stored_crc = unpack_from(
        APP_TABLE_HDR_FMT, comp1, APP_TABLE_OFF
    )
    if magic != APP_TABLE_MAGIC:
        raise ValueError(f"No AppTableHeader found at {APP_TABLE_OFF:#x} (got {magic!r})")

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


def print_inspect(dat_path: Path) -> None:
    components, report = dat.unpack(dat_path.read_bytes())
    comp1, _ = components[0][1], components[3][1]
    apps = inspect_dat(dat_path)
    _, _, _, hub_ver, _, code_end, nor_end, stored_crc = unpack_from(
        APP_TABLE_HDR_FMT, comp1, APP_TABLE_OFF
    )
    bank1_ver = report["header_versions"][update_tool.BANK1_FIELD]
    print(f"DAT: {dat_path}  (Bank1={bank1_ver}, Hub=v{(hub_ver>>16)&0xFF}.{(hub_ver>>8)&0xFF}.{hub_ver&0xFF}, CRC32={stored_crc:#010x})")
    print(f"{'ID':>2}  {'Slug':<12} {'Ver':<8} {'comp1 Range':<24} {'comp4 NOR Range':<28} {'RAM':<14} {'Flags'}")
    for d in apps:
        ver = f"{(d.app_ver>>16)&0xFF}.{(d.app_ver>>8)&0xFF}.{d.app_ver&0xFF}"
        c1_str = f"{d.code_start:#010x} ({d.code_size:,} B)" if d.code_size else "-"
        c4_str = f"{d.nor_res_addr:#010x} ({d.nor_res_size:,} B)" if d.nor_res_size else "-"
        ram_str = f"{d.ram_state_addr:#x} ({d.ram_state_size} B)" if d.ram_state_size else "-"
        flags = []
        if d.flags & FLAG_SYSTEM_LAYER:
            flags.append("SYS")
        if d.flags & FLAG_MAIN_MENU:
            flags.append("MENU")
        if d.flags & FLAG_DUAL_THEME:
            flags.append("2THEME")
        if d.flags & FLAG_USES_EEPROM:
            flags.append("EEPROM")
        if d.flags & FLAG_RAW_NOR_RANGE:
            flags.append("RAW_NOR")
        print(f"{d.app_id:>2}  {d.slug:<12} {ver:<8} {c1_str:<24} {c4_str:<28} {ram_str:<14} {','.join(flags) or '-'}")
    code_free = (BASE + CODE_POOL_END) - code_end
    nor_free = (NOR_BASE + NOR_POOL_END) - nor_end
    print(f"Remaining: comp1 code pool={code_free:,} B ({code_free/1024:.2f} KiB) | comp4 NOR pool={nor_free:,} B ({nor_free/1024:.2f} KiB)")


def print_modules() -> None:
    registry = get_module_registry()
    print(f"{'ID':>2}  {'Module':<12} {'Depends':<14} {'Description'}")
    for spec in sorted(registry.values(), key=lambda s: s.priority):
        deps = ",".join(spec.deps) if spec.deps else "-"
        print(f"{spec.app_id:>2}  {spec.name:<12} {deps:<14} {spec.summary}")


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
        description="ID-52E 统一可选模块安装与打包入口（支持按需添加/跳过模块并内置原生菜单状态页）",
    )
    ap.add_argument("--list", "--list-modules", dest="list_modules", action="store_true", help="列出全部可选模块及依赖关系")
    ap.add_argument("--with", "--modules", dest="with_modules", action="append", help="仅安装指定模块（逗号分隔，可重复；默认全选）")
    ap.add_argument("--skip", "--without", dest="skip_modules", action="append", help="跳过指定模块（逗号分隔，可重复）")
    ap.add_argument("--all", action="store_true", help="安装全部模块（默认行为，可配合 --skip 使用）")
    ap.add_argument("--out", type=Path, default=PROBES / "127/bundle/id52-bundle.dat", help="输出 .dat 路径")
    ap.add_argument("--base", type=Path, default=Path("52E127.dat"), help="原厂 52E127.dat 路径")
    ap.add_argument("--bank1-version", help="显式指定 Bank 1 版本号")
    ap.add_argument("--inspect", type=Path, help="检查并校验已有 App Hub .dat 的模块清单与 CRC32")
    args = ap.parse_args(argv)

    if args.list_modules:
        print_modules()
        return 0
    if args.inspect:
        print_inspect(args.inspect)
        return 0

    with_list = _parse_csv_arg(args.with_modules)
    skip_list = _parse_csv_arg(args.skip_modules)
    names = ["all"] if (args.all or not with_list) else with_list
    installers = resolve_modules(names, skip=skip_list)
    build_bundle_dat(args.out, installers, base_dat=args.base, bank1_version=args.bank1_version)
    print_inspect(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
