"""Physical chip images, independent of the update package and CPU windows."""

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Part:
    owner: str
    name: str
    size: int
    mapping: str
    access: str
    payload: str = ""
    offset: int = 0


PARTS = {
    "rx-code": Part("IC1 · RX71M", "Code Flash", 0x400000, "FFC00000–FFFFFFFF", "FACI", "主控固件", 0x200000),
    "rx-data": Part("IC1 · RX71M", "Data Flash", 0x10000, "00100000–0010FFFF", "FACI"),
    "rx-ram": Part("IC1 · RX71M", "主 RAM", 0x80000, "00000000–0007FFFF", "RAM"),
    "rx-high": Part("IC1 · RX71M", "高地址模拟窗口", 0x10000, "00FF0000–00FF7FFF 实机保留 · 00FF8000–00FFFFFF 片内 ECCRAM（32 KiB）", "RAM"),
    "sram": Part("IC28 · IS66WVE1M16EBLL", "外部 PSRAM", 0x200000, "RX 外部总线 · 07000000–071FFFFF", "RAM"),
    "parallel": Part(
        "IC27 · IS29GL256", "并行 NOR", 0x2000000, "RX · 05000000–05FFFFFF · PG4 选页", "缓冲编程", "界面资源与字库"
    ),
    "spi": Part("IC20 · EN25Q40B", "SPI NOR", 0x80000, "RX SCIFA10 ↔ DSP 引导", "SPI", "DSP 固件"),
    "ic31": Part("IC31 + IC32 · GT24C1024", "IC31 · A1=1", 0x20000, "I²C · 逻辑偶数页", "I²C"),
    "ic32": Part("IC31 + IC32 · GT24C1024", "IC32 · A1=0", 0x20000, "I²C · 逻辑奇数页", "I²C"),
    "sub-code": Part("IC2 · STM32L051R8", "程序 Flash", 0x10000, "副控 · 08000000–0800FFFF", "仅镜像", "副控固件"),
    "sub-eeprom": Part("IC2 · STM32L051R8", "片内 EEPROM", 0x800, "副控专用", "仅镜像"),
    "sub-ram": Part("IC2 · STM32L051R8", "片内 RAM", 0x2000, "副控专用", "未执行"),
    "dsp-rom": Part("IC18 · TMS320C5517", "引导 ROM", 0x20000, "DSP 内部 · 与 IC20 分离", "仅镜像"),
    "dsp-ram": Part("IC18 · TMS320C5517", "片内 RAM", 0x50000, "DSP 专用", "未执行"),
}


@dataclass
class Chip:
    data: bytearray
    path: Path | None = None
    written: int = 0
    reads: int = 0

    # Keep the underlying bytes out of the effective CPU view until the overlay is removed.
    underlay: tuple[int, bytes] | None = None
    _fd: int | None = field(default=None, init=False, repr=False, compare=False)
    _fd_path: Path | None = field(default=None, init=False, repr=False, compare=False)

    def _write_back(self, offset: int, data: bytes) -> None:
        path = self.path
        if path is None:
            return
        if self._fd is None or self._fd_path != path:
            self.close()
            self._fd = os.open(path, os.O_RDWR)
            self._fd_path = path
        if hasattr(os, "pwrite"):
            written = 0
            total = len(data)
            view = memoryview(data)
            while written < total:
                n = os.pwrite(self._fd, view[written:], offset + written)
                if n <= 0:
                    raise OSError(f"写入 {path} 失败")
                written += n
        else:
            os.lseek(self._fd, offset, os.SEEK_SET)
            os.write(self._fd, data)

    def close(self) -> None:
        fd = self._fd
        self._fd = None
        self._fd_path = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def __del__(self) -> None:
        self.close()

    def overlay(self, offset: int, data: bytes) -> None:
        if self.underlay is not None or not 0 <= offset <= len(self.data) - len(data):
            raise ValueError("覆盖区间无效")
        self.underlay = offset, bytes(self.data[offset:offset+len(data)])
        self.data[offset:offset+len(data)] = data

    def snapshot_data(self) -> bytearray:
        if self.underlay is None:
            return self.data
        offset, base = self.underlay
        result = self.data.copy()
        result[offset:offset+len(base)] = base
        return result

    def restore(self, data: bytes) -> None:
        if self.underlay is None:
            self.data[:] = data
            return
        start, base = self.underlay
        end = start + len(base)
        self.underlay = start, data[start:end]
        self.data[:start] = data[:start]
        self.data[end:] = data[end:]

    def record_read(self, size: int) -> None:
        self.reads += size

    def commit(self, offset: int, data: bytes, *, programmed: int | None = None) -> bool:
        if programmed is not None and not 0 <= programmed <= len(data):
            raise ValueError("编程字节数超出提交范围")
        if not 0 <= offset <= len(self.data) - len(data):
            raise ValueError("写入超出芯片容量")
        if self.underlay is not None:
            start, base = self.underlay
            if offset < start + len(base) and offset + len(data) > start:
                return False
        if self.path:
            self._write_back(offset, data)
        self.data[offset : offset + len(data)] = data
        self.written += len(data) if programmed is None else programmed
        return True


@dataclass
class Mounts:
    inputs: dict[str, Path] = field(default_factory=dict)
    outputs: dict[str, Path] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    overrides: dict[str, tuple[Path, int]] = field(default_factory=dict)

    def load(self, key: str, seed: bytes = b"") -> Chip:
        part = PARTS[key]
        target = self.outputs.get(key)
        source = target if target and target.exists() else self.inputs.get(key)
        if source:
            with source.open("r+b" if source == target else "rb") as f:
                seed = f.read(part.size + 1)
            if len(seed) != part.size and not (key == "sub-code" and len(seed) == 0x8000):
                raise ValueError(f"{key} 需要 {part.size} 字节的完整镜像：{source}")
            self.sources[key] = source.name
        buf = bytearray(b"\x00" if part.access in ("RAM", "未执行") else b"\xff") * part.size
        offset = 0 if len(seed) == part.size else part.offset
        if len(seed) + offset > len(buf):
            raise ValueError(f"{key} 镜像超出芯片容量")
        buf[offset : offset + len(seed)] = seed
        chip = Chip(buf, target)
        if key in self.overrides:
            path, length = self.overrides[key]
            with path.open("rb") as f:
                payload = f.read(length)
            if len(payload) != length:
                raise ValueError(f"读取覆盖文件失败：{path}")
            overlay_offset = part.size - length if key == "rx-code" else part.offset
            chip.overlay(overlay_offset, payload)
        return chip

    def flash_chips(self, rom: bytes, ext: bytes, dsp: bytes) -> dict[str, Chip]:
        chips = {
            "rx-code": self.load("rx-code", rom),
            "rx-data": self.load("rx-data"),
            "spi": self.load("spi", dsp[:0x80000]),
        }
        if len(ext) in (0x1000000, 0x2000000) or "parallel" in self.inputs or "parallel" in self.outputs:
            chips["parallel"] = self.load("parallel", ext)
        for key in ("sub-code", "sub-eeprom", "dsp-rom", "sub-ram", "dsp-ram"):
            if key in self.inputs:
                chips[key] = self.load(key)
        return chips

    def initialize(self, chips: dict[str, Chip]) -> None:
        for key, path in self.outputs.items():
            if not path.exists():
                with path.open("xb") as f:
                    f.write(chips[key].data)
