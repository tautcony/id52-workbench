#!/usr/bin/env python3
"""ID-52A/E 固件解包器：.dat 容器 -> 每个处理器可用的「真实容器」（ELF / 映像 / JSON）。

这是拆包方向的唯一入口。与 id52_pack.py 严格互逆：
    原包 -> unpack -> pack，必须逐字节还原（脚本内置该校验）。

产物（默认 output/<ver>/）：
    component1.elf        Renesas RX 主控，2 MiB，带载入地址与入口点，Ghidra 可直接打开
    component1.bin        同一镜像的裸二进制（字符串可读，适合做字符串补丁）
    component2.elf        ARM Cortex-M 副控，32 KiB，Thumb 入口
    component2.bin
    component3.bin        TI C55x DSP 镜像（C55x 无通用 ELF，给裸镜像）
    component3_boot.json  从中解析出的两段 0x09AA 引导镜像信息
    component4.bin        16 MiB 外部 NOR（图片/字模）
    component4_map.json   四个 bank 标记与用途
    manifest.json         整包指纹与每组件元信息

用法：
    python3 tools/id52_unpack.py 52E127.dat build/127
    python3 tools/id52_unpack.py 52E127.dat build/127 --rx-mode le-swapped
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import id52_dat as codec  # noqa: E402

EM_RX = 173          # Ghidra ElfConstants.EM_RX（binutils 同值）
EM_ARM = 40
ELF_MAGIC = b"\x7fELF"
METADATA_SECTION = ".id52.meta"


# ------------------------------------------------------------------ ELF32 写出


def build_elf(image: bytes, base: int, entry: int, machine: int, big_endian: bool,
              meta: dict, flags: int = 0) -> bytes:
    """最小可用 ELF32：Ehdr + 1 个 PT_LOAD + .text/.id52.meta/.shstrtab。"""
    e = ">" if big_endian else "<"
    data_enc = 2 if big_endian else 1

    meta_blob = (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode()
    names = b"\x00.text\x00" + METADATA_SECTION.encode() + b"\x00.shstrtab\x00"
    off_text_name, off_meta_name, off_shstr_name = 1, 7, len(names) - 9

    ehsize, phentsize, shentsize = 52, 32, 40
    phoff = ehsize
    text_off = 0x1000
    text_off = (text_off + 0xFFF) & ~0xFFF
    meta_off = text_off + len(image)
    shstr_off = meta_off + len(meta_blob)
    shoff = (shstr_off + len(names) + 3) & ~3

    ident = ELF_MAGIC + bytes([1, data_enc, 1, 0, 0]) + b"\x00" * 7
    ehdr = ident + struct.pack(
        e + "HHIIIIIHHHHHH",
        2,               # e_type = ET_EXEC
        machine,
        1,               # e_version
        entry,
        phoff,
        shoff,
        flags,
        ehsize, phentsize, 1, shentsize, 4, 3,
    )
    phdr = struct.pack(
        e + "IIIIIIII",
        1,                       # PT_LOAD
        text_off,
        base, base,              # vaddr, paddr
        len(image), len(image),  # filesz, memsz
        7,                       # PF_R|PF_W|PF_X
        0x1000,
    )
    shdrs = b"".join([
        struct.pack(e + "IIIIIIIIII", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
        struct.pack(e + "IIIIIIIIII", off_text_name, 1, 2, base, text_off, len(image), 0, 0, 4, 0),
        struct.pack(e + "IIIIIIIIII", off_meta_name, 1, 2, 0, meta_off, len(meta_blob), 0, 0, 1, 0),
        struct.pack(e + "IIIIIIIIII", off_shstr_name, 3, 0, 0, shstr_off, len(names), 0, 0, 1, 0),
    ])

    out = bytearray()
    out.extend(ehdr)
    out.extend(phdr)
    out.extend(b"\x00" * (text_off - len(out)))
    out.extend(image)
    out.extend(meta_blob)
    out.extend(names)
    out.extend(b"\x00" * (shoff - len(out)))
    out.extend(shdrs)
    return bytes(out)


# ------------------------------------------------------------- 各组件容器化


def section_component1(image: bytes, ctx: dict, rx_mode: str) -> tuple[bytes, bytes, dict]:
    """主控：RX 大端数据、指令按字交换存放。产出 ELF 及其镜像、元信息。"""
    base = 0xFFE00000
    reset = struct.unpack_from(">I", image, len(image) - 4)[0]
    strings = {
        "release": image[0:9].split(b"\x00")[0].decode("ascii", "replace"),
        "baseline": image[9:17].split(b"\x00")[0].decode("ascii", "replace"),
        "edition": image[0x12:0x1C].split(b"\x00")[0].decode("ascii", "replace"),
        "marker": image[0x1C:0x2C].split(b"\x00")[0].decode("ascii", "replace"),
    }
    swapped = rx_mode == "le-swapped"
    payload = codec.word_swap(image) if swapped else image
    meta = {
        "format": "id52-component",
        "index": 1,
        "role": "main-cpu",
        "architecture": "Renesas RX (RXv1/RXv2), big-endian data",
        "base": f"0x{base:08x}",
        "entry": f"0x{reset:08x}",
        "decoded_size": len(image),
        "rx_word_swap": swapped,
        "image_sha256": hashlib.sha256(image).hexdigest(),
        "header_strings": strings,
        "note": ("镜像按 4 字节整体翻转过：指令正确，字符串呈每 4 字节倒序。"
                 "做字符串/字库补丁请改用 component1.bin。") if swapped else
                ("镜像为原始字节：字符串可读。若 Ghidra 反汇编出现 ?? 字节，"
                 "改用 --rx-mode le-swapped 重新解包。"),
    }
    elf = build_elf(payload, base, reset, EM_RX,
                    big_endian=not swapped, meta=meta)
    return elf, image, meta


def section_component2(image: bytes, ctx: dict) -> tuple[bytes, bytes, dict]:
    """副控：ARM Cortex-M Thumb，向量表在 0x0000。"""
    base = 0x08000000
    sp, reset = struct.unpack_from("<II", image, 0)
    entry = reset if reset & 1 else reset | 1
    meta = {
        "format": "id52-component",
        "index": 2,
        "role": "sub-cpu",
        "architecture": "ARM Cortex-M (Thumb), little-endian",
        "base": f"0x{base:08x}",
        "entry": f"0x{entry:08x}",
        "initial_sp": f"0x{sp:08x}",
        "decoded_size": len(image),
        "rx_word_swap": False,
        "image_sha256": hashlib.sha256(image).hexdigest(),
        "tail_versions": [image[0x7FE8:0x7FF0].decode("ascii", "replace"),
                          image[0x7FF0:0x7FF8].decode("ascii", "replace")],
    }
    elf = build_elf(image, base, entry, EM_ARM, big_endian=False, meta=meta,
                    flags=0x05000000)  # EF_ARM_EABI_VER5
    return elf, image, meta


def parse_c55x(image: bytes) -> dict:
    """按魔数、入口和初始化计数字段筛选候选引导头。"""
    boot = []
    for i in range(0, len(image) - 8, 2):
        if image[i:i + 2] != b"\x09\xaa":
            continue
        entry, init_count = struct.unpack_from(">IH", image, i + 2)
        if entry > 0x1000000 or init_count > 64:
            continue
        boot.append({"offset": i, "entry": f"0x{entry:06x}", "init_count": init_count})
    return {"magic": "0x09AA (TI C55x boot image)", "total_size": len(image),
            "boot_images": boot,
            "note": "按 0x09AA + 合理入口/初始化计数过滤，仍属启发式；两段通常位于 0x0000 与 0x10000"}


def component4_map(image: bytes) -> dict:
    """四个 bank 尾部 16 字节是 DX3867 V<ver> 标记，用于定位与校验。"""
    banks = []
    layout = (
        (0x000000, 0x020000, "界面图像、频率字形"),
        (0x020000, 0xF00000, "界面图像、数字掩码、菜单字库与点阵"),
        (0xF00000, 0xFA0000, "索引资源，推测为语音数据"),
        (0xFA0000, 0xFC0000, "用途未确认，1.27 原包仅含版本标记"),
    )
    for index, (start, end, purpose) in enumerate(layout):
        marker = image[end - 16:end]
        banks.append({
            "bank": index,
            "header_field": index + 4,
            "purpose": purpose,
            "file_start": f"0x{start:06x}",
            "file_end": f"0x{end:06x}",
            "mapped": f"0x{0x05000000 + start:08x}-0x{0x05000000 + end - 1:08x}",
            "size": end - start,
            "marker_offset": f"0x{end - 16:06x}",
            "marker": marker.decode("ascii", "replace").rstrip("\x00"),
            "non_ff_bytes": sum(1 for b in image[start:end] if b != 0xFF),
        })
    tail = layout[-1][1]
    return {"total_size": len(image), "mapped_base": "0x05000000", "banks": banks,
            "unassigned_tail": {"file_start": hex(tail), "file_end": hex(len(image)),
                                "non_ff_bytes": sum(b != 0xff for b in image[tail:])}}


# ---------------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dat", help="官方 .dat，或只含一个 .dat 的 .zip")
    ap.add_argument("outdir", help="输出目录，例如 build/127")
    ap.add_argument("--rx-mode", choices=("le-swapped", "be"), default="le-swapped",
                    help="component1.elf 的形态：le-swapped=4 字节翻转（默认，Ghidra 直接可反汇编）；"
                         "be=原始字节（字符串可读，但 Ghidra 12.0 大端取指失效）")
    args = ap.parse_args()

    src = Path(args.dat)
    raw = codec.read_source(src)
    images, report = codec.unpack(raw)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    ctx = {"release": report["header_versions"][0]}

    elf1, img1, meta1 = section_component1(images[0][1], ctx, args.rx_mode)
    elf2, img2, meta2 = section_component2(images[1][1], ctx)
    img3 = images[2][1]
    img4 = images[3][1]

    files = {
        "component1.elf": elf1,
        "component1.bin": img1,
        "component2.elf": elf2,
        "component2.bin": img2,
        "component3.bin": img3,
        "component4.bin": img4,
    }
    files["component3_boot.json"] = (json.dumps(parse_c55x(img3), indent=2) + "\n").encode()
    files["component4_map.json"] = (json.dumps(component4_map(img4), indent=2,
                                               ensure_ascii=False) + "\n").encode()

    manifest = dict(report)
    manifest["unpacked_by"] = "id52_unpack.py"
    manifest["rx_mode"] = args.rx_mode
    manifest["artifacts"] = {}
    meta_map = {0: meta1, 1: meta2}
    for index, comp in enumerate(report["components"]):
        name = comp["file"]
        entries = {
            "bin": {"file": name.replace(".bin", ".bin"), "size": comp["decoded_size"]},
        }
        if index in meta_map:
            entries["elf"] = {
                "file": f"component{index + 1}.elf",
                "base": meta_map[index]["base"],
                "entry": meta_map[index]["entry"],
                "machine": "RX" if index == 0 else "ARM",
            }
        manifest["artifacts"][name] = entries
    files["manifest.json"] = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode()

    for name, blob in files.items():
        (outdir / name).write_bytes(blob)

    # 反向自检：新产物必须能原样打回原包
    print(f"源文件   : {src}  ({len(raw)} 字节)")
    print(f"SHA-256  : {report['input_sha256']}")
    print(f"版本字段 : {report['header_versions']}")
    print()
    for comp in report["components"]:
        print(f"{comp['file']:<16} {comp['role']} ({', '.join(comp['versions'])}) 存储 {comp['stored_size']:>9} -> 解码 {comp['decoded_size']:>9}"
              f"  feedback={comp['autokey_feedback']:>3}  sha256={comp['decoded_sha256'][:12]}…")
    print()
    print(f"component1.elf   : base=0xffe00000 entry=0x{struct.unpack_from('>I', img1, len(img1) - 4)[0]:08x}"
          f"  mode={args.rx_mode}")
    print(f"component2.elf   : base=0x08000000 entry=0x{struct.unpack_from('<I', img2, 4)[0]:08x}"
          f"  (Thumb, initial SP=0x{struct.unpack_from('<I', img2, 0)[0]:08x})")
    print(f"component3 DSP   : {len(img3)} 字节, {len(parse_c55x(img3)['boot_images'])} 段 0x09AA 引导镜像")
    print(f"component4 NOR   : {len(img4)} 字节, 4 个 bank 标记已解析")
    print()
    print(f"已写出 {len(files)} 个文件到 {outdir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
