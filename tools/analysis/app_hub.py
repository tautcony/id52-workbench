"""ID-52E (v1.27) Multi-App Hub: centralized Flash/NOR/RAM allocator, metadata headers & DAT bundler.

Implements the four-tier storage architecture documented in docs/homebrew-app-dev-guide.md:
  - component1.bin (VA 0xFFE00000): AppTableHeader (0x1AA000) + Code Pool (0x1AC000..0x1FBFFF, 320 KiB)
  - component4.bin (VA 0x05000000): NOR Resource Pool (0xDC0000..0xEFFFF0, 1.25 MiB, 4 KiB aligned)
  - Heap RAM       (0x5F300..0x7D300):
      0x5F300..0x5F4FF (512 B)  : Legacy Screen Saver + Memory Scope
      0x5F500..0x5F53F (64 B)   : Zone 1 - App Hub Control Block
      0x5F540..0x5FD3F (2 KiB)  : Zone 2 - Per-App Static State Pool
      0x5FD40..0x67D3F (32 KiB) : Zone 3 - Foreground Shared Scratchpad
      0x67D40..0x7D300 (~85 KiB): Stock firmware dynamic heap (ROM 0x51FF0)
"""

from __future__ import annotations

import time
import zlib
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into, unpack_from
from typing import Callable

from tools._id52 import dat
from tools.analysis import memory_scope as ms
from tools.analysis.screensaver import BASE

# =============================================================================
# Address Map Constants (ID-52E v1.27)
# =============================================================================
NOR_BASE = 0x05000000

# component1.bin offsets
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
HUB_VER = 0x00010000             # v1.0.0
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

# NOR Resource Flags
NOR_FLAG_RGB565_DIRECT = 1 << 0
NOR_FLAG_PALETTE_RLE = 1 << 1

STOCK_52E127_SHA256 = "e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce"


def _align_up(val: int, align: int) -> int:
    return (val + align - 1) & ~(align - 1)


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
    """Centralized anti-conflict allocator for component1 (code), component4 (NOR), and Heap RAM."""

    def __init__(self, comp1: bytearray, comp4: bytearray) -> None:
        self.comp1 = comp1
        self.comp4 = comp4
        self.code_cursor = CODE_POOL_START
        self.nor_cursor = NOR_POOL_START
        self.ram_cursor = RAM_STATE_START
        self.allocations: list[tuple[str, int, int, str]] = []
        self.descriptors: list[AppDescriptor] = []

        # Push stock firmware heap start past the 3-zone Hub RAM layout
        pack_into(">I", self.comp1, 0x51FF0, STOCK_HEAP_START)

        # Register legacy baseline modules (Screen Saver + Memory Scope) for inventory completeness
        self.descriptors.append(
            AppDescriptor(
                app_id=1,
                flags=FLAG_DUAL_THEME | FLAG_USES_EEPROM,
                app_ver=0x00010000,
                slug="screensaver",
                code_start=BASE + 0x190000,
                code_size=0x18000,
                ram_state_addr=0x5F300,
                ram_state_size=16,
                eeprom_slot=0,
            )
        )
        self.descriptors.append(
            AppDescriptor(
                app_id=2,
                flags=0,
                app_ver=0x00010000,
                slug="mem_scope",
                code_start=BASE + 0x1A8000,
                code_size=0x1000,
                ram_state_addr=0x5F310,
                ram_state_size=0x1F0,
            )
        )

    def _record(self, region: str, start: int, end: int, owner: str) -> None:
        for r, s, e, o in self.allocations:
            if r == region and not (end <= s or start >= e):
                raise ValueError(
                    f"Allocation overlap in {region}: {owner} [{start:#x}..{end:#x}) "
                    f"collides with {o} [{s:#x}..{e:#x})"
                )
        self.allocations.append((region, start, end, owner))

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
        self._record("ram_state", start, end, owner)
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

        # Compute CRC32 over header (with table_crc32=0) + all descriptors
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


def build_bundle_dat(
    out_path: Path,
    app_installers: list[Callable[[BundleContext], None]],
    *,
    base_dat: Path = Path("52E127.dat"),
) -> dict[str, int]:
    """Rebuild a multi-app ID-52E .dat from clean stock 52E127.dat, patching comp1 + comp4."""
    raw = base_dat.read_bytes()
    if sha256(raw).hexdigest() != STOCK_52E127_SHA256:
        raise ValueError(f"Expected unmodified 52E127.dat at {base_dat}")
    components, report = dat.unpack(raw)
    images = [data for _, data in components]

    # Start from Screen Saver + Memory Scope baseline on component1.bin
    comp1 = bytearray(ms.patch(images[0]))
    comp4 = bytearray(images[3])
    ctx = BundleContext(comp1, comp4)

    for installer in app_installers:
        installer(ctx)
    ctx.write_app_table()

    images[0] = bytes(ctx.comp1)
    images[3] = bytes(ctx.comp4)
    blocks = [raw[c["offset"] : c["offset"] + c["stored_size"]] for c in report["components"]]
    # Repack comp0 (component1.bin) and comp3 (component4.bin); preserve comp1 & comp2 verbatim
    out = dat.pack(images, report["header_versions"], preserved=[None, blocks[1], blocks[2], None])
    if [data for _, data in dat.unpack(out)[0]] != images:
        raise ValueError("DAT readback mismatch")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(out)
    code_free = CODE_POOL_END - ctx.code_cursor
    nor_free = NOR_POOL_END - ctx.nor_cursor
    ram_free = RAM_STATE_END - ctx.ram_cursor
    print(
        f"{out_path}  SHA-256 {sha256(out).hexdigest()}\n"
        f"  [App Hub] {len(ctx.descriptors)} apps registered | "
        f"comp1 code free: {code_free} B ({code_free/1024:.2f} KiB) | "
        f"comp4 NOR free: {nor_free} B ({nor_free/1024:.2f} KiB) | "
        f"RAM state free: {ram_free} B (+ {SCRATCHPAD_SIZE//1024} KiB shared scratchpad)"
    )
    return {
        "app_count": len(ctx.descriptors),
        "code_free": code_free,
        "nor_free": nor_free,
        "ram_state_free": ram_free,
    }


def inspect_dat(dat_path: Path) -> list[AppDescriptor]:
    """Verify AppTableHeader + NorResHeader CRCs in any .dat and return installed AppDescriptors."""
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
    for i in range(count):
        d = AppDescriptor.unpack(desc_blob, i * APP_DESC_SIZE)
        if d.nor_res_addr:
            off = d.nor_res_addr - NOR_BASE
            rmagic, rid, rver, rsize, rstride, rflags, _, rcrc = unpack_from(NOR_RES_HDR_FMT, comp4, off)
            if rmagic != NOR_RES_MAGIC or rid != d.app_id:
                raise ValueError(f"NOR header mismatch for {d.slug}: magic={rmagic!r}, id={rid}")
            payload = comp4[off + NOR_RES_HDR_SIZE : off + rsize]
            if (zlib.crc32(payload) & 0xFFFFFFFF) != rcrc:
                raise ValueError(f"NOR resource CRC32 mismatch for {d.slug}")
        apps.append(d)
    return apps
