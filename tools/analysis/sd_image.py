"""Build a small MBR + FAT32 SD card image for emulator experiments."""
import argparse
from pathlib import Path
import struct

SECTOR = 512


MIN_FAT16_CLUSTERS = 4085
MAX_FAT16_CLUSTERS = 65524
MIN_FAT32_CLUSTERS = 65525
MIN_CARD_BYTES = 1024 * SECTOR  # 512 KiB (SdCard minimum)
MIN_FORMATTABLE_BYTES = 128 * 1024 * 1024  # ID-52 Format formats <= 64 MiB as unmountable FAT12


def _check_card_size(size: int) -> int:
    if size < MIN_CARD_BYTES or size % SECTOR:
        raise ValueError(f"SD image size must be a multiple of {SECTOR} bytes and at least {MIN_CARD_BYTES} bytes")
    return size // SECTOR


def make_fat32_image(size: int = 64 * 1024 * 1024, label: bytes = b"ID52SD", *, spc: int = 1,
                     files: dict[bytes, bytes] | None = None) -> bytearray:
    """Return a bytearray holding one FAT32 partition starting at LBA 2048.

    ``files`` maps 8.3 names (11 bytes, space padded, e.g. ``b"README  TXT"``)
    to contents; they are placed in the root directory.
    """
    total = _check_card_size(size)
    start = 2048
    part = total - start
    if part <= 0:
        raise ValueError("FAT32 image is too small for partition offset")
    reserved, nfats = 32, 2
    clusters = part // spc
    fat_sectors = (clusters * 4 + SECTOR - 1) // SECTOR + 1
    data0 = reserved + nfats * fat_sectors
    data_clusters = (part - data0) // spc
    if data_clusters < MIN_FAT32_CLUSTERS:
        raise ValueError(
            f"FAT32 requires at least {MIN_FAT32_CLUSTERS} clusters (got {data_clusters} for {size // (1024 * 1024)} MiB, spc={spc})"
        )
    img = bytearray(size)

    mbr = bytearray(SECTOR)
    mbr[446 + 4] = 0x0C
    mbr[446 + 8:446 + 16] = struct.pack("<II", start, part)
    mbr[510:512] = b"\x55\xaa"
    img[:SECTOR] = mbr

    boot = bytearray(SECTOR)
    boot[0:3] = b"\xeb\x58\x90"
    boot[3:11] = b"ID52MKFS"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, SECTOR, spc, reserved, nfats, 0, 0, 0xF8, 0, 63, 255, start, part)
    struct.pack_into("<IHHIHH", boot, 36, fat_sectors, 0, 0, 2, 1, 6)
    boot[64:67] = b"\x80\x00\x29"
    struct.pack_into("<I", boot, 67, 0x1D520001)
    boot[71:82] = label.ljust(11)
    boot[82:90] = b"FAT32   "
    boot[510:512] = b"\x55\xaa"
    base = start * SECTOR
    img[base:base + SECTOR] = boot
    img[base + 6 * SECTOR:base + 7 * SECTOR] = boot
    fsinfo = bytearray(SECTOR)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)
    struct.pack_into("<III", fsinfo, 484, 0x61417272, 0xFFFFFFFF, 0xFFFFFFFF)
    fsinfo[510:512] = b"\x55\xaa"
    img[base + SECTOR:base + 2 * SECTOR] = fsinfo

    fat = bytearray(fat_sectors * SECTOR)
    struct.pack_into("<III", fat, 0, 0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF)  # media, EOC, root dir
    root = bytearray(spc * SECTOR)
    root[0:11] = label.ljust(11)
    root[11] = 0x08
    nxt, entry = 3, 32
    data_area = base + data0 * SECTOR
    for name, content in (files or {}).items():
        need = max((len(content) + spc * SECTOR - 1) // (spc * SECTOR), 1)
        first = nxt
        for i in range(need):
            struct.pack_into("<I", fat, (nxt + i) * 4, nxt + i + 1 if i + 1 < need else 0x0FFFFFFF)
        off = data_area + (first - 2) * spc * SECTOR
        img[off:off + len(content)] = content
        root[entry:entry + 11] = name
        root[entry + 11] = 0x20
        struct.pack_into("<HH", root, entry + 20, first >> 16, 0)
        struct.pack_into("<HI", root, entry + 26, first & 0xFFFF, len(content))
        nxt += need
        entry += 32
    for n in range(nfats):
        off = base + (reserved + n * fat_sectors) * SECTOR
        img[off:off + len(fat)] = fat
    img[data_area:data_area + len(root)] = root
    return img


def make_fat16_image(size: int = 16 * 1024 * 1024, label: bytes = b"ID52SD", *, spc: int | None = None) -> bytearray:
    """Return a bytearray holding one FAT16 partition starting at LBA 2048."""
    total = _check_card_size(size)
    start = 2048
    part = total - start
    reserved, nfats, root_entries = 1, 2, 512
    root_sectors = (root_entries * 32 + SECTOR - 1) // SECTOR
    if part <= reserved + root_sectors:
        raise ValueError("FAT16 image is too small for partition metadata")

    def _layout(cand_spc: int) -> tuple[int, int] | None:
        avail = part - reserved - root_sectors
        fat_sectors = (avail // cand_spc * 2 + SECTOR - 1) // SECTOR + 1
        data_clusters = (avail - nfats * fat_sectors) // cand_spc
        if MIN_FAT16_CLUSTERS <= data_clusters <= MAX_FAT16_CLUSTERS:
            return fat_sectors, data_clusters
        return None

    if spc is None:
        chosen = None
        for cand in (1, 2, 4, 8, 16, 32, 64):
            res = _layout(cand)
            if res is not None:
                spc = cand
                chosen = res
                break
        if chosen is None:
            raise ValueError(f"FAT16 cannot fit {size // (1024 * 1024)} MiB within {MIN_FAT16_CLUSTERS}..{MAX_FAT16_CLUSTERS} clusters")
        fat_sectors, _ = chosen
    else:
        chosen = _layout(spc)
        if chosen is None:
            raise ValueError(f"FAT16 cluster count out of {MIN_FAT16_CLUSTERS}..{MAX_FAT16_CLUSTERS} for {size // (1024 * 1024)} MiB (spc={spc})")
        fat_sectors, _ = chosen
    img = bytearray(size)

    mbr = bytearray(SECTOR)
    mbr[446 + 4] = 0x06
    mbr[446 + 8:446 + 16] = struct.pack("<II", start, part)
    mbr[510:512] = b"\x55\xaa"
    img[:SECTOR] = mbr

    boot = bytearray(SECTOR)
    boot[0:3] = b"\xeb\x3c\x90"
    boot[3:11] = b"ID52MKFS"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, SECTOR, spc, reserved, nfats, root_entries, 0, 0xF8, fat_sectors, 63, 255, start, part)
    boot[36:39] = b"\x80\x00\x29"
    struct.pack_into("<I", boot, 39, 0x1D520001)
    boot[43:54] = label.ljust(11)
    boot[54:62] = b"FAT16   "
    boot[510:512] = b"\x55\xaa"
    base = start * SECTOR
    img[base:base + SECTOR] = boot

    fat = bytearray(fat_sectors * SECTOR)
    struct.pack_into("<HH", fat, 0, 0xFFF8, 0xFFFF)
    for n in range(nfats):
        off = base + (reserved + n * fat_sectors) * SECTOR
        img[off:off + len(fat)] = fat

    root_off = base + (reserved + nfats * fat_sectors) * SECTOR
    img[root_off:root_off + 11] = label.ljust(11)
    img[root_off + 11] = 0x08
    return img


def make_unformatted_image(size: int = 128 * 1024 * 1024) -> bytearray:
    """Return a bytearray with only a minimal MBR (0x55AA) so ID-52 Format accepts it."""
    total = _check_card_size(size)
    if size < MIN_FORMATTABLE_BYTES:
        raise ValueError("Unformatted image must be at least 128 MiB (ID-52 formats <= 64 MiB as unmountable FAT12)")
    img = bytearray(size)
    img[446 + 4] = 0x06
    struct.pack_into("<II", img, 446 + 8, 2048, total - 2048)
    img[510:512] = b"\x55\xaa"
    return img


def make_sd_image(size: int = 128 * 1024 * 1024, label: bytes = b"ID52SD", *, fs: str = "auto") -> bytearray:
    """Build a valid FAT16, FAT32, or unformatted SD card image."""
    if fs == "auto":
        fs = "fat16" if size < 64 * 1024 * 1024 else "fat32"
    if fs == "fat16":
        return make_fat16_image(size, label)
    if fs == "fat32":
        return make_fat32_image(size, label)
    if fs == "unformatted":
        return make_unformatted_image(size)
    raise ValueError(f"Unsupported filesystem format: {fs!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Output image file path")
    parser.add_argument("--size-mb", type=int, default=128, help="Image size in MiB (default: 128)")
    parser.add_argument("--fs", choices=("auto", "fat16", "fat32", "unformatted"), default="auto",
                        help="Partition format (default: auto -> fat16 < 64 MiB, fat32 >= 64 MiB)")
    parser.add_argument("--label", default="ID52SD", help="Volume label (up to 11 ASCII chars)")
    parser.add_argument("--unformatted", action="store_true", help="Alias for --fs unformatted")
    args = parser.parse_args()
    fs = "unformatted" if args.unformatted else args.fs
    size = args.size_mb * 1024 * 1024
    try:
        data = make_sd_image(size, args.label.encode("ascii")[:11], fs=fs)
    except ValueError as exc:
        parser.error(str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)


if __name__ == "__main__":
    main()
