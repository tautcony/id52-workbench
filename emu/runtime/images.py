"""Fixed ID-52 runtime directory and optional read-only firmware overlays."""

from dataclasses import dataclass, field
from pathlib import Path

from emu.core import nor
from emu.core.storage import PARTS, Mounts
from emu.utils.icf import EEPROM_SIZE, is_icf, parse_icf

COMPONENTS = ("rx-code", "sub-code", "spi", "parallel")
COMPONENT_SIZES = {"rx-code": 0x200000, "sub-code": 0x8000, "spi": 0x40000, "parallel": 0x1000000}
WRITABLE = ("rx-code", "rx-data", "spi", "parallel")
IMAGES = {key: key + ".bin" for key in (*WRITABLE, "sub-code", "sub-eeprom")}
EEPROM = "eeprom.bin"
SD = "sd.img"
MANIFEST = "runtime.json"


def read_eeprom(path: Path, *, writable: bool = False) -> bytes:
    with path.open("r+b" if writable else "rb") as source:
        raw = source.read(EEPROM_SIZE + 1)
    if is_icf(path, raw):
        raise ValueError("ICF 文件请使用 --icf")
    if not 0 < len(raw) <= EEPROM_SIZE:
        raise ValueError("EEPROM BIN 长度应为 1 至 262144 字节")
    return raw


def validate_sd(path: Path) -> None:
    length = path.stat().st_size
    if length < 512 * 1024 or length % 512:
        raise ValueError("SD 卡镜像大小必须是 512 字节的整数倍且至少为 512 KiB")


def require_size(path: Path, size: int) -> None:
    if not path.is_file() or path.stat().st_size != size:
        raise ValueError(f"缺少有效的 {path}，需要 {size} 字节")


@dataclass
class DeviceImages:
    mounts: Mounts = field(default_factory=Mounts)
    eeprom: bytes = b""
    eeprom_path: Path | None = None
    sd_image: bytearray | None = None
    sd_path: Path | None = None


def open_directory(
    root: Path, *, read_only: bool = False, rom: Path | None = None, dsp: Path | None = None, ext: Path | None = None,
    eeprom: Path | None = None, icf: Path | None = None, sd: Path | None = None,
) -> DeviceImages:
    if not root.is_dir():
        raise ValueError(f"设备目录不存在：{root}")
    result = DeviceImages()
    mounts = result.mounts
    sources: list[Path] = []
    if (root / MANIFEST).is_file():
        sources.append(root / MANIFEST)
    if not (root / IMAGES["rx-code"]).is_file():
        raise ValueError(f"{root} 缺少 rx-code.bin，请先用 id52 runtime 从 DAT 创建运行目录")
    for key, name in IMAGES.items():
        path = root / name
        require_size(path, PARTS[key].size)
        (mounts.outputs if key in WRITABLE else mounts.inputs)[key] = path
    for key in ("rx-ram", "rx-high", "sram", "sub-ram", "dsp-rom", "dsp-ram"):
        path = root / (key + ".bin")
        if path.exists():
            require_size(path, PARTS[key].size)
            mounts.inputs[key] = path
    if not eeprom and not icf:
        if (root / "ic31.bin").exists() or (root / "ic32.bin").exists():
            if (root / EEPROM).exists():
                raise ValueError("请选择 eeprom.bin 或 ic31.bin + ic32.bin，不能同时存在")
            for key in ("ic31", "ic32"):
                path = root / (key + ".bin")
                require_size(path, PARTS[key].size)
                mounts.outputs[key] = path
        else:
            eeprom = root / EEPROM
            require_size(eeprom, EEPROM_SIZE)
    if sd is None and (root / SD).exists():
        sd = root / SD
    for key, path in (("rx-code", rom), ("spi", dsp), ("parallel", ext)):
        if path is None:
            continue
        require_size(path, COMPONENT_SIZES[key])
        # The final two sectors of page zero belong to the user.
        length = nor.START if key == "parallel" else COMPONENT_SIZES[key]
        mounts.overrides[key] = (path, length)
        sources.append(path)
    if icf:
        result.eeprom = parse_icf(icf.read_text(encoding="ascii"))
        mounts.sources["eeprom"] = icf.name
        sources.append(icf)
    elif eeprom:
        result.eeprom = read_eeprom(eeprom, writable=not read_only)
        result.eeprom_path = eeprom
        mounts.sources["eeprom"] = eeprom.name
    sources.extend(mounts.inputs.values())
    for path in (*mounts.outputs.values(), result.eeprom_path, sd):
        if not path:
            continue
        if not path.parent.is_dir():
            raise ValueError(f"写回目录不存在：{path.parent}")
        if path.exists() and any(path.samefile(other) for other in sources if other.exists()):
            raise ValueError(f"存储文件重复挂载：{path}")
        sources.append(path)
    if sd:
        validate_sd(sd)
        with sd.open("rb" if read_only else "r+b") as source:
            result.sd_image = bytearray(source.read())
        result.sd_path = sd
    if read_only:
        mounts.inputs.update(mounts.outputs)
        mounts.outputs.clear()
        result.eeprom_path = result.sd_path = None
    return result
