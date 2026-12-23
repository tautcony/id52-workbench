"""Binary container format (frozen ABI v1) for microSD dynamically loaded RX71M apps (.APP).

Layout (Big-Endian):
    [0x00..0x4F]  80 B SdAppHeader (magic "ID52SD1\\0", abi_major=1, header_size=80)
    [0x50..]      code_size B payload (word-swapped RX71M code + optional unswapped rodata)
    [optional]    asset_size B trailing assets (verified via asset_crc32; read on demand via HostApiTable)

CRC32 covers ``header[0x00:0x4C] + payload`` using standard IEEE 802.3 CRC32 (zlib.crc32).
All offsets and field definitions are derived from ``tools.apps.sd_loader.abi_spec``.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from struct import pack, unpack_from

from tools._id52 import dat
from tools.apps import app_hub as hub
from tools.apps.sd_loader.abi_spec import (
    APP_ABI_MAJOR,
    APP_CRC_PREFIX_SIZE,
    APP_FLAG_PRESWAPPED,
    APP_FLAGS_KNOWN,
    APP_HEADER_SIZE,
    APP_MAGIC,
    APP_VER_DEFAULT,
    CAP_CORE_UI,
    CAP_EEPROM,
    CAP_FS_EXT,
    CAP_FS_READ,
    CAP_FS_WRITE,
    CAP_SPI_FLASH,
    CAP_TICK,
    DEV_APP_MAGIC,
    ERR_BAD_ABI,
    ERR_BAD_CRC,
    ERR_BAD_MAGIC,
    ERR_CLEANUP_FAIL,
    ERR_ENTER_FAIL,
    ERR_MISSING_CAPS,
    ERR_NO_SD,
    ERR_NONE,
    ERR_OPENDIR,
    ERR_OPENFILE,
    ERR_READDIR,
    ERR_TOO_LARGE,
    EXIT_REASON_CHORD,
    EXIT_REASON_ENTER_FAIL,
    EXIT_REASON_NONE,
    EXIT_REASON_NORMAL,
    FD_INVALID,
    FS_ERR_BAD_HANDLE,
    FS_ERR_HANDLE_FULL,
    GRP_FS_EOF,
    HEADER_FMT,
    HEADER_OFFSETS,
    HEADER_PREFIX_FMT,
    HOST_API_COUNT,
    HOST_API_MIN_HEADER_SIZE,
    HOST_API_OFFSETS,
    HOST_API_SIZE,
    HOST_CAPS_V1,
    MAX_OPEN_DIRS,
    MAX_OPEN_FILES,
    format_app_ver,
    min_api_size_for_caps,
)

# Dedicated 32 KiB aligned App Execution Arena (0x0006C000..0x00073FFF)
APP_LOAD_BASE = hub.APP_ARENA_ADDR
APP_ARENA_SIZE = hub.APP_ARENA_SIZE

assert len(pack(HEADER_FMT, APP_MAGIC, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, b"", 0, 0)) == APP_HEADER_SIZE

# Export all HostApiTable v1 byte offsets as module-level constants (derived from abi_spec)
API_ABI_MAJOR = HOST_API_OFFSETS["API_ABI_MAJOR"]
API_SIZE = HOST_API_OFFSETS["API_SIZE"]
API_CAPS = HOST_API_OFFSETS["API_CAPS"]
API_LOADER_VERSION = HOST_API_OFFSETS["API_LOADER_VERSION"]
API_LOAD_BASE = HOST_API_OFFSETS["API_LOAD_BASE"]
API_ARENA_SIZE = HOST_API_OFFSETS["API_ARENA_SIZE"]
API_THEME_ADDR = HOST_API_OFFSETS["API_THEME_ADDR"]
API_LCD_BUF_ADDR = HOST_API_OFFSETS["API_LCD_BUF_ADDR"]
API_SD_STATE_ADDR = HOST_API_OFFSETS["API_SD_STATE_ADDR"]
API_FN_LCD_BLIT = HOST_API_OFFSETS["API_FN_LCD_BLIT"]
API_FN_LCD_FILL = HOST_API_OFFSETS["API_FN_LCD_FILL"]
API_FN_LCD_REFRESH = HOST_API_OFFSETS["API_FN_LCD_REFRESH"]
API_FN_BACKLIGHT = HOST_API_OFFSETS["API_FN_BACKLIGHT"]
API_FN_DRAW_TEXT = HOST_API_OFFSETS["API_FN_DRAW_TEXT"]
API_FN_FILL_STRIP = HOST_API_OFFSETS["API_FN_FILL_STRIP"]
API_FN_BLIT_STRIP = HOST_API_OFFSETS["API_FN_BLIT_STRIP"]
API_FN_REQUEST_TICK = HOST_API_OFFSETS["API_FN_REQUEST_TICK"]
API_FN_FS_OPEN = HOST_API_OFFSETS["API_FN_FS_OPEN"]
API_FN_FS_READ = HOST_API_OFFSETS["API_FN_FS_READ"]
API_FN_FS_WRITE = HOST_API_OFFSETS["API_FN_FS_WRITE"]
API_FN_FS_LSEEK = HOST_API_OFFSETS["API_FN_FS_LSEEK"]
API_FN_FS_CLOSE = HOST_API_OFFSETS["API_FN_FS_CLOSE"]
API_FN_FS_MKDIR = HOST_API_OFFSETS["API_FN_FS_MKDIR"]
API_FN_FS_RMDIR = HOST_API_OFFSETS["API_FN_FS_RMDIR"]
API_FN_FS_OPENDIR = HOST_API_OFFSETS["API_FN_FS_OPENDIR"]
API_FN_FS_READDIR = HOST_API_OFFSETS["API_FN_FS_READDIR"]
API_FN_FS_CLOSEDIR = HOST_API_OFFSETS["API_FN_FS_CLOSEDIR"]
API_FN_FS_UNLINK = HOST_API_OFFSETS["API_FN_FS_UNLINK"]
API_FN_EEPROM_READ = HOST_API_OFFSETS["API_FN_EEPROM_READ"]
API_FN_SPI_INIT = HOST_API_OFFSETS["API_FN_SPI_INIT"]
API_FN_SPI_RESET = HOST_API_OFFSETS["API_FN_SPI_RESET"]
API_FN_SPI_READ = HOST_API_OFFSETS["API_FN_SPI_READ"]
API_FN_SPI_PIN_A = HOST_API_OFFSETS["API_FN_SPI_PIN_A"]
API_FN_SPI_PIN_B = HOST_API_OFFSETS["API_FN_SPI_PIN_B"]
API_FN_FS_MEDIA_INFO = HOST_API_OFFSETS["API_FN_FS_MEDIA_INFO"]
API_FN_FS_STAT = HOST_API_OFFSETS["API_FN_FS_STAT"]
API_FN_FS_RENAME = HOST_API_OFFSETS["API_FN_FS_RENAME"]
API_FN_FS_SETATTR = HOST_API_OFFSETS["API_FN_FS_SETATTR"]
API_FN_FS_SYNC = HOST_API_OFFSETS["API_FN_FS_SYNC"]
API_UTC_OFFSET_ADDR = HOST_API_OFFSETS["API_UTC_OFFSET_ADDR"]


@dataclass(frozen=True)
class SdAppHeader:
    """Parsed 80-byte frozen ABI v1 .APP file header."""

    abi_major: int
    header_size: int
    flags: int
    min_api_size: int
    required_caps: int
    code_size: int
    bss_size: int
    off_on_enter: int
    off_on_key: int
    off_on_render: int
    off_on_exit: int
    asset_offset: int
    asset_size: int
    asset_crc32: int
    title: str
    app_ver: int
    crc32: int


def _pad4(data: bytes) -> bytes:
    rem = len(data) & 3
    return data if rem == 0 else data + b"\x00" * (4 - rem)


def compute_app_crc32(header_prefix: bytes, payload: bytes) -> int:
    """Compute IEEE 802.3 CRC32 over header[0x00:0x4C] followed by stored payload bytes."""
    if len(header_prefix) != APP_CRC_PREFIX_SIZE:
        raise ValueError(f"Expected {APP_CRC_PREFIX_SIZE}-byte header prefix, got {len(header_prefix)}")
    crc = zlib.crc32(header_prefix)
    return zlib.crc32(payload, crc) & 0xFFFFFFFF


def pack_sd_app(
    *,
    title: str,
    rx_code: bytes,
    off_on_enter: int,
    off_on_key: int,
    off_on_render: int,
    off_on_exit: int,
    rodata: bytes = b"",
    bss_size: int = 0,
    assets: bytes = b"",
    required_caps: int = CAP_CORE_UI,
    min_api_size: int | None = None,
    app_ver: int = APP_VER_DEFAULT,
) -> bytes:
    """Pack fetch-order RX71M code + optional unswapped rodata into a frozen ABI v1 .APP binary."""
    if not rx_code:
        raise ValueError("rx_code must be non-empty")
    code_padded = _pad4(rx_code)
    swapped_code = dat.word_swap(code_padded)
    rodata_padded = _pad4(rodata)
    payload = swapped_code + rodata_padded
    code_size = len(payload)

    if bss_size < 0 or code_size + bss_size > APP_ARENA_SIZE:
        raise ValueError(
            f"App memory footprint ({code_size} + {bss_size} B) exceeds {APP_ARENA_SIZE} B arena"
        )
    for name, off in (
        ("off_on_enter", off_on_enter),
        ("off_on_key", off_on_key),
        ("off_on_render", off_on_render),
        ("off_on_exit", off_on_exit),
    ):
        if not 0 <= off < len(rx_code):
            raise ValueError(f"{name} ({off:#x}) out of code range (0..{len(rx_code):#x})")

    resolved_min_api = min_api_size_for_caps(required_caps) if min_api_size is None else min_api_size
    if resolved_min_api < HOST_API_MIN_HEADER_SIZE or (resolved_min_api & 3) != 0:
        raise ValueError(f"Invalid min_api_size: {resolved_min_api}")

    title_bytes = title.encode("ascii")[:16].ljust(16, b"\x00")
    asset_offset = (APP_HEADER_SIZE + code_size) if assets else 0
    asset_size = len(assets)
    asset_crc32 = (zlib.crc32(assets) & 0xFFFFFFFF) if assets else 0

    prefix = pack(
        HEADER_PREFIX_FMT,
        APP_MAGIC,
        APP_ABI_MAJOR,
        APP_HEADER_SIZE,
        APP_FLAG_PRESWAPPED,
        resolved_min_api,
        required_caps,
        code_size,
        bss_size,
        off_on_enter,
        off_on_key,
        off_on_render,
        off_on_exit,
        asset_offset,
        asset_size,
        asset_crc32,
        title_bytes,
        app_ver,
    )
    crc = compute_app_crc32(prefix, payload)
    header = prefix + pack(">I", crc)
    return header + payload + assets


def validate_app_for_host(
    blob: bytes,
    *,
    host_api_size: int = HOST_API_SIZE,
    host_caps: int = HOST_CAPS_V1,
) -> int:
    """Validate a .APP binary using the exact check order and ERR_* codes of the device Loader.

    Returns ``ERR_NONE`` (0) on success, or the matching ``ERR_*`` constant on rejection.
    """
    if len(blob) < APP_HEADER_SIZE:
        return ERR_BAD_MAGIC

    (
        magic,
        abi_major,
        header_size,
        flags,
        min_api_size,
        required_caps,
        code_size,
        bss_size,
        off_on_enter,
        off_on_key,
        off_on_render,
        off_on_exit,
        asset_offset,
        asset_size,
        asset_crc32,
        _title_raw,
        _app_ver,
        crc32,
    ) = unpack_from(HEADER_FMT, blob, 0)

    if magic != APP_MAGIC:
        return ERR_BAD_MAGIC
    if header_size != APP_HEADER_SIZE:
        return ERR_BAD_MAGIC
    if abi_major != APP_ABI_MAJOR:
        return ERR_BAD_ABI
    if not (flags & APP_FLAG_PRESWAPPED) or (flags & ~APP_FLAGS_KNOWN):
        return ERR_BAD_ABI
    if min_api_size < HOST_API_MIN_HEADER_SIZE or (min_api_size & 3) != 0 or min_api_size > host_api_size:
        return ERR_BAD_ABI
    if (required_caps & ~host_caps) != 0:
        return ERR_MISSING_CAPS
    if (
        code_size == 0
        or (code_size & 3) != 0
        or code_size > APP_ARENA_SIZE
        or bss_size > APP_ARENA_SIZE
        or code_size + bss_size > APP_ARENA_SIZE
    ):
        return ERR_TOO_LARGE
    if (
        off_on_enter >= code_size
        or off_on_key >= code_size
        or off_on_render >= code_size
        or off_on_exit >= code_size
    ):
        return ERR_BAD_MAGIC
    if asset_size == 0:
        if asset_offset != 0 or asset_crc32 != 0:
            return ERR_BAD_MAGIC
    else:
        if asset_offset < APP_HEADER_SIZE + code_size or asset_offset + asset_size > len(blob):
            return ERR_BAD_MAGIC
    if len(blob) < APP_HEADER_SIZE + code_size:
        return ERR_BAD_MAGIC

    payload = blob[APP_HEADER_SIZE : APP_HEADER_SIZE + code_size]
    expected_crc = compute_app_crc32(blob[:APP_CRC_PREFIX_SIZE], payload)
    if crc32 != expected_crc:
        return ERR_BAD_CRC

    return ERR_NONE


def unpack_sd_app(
    blob: bytes,
    *,
    host_api_size: int = HOST_API_SIZE,
    host_caps: int = HOST_CAPS_V1,
    verify_assets_crc: bool = True,
) -> tuple[SdAppHeader, bytes, bytes]:
    """Parse and validate a frozen ABI v1 .APP binary, returning ``(header, payload, assets)``."""
    if len(blob) < APP_HEADER_SIZE:
        raise ValueError(f".app too small: {len(blob)} B < {APP_HEADER_SIZE} B")

    (
        magic,
        abi_major,
        header_size,
        flags,
        min_api_size,
        required_caps,
        code_size,
        bss_size,
        off_on_enter,
        off_on_key,
        off_on_render,
        off_on_exit,
        asset_offset,
        asset_size,
        asset_crc32,
        title_raw,
        app_ver,
        crc32,
    ) = unpack_from(HEADER_FMT, blob, 0)

    if magic == DEV_APP_MAGIC:
        raise ValueError(f"Unsupported legacy dev .app magic: {magic!r} (expected {APP_MAGIC!r})")
    if magic != APP_MAGIC:
        raise ValueError(f"Bad .app magic: {magic!r}")
    if header_size != APP_HEADER_SIZE:
        raise ValueError(f"Unsupported .app header_size: {header_size} (expected {APP_HEADER_SIZE})")
    if abi_major != APP_ABI_MAJOR:
        raise ValueError(f"Unsupported .app ABI major version: {abi_major}")
    if not (flags & APP_FLAG_PRESWAPPED) or (flags & ~APP_FLAGS_KNOWN):
        raise ValueError(f"Unsupported .app flags: {flags:#x}")
    if min_api_size < HOST_API_MIN_HEADER_SIZE or (min_api_size & 3) != 0 or min_api_size > host_api_size:
        raise ValueError(f"Incompatible min_api_size: {min_api_size} (host supports {host_api_size})")
    if (required_caps & ~host_caps) != 0:
        missing = required_caps & ~host_caps
        raise ValueError(f"Missing required host capabilities: {missing:#x} (required={required_caps:#x}, host={host_caps:#x})")
    if code_size == 0 or (code_size & 3) != 0:
        raise ValueError(f"Invalid code_size: {code_size}")
    if code_size + bss_size > APP_ARENA_SIZE:
        raise ValueError(f"App exceeds arena: {code_size} + {bss_size} > {APP_ARENA_SIZE}")
    if len(blob) < APP_HEADER_SIZE + code_size:
        raise ValueError(f"Truncated .app payload: {len(blob)} < {APP_HEADER_SIZE + code_size}")
    for name, off in (
        ("off_on_enter", off_on_enter),
        ("off_on_key", off_on_key),
        ("off_on_render", off_on_render),
        ("off_on_exit", off_on_exit),
    ):
        if off >= code_size:
            raise ValueError(f"{name} ({off:#x}) >= code_size ({code_size:#x})")

    payload = blob[APP_HEADER_SIZE : APP_HEADER_SIZE + code_size]
    expected_crc = compute_app_crc32(blob[:APP_CRC_PREFIX_SIZE], payload)
    if crc32 != expected_crc:
        raise ValueError(f"CRC32 mismatch: header={crc32:#010x}, actual={expected_crc:#010x}")

    assets = b""
    if asset_size == 0:
        if asset_offset != 0 or asset_crc32 != 0:
            raise ValueError(f"Non-zero asset_offset/crc32 with asset_size=0: off={asset_offset:#x}, crc={asset_crc32:#x}")
    else:
        if asset_offset < APP_HEADER_SIZE + code_size or asset_offset + asset_size > len(blob):
            raise ValueError(f"Invalid asset range: {asset_offset:#x}..{asset_offset + asset_size:#x}")
        assets = blob[asset_offset : asset_offset + asset_size]
        if verify_assets_crc:
            actual_asset_crc = zlib.crc32(assets) & 0xFFFFFFFF
            if actual_asset_crc != asset_crc32:
                raise ValueError(
                    f"Asset CRC32 mismatch: header={asset_crc32:#010x}, actual={actual_asset_crc:#010x}"
                )

    title = title_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    header = SdAppHeader(
        abi_major=abi_major,
        header_size=header_size,
        flags=flags,
        min_api_size=min_api_size,
        required_caps=required_caps,
        code_size=code_size,
        bss_size=bss_size,
        off_on_enter=off_on_enter,
        off_on_key=off_on_key,
        off_on_render=off_on_render,
        off_on_exit=off_on_exit,
        asset_offset=asset_offset,
        asset_size=asset_size,
        asset_crc32=asset_crc32,
        title=title,
        app_ver=app_ver,
        crc32=crc32,
    )
    return header, payload, assets


__all__ = [
    "API_ABI_MAJOR",
    "API_ARENA_SIZE",
    "API_CAPS",
    "API_FN_BACKLIGHT",
    "API_FN_BLIT_STRIP",
    "API_FN_DRAW_TEXT",
    "API_FN_EEPROM_READ",
    "API_FN_FILL_STRIP",
    "API_FN_FS_CLOSE",
    "API_FN_FS_CLOSEDIR",
    "API_FN_FS_LSEEK",
    "API_FN_FS_MEDIA_INFO",
    "API_FN_FS_MKDIR",
    "API_FN_FS_OPEN",
    "API_FN_FS_OPENDIR",
    "API_FN_FS_READ",
    "API_FN_FS_READDIR",
    "API_FN_FS_RENAME",
    "API_FN_FS_RMDIR",
    "API_FN_FS_SETATTR",
    "API_FN_FS_STAT",
    "API_FN_FS_SYNC",
    "API_FN_FS_UNLINK",
    "API_FN_FS_WRITE",
    "API_FN_LCD_BLIT",
    "API_FN_LCD_FILL",
    "API_FN_LCD_REFRESH",
    "API_FN_REQUEST_TICK",
    "API_FN_SPI_INIT",
    "API_FN_SPI_PIN_A",
    "API_FN_SPI_PIN_B",
    "API_FN_SPI_READ",
    "API_FN_SPI_RESET",
    "API_LCD_BUF_ADDR",
    "API_LOAD_BASE",
    "API_LOADER_VERSION",
    "API_SD_STATE_ADDR",
    "API_SIZE",
    "API_THEME_ADDR",
    "API_UTC_OFFSET_ADDR",
    "APP_ABI_MAJOR",
    "APP_ARENA_SIZE",
    "APP_CRC_PREFIX_SIZE",
    "APP_FLAG_PRESWAPPED",
    "APP_FLAGS_KNOWN",
    "APP_HEADER_SIZE",
    "APP_LOAD_BASE",
    "APP_MAGIC",
    "APP_VER_DEFAULT",
    "CAP_CORE_UI",
    "CAP_EEPROM",
    "CAP_FS_EXT",
    "CAP_FS_READ",
    "CAP_FS_WRITE",
    "CAP_SPI_FLASH",
    "CAP_TICK",
    "DEV_APP_MAGIC",
    "ERR_BAD_ABI",
    "ERR_BAD_CRC",
    "ERR_BAD_MAGIC",
    "ERR_CLEANUP_FAIL",
    "ERR_ENTER_FAIL",
    "ERR_MISSING_CAPS",
    "ERR_NO_SD",
    "ERR_NONE",
    "ERR_OPENDIR",
    "ERR_OPENFILE",
    "ERR_READDIR",
    "ERR_TOO_LARGE",
    "EXIT_REASON_CHORD",
    "EXIT_REASON_ENTER_FAIL",
    "EXIT_REASON_NONE",
    "EXIT_REASON_NORMAL",
    "FD_INVALID",
    "FS_ERR_BAD_HANDLE",
    "FS_ERR_HANDLE_FULL",
    "GRP_FS_EOF",
    "HEADER_FMT",
    "HEADER_OFFSETS",
    "HEADER_PREFIX_FMT",
    "HOST_API_COUNT",
    "HOST_API_MIN_HEADER_SIZE",
    "HOST_API_OFFSETS",
    "HOST_API_SIZE",
    "HOST_CAPS_V1",
    "MAX_OPEN_DIRS",
    "MAX_OPEN_FILES",
    "SdAppHeader",
    "compute_app_crc32",
    "format_app_ver",
    "min_api_size_for_caps",
    "pack_sd_app",
    "unpack_sd_app",
    "validate_app_for_host",
]
