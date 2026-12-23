"""Machine-readable ABI v1 specification for ID-52E microSD dynamic apps (.APP).

Single source of truth for:
  - Frozen 80-byte ``SdAppHeader`` field offsets, widths, and struct format
  - Frozen 136-byte ``HostApiTable`` field/function offsets, capabilities, and contracts
  - Capability bitmasks, exit reasons, loader error codes, and managed FS error codes

After the first release freeze, existing fields and offsets are immutable:
  - Never move, reuse, or change the semantics of an existing offset.
  - New host APIs may only be appended at the end (increasing ``HOST_API_SIZE``) and
    gated behind a new ``CAP_*`` bit.
"""

from __future__ import annotations

from dataclasses import dataclass

# =============================================================================
# Container & Memory Constants (Frozen ABI v1)
# =============================================================================
APP_MAGIC = b"ID52SD1\x00"          # Release v1 magic (distinct from dev b"ID52APP\x00")
DEV_APP_MAGIC = b"ID52APP\x00"      # Pre-freeze dev magic (explicitly rejected)
APP_ABI_MAJOR = 1
APP_HEADER_SIZE = 80                # 0x50 bytes (fixed for ABI v1)
APP_CRC_PREFIX_SIZE = 76            # 0x4C bytes: header[0x00:0x4C] covered by CRC32
APP_FLAG_PRESWAPPED = 1 << 0        # RX71M code is pre-word-swapped (32-bit)
APP_FLAGS_KNOWN = APP_FLAG_PRESWAPPED
APP_VER_DEFAULT = 0x00010000        # Default app_ver: v1.0.0 (0x00MMmmpp)

# =============================================================================
# Capability Bitmasks (required_caps / HostApiTable.caps)
# =============================================================================
CAP_CORE_UI = 1 << 0        # LCD blit/fill/refresh/backlight/draw_text/fill_strip/blit_strip/LCD_BUF
CAP_TICK = 1 << 1           # Cooperative next-frame tick (request_tick, ST_RUNNING only)
CAP_FS_READ = 1 << 2        # Managed read-only FS: open(RO)/read/lseek/close/opendir/readdir/closedir
CAP_FS_WRITE = 1 << 3       # Managed write FS: open(RW)/write/mkdir/rmdir/unlink
CAP_EEPROM = 1 << 4         # Native eeprom_read
CAP_SPI_FLASH = 1 << 5      # External SPI NOR Flash (SCIFA10) init/reset/read/pin_a/pin_b
CAP_FS_EXT = 1 << 6         # Extended FS & clock metadata: media_info/stat/rename/setattr/sync/utc_offset
HOST_CAPS_V1 = (
    CAP_CORE_UI
    | CAP_TICK
    | CAP_FS_READ
    | CAP_FS_WRITE
    | CAP_EEPROM
    | CAP_SPI_FLASH
    | CAP_FS_EXT
)

# =============================================================================
# Exit Reasons passed to on_exit(R1 = &HostApiTable, R2 = reason)
# =============================================================================
EXIT_REASON_NONE = 0
EXIT_REASON_NORMAL = 1       # App on_key returned 2
EXIT_REASON_CHORD = 2        # User held [MENU]+[VFO] emergency exit chord
EXIT_REASON_ENTER_FAIL = 3   # App on_enter returned non-zero

# =============================================================================
# Loader Error Codes (shared between device Loader and offline validator)
# =============================================================================
ERR_NONE = 0
ERR_NO_SD = 1
ERR_OPENDIR = 2
ERR_READDIR = 3
ERR_OPENFILE = 4
ERR_BAD_MAGIC = 5
ERR_BAD_ABI = 6
ERR_MISSING_CAPS = 7
ERR_TOO_LARGE = 8
ERR_BAD_CRC = 9
ERR_ENTER_FAIL = 10
ERR_CLEANUP_FAIL = 11

# Managed FS handle table limits & error codes
MAX_OPEN_FILES = 4
MAX_OPEN_DIRS = 2
FD_INVALID = 0xFFFFFFFF
FS_ERR_HANDLE_FULL = 0xFFFFFE01     # Negative s32: app exceeded Loader handle table capacity
FS_ERR_BAD_HANDLE = 0xFFFFFE02      # Negative s32: handle not registered / already closed
GRP_FS_EOF = 0xFFFFB97E             # Confirmed GRP_FS end-of-directory return code (all ID-52E fw 1.22..1.27)


@dataclass(frozen=True)
class HeaderField:
    name: str
    offset: int
    size: int
    fmt: str
    description: str


@dataclass(frozen=True)
class ApiEntry:
    name: str
    offset: int
    kind: str               # "u32" | "addr" | "fn"
    cap: int                # Required CAP_* bit (0 = always present in header)
    signature: str
    stages: str             # Allowed callback stages
    blocking: bool
    ownership: str


HEADER_SPEC: tuple[HeaderField, ...] = (
    HeaderField("magic", 0x00, 8, "8s", "Fixed 8-byte release magic 'ID52SD1\\0'"),
    HeaderField("abi_major", 0x08, 2, "H", "ABI major version (must equal 1)"),
    HeaderField("header_size", 0x0A, 2, "H", "Header length in bytes (must equal 80)"),
    HeaderField("flags", 0x0C, 2, "H", "Container flags (bit0=APP_FLAG_PRESWAPPED required)"),
    HeaderField("min_api_size", 0x0E, 2, "H", "Minimum HostApiTable byte size required by app"),
    HeaderField("required_caps", 0x10, 4, "I", "Bitmask of host capabilities required by app"),
    HeaderField("code_size", 0x14, 4, "I", "Payload length (word-swapped code + rodata), >0, 4B aligned"),
    HeaderField("bss_size", 0x18, 4, "I", "Zero-initialized .bss length; code_size + bss_size <= 0x8000"),
    HeaderField("off_on_enter", 0x1C, 4, "I", "on_enter(R1=&HostApiTable)->R1 offset (< code_size)"),
    HeaderField("off_on_key", 0x20, 4, "I", "on_key(R1=r0,R2=r1,R3=r2)->R1 offset (< code_size)"),
    HeaderField("off_on_render", 0x24, 4, "I", "on_render(R1=&HostApiTable)->void offset (< code_size)"),
    HeaderField("off_on_exit", 0x28, 4, "I", "on_exit(R1=&HostApiTable,R2=reason)->void offset (< code_size)"),
    HeaderField("asset_offset", 0x2C, 4, "I", "Trailing asset start offset (0 if asset_size==0, else >= 80+code_size)"),
    HeaderField("asset_size", 0x30, 4, "I", "Trailing asset byte length (0 if none)"),
    HeaderField("asset_crc32", 0x34, 4, "I", "IEEE CRC32 of trailing assets (0 if asset_size==0)"),
    HeaderField("title", 0x38, 16, "16s", "NUL-padded ASCII title (max 16 B)"),
    HeaderField("app_ver", 0x48, 4, "I", "App version 0x00MMmmpp (major<<16 | minor<<8 | patch)"),
    HeaderField("crc32", 0x4C, 4, "I", "IEEE 802.3 CRC32 over header[0x00:0x4C] + payload"),
)

HOST_API_SPEC: tuple[ApiEntry, ...] = (
    # Table header & constants (0x00..0x20)
    ApiEntry("API_ABI_MAJOR", 0x00, "u32", 0, "u32 = 1", "any", False, "read-only"),
    ApiEntry("API_SIZE", 0x04, "u32", 0, "u32 = HostApiTable size in bytes (136)", "any", False, "read-only"),
    ApiEntry("API_CAPS", 0x08, "u32", 0, "u32 = supported CAP_* bitmask", "any", False, "read-only"),
    ApiEntry("API_LOADER_VERSION", 0x0C, "u32", 0, "u32 = loader version (diagnostic only)", "any", False, "read-only"),
    ApiEntry("API_LOAD_BASE", 0x10, "addr", 0, "u32 = 0x0006C000", "any", False, "app arena"),
    ApiEntry("API_ARENA_SIZE", 0x14, "u32", 0, "u32 = 0x00008000 (32 KiB)", "any", False, "app arena"),
    ApiEntry("API_THEME_ADDR", 0x18, "addr", CAP_CORE_UI, "u8* theme (0=light, 1=dark)", "any", False, "read-only"),
    ApiEntry("API_LCD_BUF_ADDR", 0x1C, "addr", CAP_CORE_UI, "u16* 320x16 RGB565 strip buf", "on_render", False, "borrowed during on_render only"),
    ApiEntry("API_SD_STATE_ADDR", 0x20, "addr", CAP_FS_READ, "u8* SD mount state (4=mounted)", "any", False, "read-only"),
    # Core UI & Tick (0x24..0x40)
    ApiEntry("API_FN_LCD_BLIT", 0x24, "fn", CAP_CORE_UI, "(R1=h,R2=w,R3=&{x,y},R4=rgb565_be)->void", "on_render", True, "caller-owned pixel buf"),
    ApiEntry("API_FN_LCD_FILL", 0x28, "fn", CAP_CORE_UI, "(R1=color_id,R2=rect_ptr)->void", "on_render", True, "none"),
    ApiEntry("API_FN_LCD_REFRESH", 0x2C, "fn", CAP_CORE_UI, "()->void", "on_render/on_key", False, "none"),
    ApiEntry("API_FN_BACKLIGHT", 0x30, "fn", CAP_CORE_UI, "()->void", "any", False, "none"),
    ApiEntry("API_FN_DRAW_TEXT", 0x34, "fn", CAP_CORE_UI, "(R1=cstr,R2=y,R3=fg,R4=bg)->void", "on_render", True, "uses LCD_BUF"),
    ApiEntry("API_FN_FILL_STRIP", 0x38, "fn", CAP_CORE_UI, "(R1=rgb565)->void", "on_render", False, "fills LCD_BUF"),
    ApiEntry("API_FN_BLIT_STRIP", 0x3C, "fn", CAP_CORE_UI, "(R1=y)->void", "on_render", True, "flushes LCD_BUF"),
    ApiEntry("API_FN_REQUEST_TICK", 0x40, "fn", CAP_TICK, "()->void (ST_RUNNING only)", "on_render/on_key", False, "cleared on exit"),
    # Managed File & Directory wrappers (0x44..0x6C) -- Loader tracks handles & in-flight count
    ApiEntry("API_FN_FS_OPEN", 0x44, "fn", CAP_FS_READ, "(R1=path,R2=mode,R3=&fd,R4=attr)->R1=rc", "on_enter/on_render/on_exit", True, "Loader registers fd (max 4)"),
    ApiEntry("API_FN_FS_READ", 0x48, "fn", CAP_FS_READ, "(R1=fd,R2=buf,R3=len,R4=&out)->R1=rc", "on_enter/on_render/on_exit", True, "caller-owned buf"),
    ApiEntry("API_FN_FS_WRITE", 0x4C, "fn", CAP_FS_WRITE, "(R1=fd,R2=buf,R3=len,R4=&out)->R1=rc", "on_enter/on_render/on_exit", True, "caller-owned buf"),
    ApiEntry("API_FN_FS_LSEEK", 0x50, "fn", CAP_FS_READ, "(R1=fd,R2=off,R3=whence,R4=&pos)->R1=rc", "on_enter/on_render/on_exit", True, "none"),
    ApiEntry("API_FN_FS_CLOSE", 0x54, "fn", CAP_FS_READ, "(R1=fd)->R1=rc", "on_enter/on_render/on_exit", True, "Loader unregisters fd"),
    ApiEntry("API_FN_FS_MKDIR", 0x58, "fn", CAP_FS_WRITE, "(R1=path,R2=mode,R3=attr)->R1=rc", "on_enter/on_render/on_exit", True, "none"),
    ApiEntry("API_FN_FS_RMDIR", 0x5C, "fn", CAP_FS_WRITE, "(R1=path,R2=flags)->R1=rc", "on_enter/on_render/on_exit", True, "none"),
    ApiEntry("API_FN_FS_OPENDIR", 0x60, "fn", CAP_FS_READ, "(R1=path,R2=&dir_fd,R3=attr)->R1=rc", "on_enter/on_render/on_exit", True, "Loader registers dir_fd (max 2)"),
    ApiEntry("API_FN_FS_READDIR", 0x64, "fn", CAP_FS_READ, "(R1=dir_fd,R2=dirent)->R1=rc", "on_enter/on_render/on_exit", True, "caller-owned dirent"),
    ApiEntry("API_FN_FS_CLOSEDIR", 0x68, "fn", CAP_FS_READ, "(R1=dir_fd)->R1=rc", "on_enter/on_render/on_exit", True, "Loader unregisters dir_fd"),
    ApiEntry("API_FN_FS_UNLINK", 0x6C, "fn", CAP_FS_WRITE, "(R1=path,R2=flags)->R1=rc", "on_enter/on_render/on_exit", True, "none"),
    # Hardware Storage APIs (0x70..0x84)
    ApiEntry("API_FN_EEPROM_READ", 0x70, "fn", CAP_EEPROM, "(R1=addr,R2=dst,R3=len)->R1=u8 status (0=success)", "on_render/on_enter", True, "caller-owned dst"),
    ApiEntry("API_FN_SPI_INIT", 0x74, "fn", CAP_SPI_FLASH, "()->void", "on_render/on_exit", True, "app must teardown in on_exit"),
    ApiEntry("API_FN_SPI_RESET", 0x78, "fn", CAP_SPI_FLASH, "()->void", "on_render/on_exit", True, "hardware state"),
    ApiEntry("API_FN_SPI_READ", 0x7C, "fn", CAP_SPI_FLASH, "(R1=off,R2=len,R3=dst)->R1=busy timeout (0=success,1=timeout)", "on_render", True, "caller-owned dst"),
    ApiEntry("API_FN_SPI_PIN_A", 0x80, "fn", CAP_SPI_FLASH, "(R1=pin,R2=val)->void", "on_render/on_exit", False, "hardware pin"),
    ApiEntry("API_FN_SPI_PIN_B", 0x84, "fn", CAP_SPI_FLASH, "(R1=pin,R2=mode)->void", "on_render/on_exit", False, "hardware pin"),
    # Extended FS & Clock Metadata APIs (0x88..0x9C, additive ABI v1.1 under CAP_FS_EXT)
    ApiEntry("API_FN_FS_MEDIA_INFO", 0x88, "fn", CAP_FS_EXT, "(R1=max_entries,R2=entries_buf,R3=&out_count)->R1=rc", "on_enter/on_render/on_exit", True, "caller-owned 128B*N buf"),
    ApiEntry("API_FN_FS_STAT", 0x8C, "fn", CAP_FS_EXT, "(R1=path,R2=attr_52B_out)->R1=rc", "on_enter/on_render/on_exit", True, "caller-owned 52B attr buf"),
    ApiEntry("API_FN_FS_RENAME", 0x90, "fn", CAP_FS_EXT, "(R1=old_path,R2=new_path)->R1=rc", "on_enter/on_render/on_exit", True, "none"),
    ApiEntry("API_FN_FS_SETATTR", 0x94, "fn", CAP_FS_EXT, "(R1=path,R2=attr_52B)->R1=rc", "on_enter/on_render/on_exit", True, "caller-owned 52B attr buf"),
    ApiEntry("API_FN_FS_SYNC", 0x98, "fn", CAP_FS_EXT, "(R1=dev_or_path,R2=flags)->R1=rc", "on_enter/on_render/on_exit", True, "none"),
    ApiEntry("API_UTC_OFFSET_ADDR", 0x9C, "addr", CAP_FS_EXT, "u8*/s16* radio UTC Offset setting RAM address", "any", False, "read-only"),
)

# Derived layout tables & integrity assertions
HEADER_OFFSETS: dict[str, int] = {f.name: f.offset for f in HEADER_SPEC}
HEADER_FMT: str = ">" + "".join(f.fmt for f in HEADER_SPEC)
HEADER_PREFIX_FMT: str = ">" + "".join(f.fmt for f in HEADER_SPEC if f.offset < APP_CRC_PREFIX_SIZE)

HOST_API_OFFSETS: dict[str, int] = {e.name: e.offset for e in HOST_API_SPEC}
HOST_API_COUNT: int = len(HOST_API_SPEC)
HOST_API_SIZE: int = HOST_API_COUNT * 4
HOST_API_MIN_HEADER_SIZE: int = 0x18  # abi_major..arena_size

# Self-consistency checks at import time
_cur = 0
for _f in HEADER_SPEC:
    assert _f.offset == _cur, f"Header field {_f.name} offset {_f.offset:#x} != {_cur:#x}"
    _cur += _f.size
assert _cur == APP_HEADER_SIZE

for _i, _e in enumerate(HOST_API_SPEC):
    assert _e.offset == _i * 4, f"HostApiTable entry {_e.name} offset {_e.offset:#x} != {_i * 4:#x}"


def min_api_size_for_caps(required_caps: int) -> int:
    """Return the minimum HostApiTable byte size covering all entries matching ``required_caps``."""
    max_end = HOST_API_MIN_HEADER_SIZE
    for entry in HOST_API_SPEC:
        if entry.cap == 0 or (required_caps & entry.cap):
            max_end = max(max_end, entry.offset + 4)
    return max_end


def format_app_ver(ver: int) -> str:
    """Format a packed 0x00MMmmpp version integer as ``vM.m.p`` (or ``---`` if 0)."""
    if ver == 0:
        return "---"
    major = (ver >> 16) & 0xFF
    minor = (ver >> 8) & 0xFF
    patch = ver & 0xFF
    return f"v{major}.{minor}.{patch}"
