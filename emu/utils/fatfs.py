"""Minimal pure-Python FAT16/FAT32 filesystem accessor for SD card images."""

from __future__ import annotations

import struct
from dataclasses import dataclass

SECTOR = 512
ATTR_READ_ONLY = 0x01
ATTR_VOLUME_ID = 0x08
ATTR_DIR = 0x10
ATTR_LFN = 0x0F


class FatError(ValueError):
    """Raised when the SD image does not contain a valid FAT16/FAT32 volume."""


@dataclass(frozen=True)
class DirEntry:
    name: str
    is_dir: bool
    size: int
    cluster: int
    offset: int  # byte offset of short 32-byte entry in image
    lfn_offsets: tuple[int, ...] = ()


def _decode_short_name(raw: bytes) -> str:
    stem = raw[0:8].rstrip(b" ").decode("ascii", "replace")
    ext = raw[8:11].rstrip(b" ").decode("ascii", "replace")
    if raw[0] == 0x05:
        stem = "\xe5" + stem[1:]
    return f"{stem}.{ext}" if ext else stem


def _encode_short_name(name: str) -> bytes:
    clean = name.strip().upper()
    if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
        raise FatError(f"无效文件名: {name!r}")
    if "." in clean:
        stem, ext = clean.rsplit(".", 1)
    else:
        stem, ext = clean, ""
    if not stem or len(stem) > 8 or len(ext) > 3:
        raise FatError(f"当前仅支持 8.3 短文件名: {name!r}")
    try:
        return stem.encode("ascii").ljust(8, b" ") + ext.encode("ascii").ljust(3, b" ")
    except UnicodeEncodeError as exc:
        raise FatError(f"当前仅支持 ASCII 8.3 短文件名: {name!r}") from exc


def _lfn_chars(entry: bytes) -> str:
    raw = entry[1:11] + entry[14:26] + entry[28:32]
    chars: list[str] = []
    for i in range(0, len(raw), 2):
        code = int.from_bytes(raw[i : i + 2], "little")
        if code in (0x0000, 0xFFFF):
            break
        chars.append(chr(code))
    return "".join(chars)


class FatVolume:
    """Read/write FAT16 and FAT32 volumes inside a mutable ``bytearray``."""

    def __init__(self, image: bytearray) -> None:
        self.image = image
        if len(image) < SECTOR:
            raise FatError("镜像过小")
        self.part_lba = self._find_partition_lba()
        vbr_off = self.part_lba * SECTOR
        vbr = image[vbr_off : vbr_off + SECTOR]
        if len(vbr) < SECTOR or vbr[510:512] != b"\x55\xaa":
            raise FatError("未检测到有效的 FAT 引导扇区")

        (
            self.bytes_per_sector,
            self.spc,
            self.reserved,
            self.nfats,
            self.root_entries,
            total16,
            _media,
            fat16_sz,
            _spt,
            _heads,
            _hidden,
            total32,
        ) = struct.unpack_from("<HBHBHHBHHHII", vbr, 11)
        if self.bytes_per_sector != SECTOR or self.spc == 0 or self.nfats == 0:
            raise FatError("不支持的 BPB 参数")

        self.total_sectors = total16 or total32
        fat32_sz = struct.unpack_from("<I", vbr, 36)[0]
        self.fat_sectors = fat16_sz or fat32_sz
        self.root_dir_sectors = (self.root_entries * 32 + SECTOR - 1) // SECTOR
        self.fat_start = self.part_lba + self.reserved
        self.root_start = self.fat_start + self.nfats * self.fat_sectors
        self.data_start = self.root_start + self.root_dir_sectors

        data_sectors = self.total_sectors - (self.reserved + self.nfats * self.fat_sectors + self.root_dir_sectors)
        self.total_clusters = data_sectors // self.spc
        if fat16_sz != 0:
            if not (4085 <= self.total_clusters <= 65524):
                raise FatError("不支持 FAT12 卷")
            self.fs_type = "FAT16"
            self.root_cluster = 0
            self.eoc = 0xFFF8
        else:
            if self.total_clusters < 65525:
                raise FatError("无效的 FAT32 簇数")
            self.fs_type = "FAT32"
            self.root_cluster = struct.unpack_from("<I", vbr, 44)[0]
            self.eoc = 0x0FFFFFF8

    def _find_partition_lba(self) -> int:
        mbr = self.image[:SECTOR]
        if mbr[510:512] != b"\x55\xaa":
            raise FatError("SD 卡未格式化（缺少 0x55AA 引导签名）")
        if mbr[0] in (0xEB, 0xE9) and mbr[54:62].startswith(b"FAT") or mbr[82:90].startswith(b"FAT"):
            return 0
        for idx in range(4):
            off = 446 + idx * 16
            ptype = mbr[off + 4]
            lba, count = struct.unpack_from("<II", mbr, off + 8)
            if ptype in (0x01, 0x04, 0x06, 0x0B, 0x0C, 0x0E, 0x14, 0x16, 0x1B, 0x1C, 0x1E) and lba and count:
                if (lba + 1) * SECTOR <= len(self.image):
                    return lba
        return 0

    def _cluster_offset(self, cluster: int) -> int:
        sector = self.data_start + (cluster - 2) * self.spc
        return sector * SECTOR

    def _get_fat(self, cluster: int) -> int:
        fat_off = self.fat_start * SECTOR
        if self.fs_type == "FAT16":
            return struct.unpack_from("<H", self.image, fat_off + cluster * 2)[0]
        return struct.unpack_from("<I", self.image, fat_off + cluster * 4)[0] & 0x0FFFFFFF

    def _set_fat(self, cluster: int, value: int) -> None:
        for n in range(self.nfats):
            fat_off = (self.fat_start + n * self.fat_sectors) * SECTOR
            if self.fs_type == "FAT16":
                struct.pack_into("<H", self.image, fat_off + cluster * 2, value & 0xFFFF)
            else:
                cur = struct.unpack_from("<I", self.image, fat_off + cluster * 4)[0]
                struct.pack_into("<I", self.image, fat_off + cluster * 4, (cur & 0xF0000000) | (value & 0x0FFFFFFF))

    def _cluster_chain(self, start: int) -> list[int]:
        if start < 2:
            return []
        chain: list[int] = []
        seen: set[int] = set()
        cur = start
        max_cluster = self.total_clusters + 2
        while 2 <= cur < max_cluster and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            nxt = self._get_fat(cur)
            if nxt >= self.eoc or nxt == 0:
                break
            cur = nxt
        return chain

    def _dir_offsets(self, cluster: int) -> list[tuple[int, int]]:
        """Return ``[(byte_offset, byte_len), ...]`` covering directory sectors."""
        if cluster == 0 and self.fs_type == "FAT16":
            return [(self.root_start * SECTOR, self.root_dir_sectors * SECTOR)]
        if cluster == 0:
            cluster = self.root_cluster
        csize = self.spc * SECTOR
        return [(self._cluster_offset(c), csize) for c in self._cluster_chain(cluster)]

    def _read_dir(self, cluster: int) -> list[DirEntry]:
        entries: list[DirEntry] = []
        lfn_parts: list[str] = []
        lfn_offsets: list[int] = []
        for base, length in self._dir_offsets(cluster):
            for rel in range(0, length, 32):
                off = base + rel
                raw = bytes(self.image[off : off + 32])
                first = raw[0]
                if first == 0x00:
                    return entries
                if first == 0xE5:
                    lfn_parts.clear()
                    lfn_offsets.clear()
                    continue
                attr = raw[11]
                if attr == ATTR_LFN:
                    lfn_parts.append(_lfn_chars(raw))
                    lfn_offsets.append(off)
                    continue
                if attr & ATTR_VOLUME_ID:
                    lfn_parts.clear()
                    lfn_offsets.clear()
                    continue
                name = "".join(reversed(lfn_parts)) if lfn_parts else _decode_short_name(raw[:11])
                entry_lfn_offsets = tuple(lfn_offsets)
                lfn_parts.clear()
                lfn_offsets.clear()
                if name in (".", ".."):
                    continue
                hi = struct.unpack_from("<H", raw, 20)[0] if self.fs_type == "FAT32" else 0
                lo, size = struct.unpack_from("<HI", raw, 26)
                entries.append(
                    DirEntry(
                        name=name,
                        is_dir=bool(attr & ATTR_DIR),
                        size=0 if (attr & ATTR_DIR) else size,
                        cluster=(hi << 16) | lo,
                        offset=off,
                        lfn_offsets=entry_lfn_offsets,
                    )
                )
        return entries

    def _resolve(self, path: str) -> tuple[int, DirEntry | None]:
        parts = [p for p in path.split("/") if p]
        cluster = 0 if self.fs_type == "FAT16" else self.root_cluster
        if not parts:
            return cluster, None
        for idx, part in enumerate(parts):
            entries = self._read_dir(cluster)
            match = next((e for e in entries if e.name.lower() == part.lower()), None)
            if match is None:
                raise FatError(f"路径不存在: {path}")
            if idx == len(parts) - 1:
                return cluster, match
            if not match.is_dir:
                raise FatError(f"不是目录: {part}")
            cluster = match.cluster
        return cluster, None

    def list_dir(self, path: str = "/") -> list[dict[str, object]]:
        parts = [p for p in path.split("/") if p]
        if not parts:
            cluster = 0 if self.fs_type == "FAT16" else self.root_cluster
        else:
            _, entry = self._resolve(path)
            if entry is None or not entry.is_dir:
                raise FatError(f"不是目录: {path}")
            cluster = entry.cluster
        prefix = "/" + "/".join(parts)
        rows = []
        for item in self._read_dir(cluster):
            item_path = f"{prefix}/{item.name}" if prefix != "/" else f"/{item.name}"
            rows.append(
                {
                    "name": item.name,
                    "is_dir": item.is_dir,
                    "size": item.size,
                    "path": item_path,
                }
            )
        rows.sort(key=lambda r: (not bool(r["is_dir"]), str(r["name"]).lower()))
        return rows

    def read_file(self, path: str) -> bytes:
        _, entry = self._resolve(path)
        if entry is None or entry.is_dir:
            raise FatError(f"不是文件: {path}")
        if entry.size == 0:
            return b""
        csize = self.spc * SECTOR
        chunks = [bytes(self.image[self._cluster_offset(c) : self._cluster_offset(c) + csize]) for c in self._cluster_chain(entry.cluster)]
        return b"".join(chunks)[: entry.size]

    def _alloc_clusters(self, count: int) -> list[int]:
        if count <= 0:
            return []
        allocated: list[int] = []
        max_cluster = self.total_clusters + 2
        for c in range(2, max_cluster):
            if self._get_fat(c) == 0:
                allocated.append(c)
                if len(allocated) == count:
                    break
        if len(allocated) < count:
            raise FatError("SD 卡剩余空间不足")
        end_mark = 0xFFFF if self.fs_type == "FAT16" else 0x0FFFFFFF
        for i, c in enumerate(allocated):
            self._set_fat(c, allocated[i + 1] if i + 1 < len(allocated) else end_mark)
        return allocated

    def _free_chain(self, start: int) -> None:
        for c in self._cluster_chain(start):
            self._set_fat(c, 0)

    def _clear_entry_slots(self, entry: DirEntry) -> None:
        for lfn_off in entry.lfn_offsets:
            self.image[lfn_off] = 0xE5
        self.image[entry.offset] = 0xE5

    def _resolve_parent(self, path: str) -> tuple[int, str]:
        parts = [p for p in path.split("/") if p]
        if not parts:
            raise FatError("无效路径")
        parent_path = "/" + "/".join(parts[:-1])
        name = parts[-1]
        if len(parts) == 1:
            dir_cluster = 0 if self.fs_type == "FAT16" else self.root_cluster
        else:
            _, parent = self._resolve(parent_path)
            if parent is None or not parent.is_dir:
                raise FatError(f"父目录不存在: {parent_path}")
            dir_cluster = parent.cluster
        return dir_cluster, name

    def _write_dir_entry(self, slot_off: int, short_name: bytes, attr: int, cluster: int, size: int) -> None:
        entry = bytearray(32)
        entry[0:11] = short_name
        entry[11] = attr
        if self.fs_type == "FAT32":
            struct.pack_into("<H", entry, 20, cluster >> 16)
        struct.pack_into("<HI", entry, 26, cluster & 0xFFFF, size)
        self.image[slot_off : slot_off + 32] = entry

    def delete_file(self, path: str) -> None:
        _, entry = self._resolve(path)
        if entry is None or entry.is_dir:
            raise FatError(f"只能删除文件: {path}")
        self._free_chain(entry.cluster)
        self._clear_entry_slots(entry)

    def _delete_dir_recursive(self, entry: DirEntry, visited: set[int]) -> None:
        if entry.cluster >= 2:
            if entry.cluster in visited:
                raise FatError(f"检测到目录环: {entry.name}")
            visited.add(entry.cluster)
            for child in self._read_dir(entry.cluster):
                if child.is_dir:
                    self._delete_dir_recursive(child, visited)
                else:
                    self._free_chain(child.cluster)
                    self._clear_entry_slots(child)
            self._free_chain(entry.cluster)
        self._clear_entry_slots(entry)

    def delete_dir(self, path: str, *, recursive: bool = False) -> None:
        _, entry = self._resolve(path)
        if entry is None:
            raise FatError("不能删除根目录")
        if not entry.is_dir:
            raise FatError(f"不是目录: {path}")
        children = self._read_dir(entry.cluster)
        if children and not recursive:
            raise FatError(f"目录非空: {entry.name}")
        if recursive:
            self._delete_dir_recursive(entry, set())
        else:
            self._free_chain(entry.cluster)
            self._clear_entry_slots(entry)

    def mkdir(self, path: str) -> None:
        dir_cluster, dirname = self._resolve_parent(path)
        short_name = _encode_short_name(dirname)
        decoded_name = _decode_short_name(short_name)
        existing = next(
            (e for e in self._read_dir(dir_cluster) if e.name.lower() in (dirname.lower(), decoded_name.lower())),
            None,
        )
        if existing is not None:
            raise FatError(f"同名文件或目录已存在: {dirname}")
        slot_off = self._find_free_dir_slot(dir_cluster)
        new_cluster = self._alloc_clusters(1)[0]
        csize = self.spc * SECTOR
        cluster_off = self._cluster_offset(new_cluster)
        self.image[cluster_off : cluster_off + csize] = b"\x00" * csize
        parent_ref = 0 if (dir_cluster == 0 or (self.fs_type == "FAT32" and dir_cluster == self.root_cluster)) else dir_cluster
        self._write_dir_entry(cluster_off, b".          ", ATTR_DIR, new_cluster, 0)
        self._write_dir_entry(cluster_off + 32, b"..         ", ATTR_DIR, parent_ref, 0)
        self._write_dir_entry(slot_off, short_name, ATTR_DIR, new_cluster, 0)

    def rename(self, path: str, new_name: str) -> str:
        dir_cluster, entry = self._resolve(path)
        if entry is None:
            raise FatError("不能重命名根目录")
        short_name = _encode_short_name(new_name)
        decoded_name = _decode_short_name(short_name)
        conflict = next(
            (
                e
                for e in self._read_dir(dir_cluster)
                if e.offset != entry.offset and e.name.lower() in (new_name.strip().lower(), decoded_name.lower())
            ),
            None,
        )
        if conflict is not None:
            raise FatError(f"目标名称已存在: {new_name}")
        for lfn_off in entry.lfn_offsets:
            self.image[lfn_off] = 0xE5
        self.image[entry.offset : entry.offset + 11] = short_name
        parts = [p for p in path.split("/") if p]
        parts[-1] = decoded_name
        return "/" + "/".join(parts)

    def write_file(self, path: str, data: bytes) -> None:
        dir_cluster, filename = self._resolve_parent(path)
        short_name = _encode_short_name(filename)

        existing = next((e for e in self._read_dir(dir_cluster) if e.name.lower() == filename.lower()), None)
        if existing is not None:
            if existing.is_dir:
                raise FatError(f"同名目录已存在: {filename}")
            self._free_chain(existing.cluster)
            slot_off = existing.offset
        else:
            slot_off = self._find_free_dir_slot(dir_cluster)

        csize = self.spc * SECTOR
        need = (len(data) + csize - 1) // csize if data else 0
        chain = self._alloc_clusters(need)
        for idx, c in enumerate(chain):
            off = self._cluster_offset(c)
            chunk = data[idx * csize : (idx + 1) * csize]
            self.image[off : off + csize] = chunk.ljust(csize, b"\x00")

        first = chain[0] if chain else 0
        self._write_dir_entry(slot_off, short_name, 0x20, first, len(data))

    def _find_free_dir_slot(self, dir_cluster: int) -> int:
        for base, length in self._dir_offsets(dir_cluster):
            for rel in range(0, length, 32):
                off = base + rel
                marker = self.image[off]
                if marker in (0x00, 0xE5):
                    return off
        raise FatError("目录项已满")
