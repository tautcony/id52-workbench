"""从 DAT 创建独立的 ID-52 模拟器运行目录。"""

import argparse
import json
import shlex
import shutil
import tempfile
from pathlib import Path
from zipfile import BadZipFile

from emu.core.storage import PARTS, Mounts
from emu.runtime.images import EEPROM, IMAGES, MANIFEST, SD, read_eeprom, validate_sd
from emu.runtime.models import resolve_model
from emu.utils.icf import EEPROM_SIZE, parse_icf

from . import dat


def create_directory(
    source: Path, target: Path, *, icf: Path | None = None, eeprom: Path | None = None, sd: Path | None = None
) -> None:
    if target.is_symlink() or (target.exists() and (not target.is_dir() or any(target.iterdir()))):
        raise ValueError(f"请选择新目录或空目录，不覆盖已有运行数据：{target}")
    if icf and eeprom:
        raise ValueError("请只指定一种 EEPROM 来源")
    settings = parse_icf(icf.read_text(encoding="ascii")) if icf else read_eeprom(eeprom) if eeprom else b""
    if sd:
        validate_sd(sd)
    images, report = dat.unpack(dat.read_source(source), allow_id50=True)
    profile = resolve_model(report.get("model", "ID-52"))
    seeds = {}
    for key, (name, data) in zip(profile.components, images, strict=True):
        expected = profile.component_sizes[key]
        if key == "rx-code" and len(data) < expected:
            # Plus 与 ID-50 的 RX 代码较短（0x1F8000），按末端对齐（复位向量在 FFFFFFFC），前部补 0xFF。
            data = data.rjust(expected, b"\xff")
        if len(data) != expected:
            raise ValueError(f"{name} 长度不符合 {profile.name} 组件布局")
        if key == "spi" and len(data) < PARTS[key].size:
            data = data.ljust(PARTS[key].size, b"\xff")
        seeds[key] = data
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".id52-") as tmp:
        staging = Path(tmp) / "device"
        staging.mkdir()
        mounts = Mounts()
        for key in profile.required_images:
            filename = IMAGES[key]
            image = mounts.load(key, seeds.get(key, b""))
            if key == "spi":
                profile.seed_dsp_flash(image.data)
            (staging / filename).write_bytes(image.data)
        (staging / EEPROM).write_bytes(settings.ljust(EEPROM_SIZE, b"\xff"))
        if sd:
            shutil.copyfile(sd, staging / SD)
        manifest = {
            "format": "id52-runtime-v1",
            "model": profile.name,
            "dat_sha256": report["input_sha256"],
            "versions": report["header_versions"],
            "components": [
                {"source": name, "target": IMAGES[key], "offset": PARTS[key].offset, "size": len(data)}
                for key, (name, data) in zip(profile.components, images, strict=True)
            ],
            "eeprom_source": "icf" if icf else "bin" if eeprom else "blank",
        }
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 runtime", description=__doc__)
    parser.add_argument("dat", type=Path, help="ID-52 DAT 或只含一个 DAT 的 ZIP")
    parser.add_argument("directory", type=Path, help="新建或空的运行目录")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--icf", type=Path, help="转换为目录中的 eeprom.bin")
    options.add_argument("--eeprom", type=Path, help="复制已有 EEPROM BIN，保留源文件")
    parser.add_argument("--sd", type=Path, help="将已有 SD 镜像复制为 sd.img")
    args = parser.parse_args(argv)
    try:
        create_directory(args.dat, args.directory, icf=args.icf, eeprom=args.eeprom, sd=args.sd)
    except (OSError, ValueError, BadZipFile) as exc:
        parser.error(str(exc))
    print(f"已创建运行目录 {args.directory}")
    print(f"./emu.sh --dir {shlex.quote(str(args.directory))}")
    return 0
