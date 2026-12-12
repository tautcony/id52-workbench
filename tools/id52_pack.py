#!/usr/bin/env python3
"""ID-52A/E 固件打包器：改好的 ELF（或裸镜像）-> 合规 .dat 固件。

这是装包方向的唯一入口，与 id52_unpack.py 严格互逆：
    原包 -> unpack -> pack（不改任何字节）必须逐字节还原原包，脚本每次都会自检并报出结果。

做了什么：
  1. 读基准 .dat，取得头部版本字段 / trailer / 四段原始存储流；
  2. 逐个组件的首选输入是 ELF，退回 .bin；ELF 里若标记了 4 字节翻转会自动翻回来；
  3. 只有内容改变的组件才重新压缩，未改动的组件复用原始存储段（比特级不变）；
  4. 重算每段 MD5、重写尺寸表、保留 trailer，产出符合电台更新程序要求的 .dat；
  5. 回读校验：重新解包新包，逐组件比对 SHA-256，并报告改动字节区间。

用法：
    python3 tools/id52_pack.py --base 52E127.dat --src build/127 --out out/52E127mod.dat
    python3 tools/id52_pack.py --base 52E127.dat --src build/127 --out out/x.dat --allow-size-change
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

EM_RX = 173
EM_ARM = 40
METADATA_SECTION = ".id52.meta"
BASES = (0xFFE00000, 0x08000000, None, None)   # 1/2 有固定载入地址，3/4 无


# ------------------------------------------------------------------ ELF 解析


def parse_elf(blob: bytes) -> dict:
    """解析 ELF32（大小端皆可），返回 PT_LOAD 段、元信息与节名表。"""
    if blob[:4] != b"\x7fELF":
        raise ValueError("不是 ELF 文件")
    if blob[4] != 1:
        raise ValueError(f"只支持 ELF32，当前 class={blob[4]}")
    big = blob[5] == 2
    e = ">" if big else "<"
    (e_type, e_machine, _ver, e_entry, e_phoff, e_shoff, e_flags,
     _ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx) = struct.unpack_from(
        e + "HHIIIIIHHHHHH", blob, 16)

    loads = []
    for i in range(e_phnum):
        base = e_phoff + i * e_phentsize
        p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, _align = \
            struct.unpack_from(e + "IIIIIIII", blob, base)
        if p_type == 1:                      # PT_LOAD
            loads.append({"offset": p_offset, "vaddr": p_vaddr, "paddr": p_paddr,
                          "filesz": p_filesz, "memsz": p_memsz, "flags": p_flags})

    sections, names = {}, b""
    if e_shoff and e_shnum:
        shstr = struct.unpack_from(e + "IIIIIIIIII", blob, e_shoff + e_shstrndx * e_shentsize)
        names = blob[shstr[4]:shstr[4] + shstr[5]]
        for i in range(e_shnum):
            name_off, s_type, _f, s_addr, s_off, s_size = struct.unpack_from(
                e + "IIIIII", blob, e_shoff + i * e_shentsize)
            end = names.find(b"\x00", name_off)
            name = names[name_off:end].decode("ascii", "replace") if end >= 0 else ""
            if name:
                sections[name] = {"offset": s_off, "size": s_size, "addr": s_addr,
                                  "type": s_type}

    meta = {}
    if METADATA_SECTION in sections:
        sec = sections[METADATA_SECTION]
        try:
            meta = json.loads(blob[sec["offset"]:sec["offset"] + sec["size"]])
        except Exception:
            meta = {}

    return {"big_endian": big, "machine": e_machine, "entry": e_entry,
            "flags": e_flags, "loads": loads, "sections": sections, "meta": meta}


def image_from_elf(path: Path, index: int, expected_size: int, base_addr: int | None) -> tuple[bytes, dict]:
    """从 ELF 取出该组件的真实镜像；如标记为 4 字节翻转则翻回。"""
    blob = path.read_bytes()
    info = parse_elf(blob)
    loads = info["loads"]
    if not loads:
        raise ValueError(f"{path.name}: 没有 PT_LOAD 段")
    if base_addr is not None:
        match = [s for s in loads if s["vaddr"] == base_addr]
        seg = match[0] if match else max(loads, key=lambda s: s["filesz"])
    else:
        seg = max(loads, key=lambda s: s["filesz"])

    payload = blob[seg["offset"]:seg["offset"] + seg["filesz"]]
    if len(payload) != expected_size:
        raise ValueError(
            f"{path.name}: 段大小 {len(payload)} 与基准组件大小 {expected_size} 不一致"
            f"（如确要改尺寸请加 --allow-size-change）")

    meta = info["meta"]
    swapped = meta.get("rx_word_swap")
    if swapped is None:
        # 兜底：主控真身是大端镜像；ELF 若声明小端 + RX 机器码，说明是翻转形态
        swapped = (info["machine"] == EM_RX and not info["big_endian"])
    if swapped:
        payload = codec.word_swap(payload)

    return payload, {"source": path.name, "machine": "RX" if info["machine"] == EM_RX else
                     ("ARM" if info["machine"] == EM_ARM else str(info["machine"])),
                     "swapped": bool(swapped), "entry": f"0x{info['entry']:08x}"}


# ------------------------------------------------------------------ 差异统计


def diff_ranges(old: bytes, new: bytes, limit: int = 6) -> list[str]:
    if len(old) != len(new):
        return [f"长度 {len(old)} -> {len(new)}"]
    spans, start, prev = [], None, None
    for i, (a, b) in enumerate(zip(old, new)):
        if a != b:
            if start is None:
                start = i
            prev = i
        elif start is not None and i - prev > 64:
            spans.append((start, prev))
            start = None
            if len(spans) >= limit:
                break
    if start is not None and len(spans) < limit:
        spans.append((start, prev))
    out = [f"0x{s:06x}-0x{e:06x} ({e - s + 1} B)" for s, e in spans]
    total = sum(1 for a, b in zip(old, new) if a != b)
    return out + [f"合计 {total} 字节不同"] if total else ["无差异"]


# ---------------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", required=True, help="官方基准 .dat（提供头部、trailer 与未改动组件）")
    ap.add_argument("--src", required=True, help="存放 component1.elf / component*.bin 的目录")
    ap.add_argument("--out", required=True, help="输出 .dat 路径")
    ap.add_argument("--allow-size-change", action="store_true",
                    help="允许组件解码长度与基准不同（默认拒绝，防止刷成砖）")
    ap.add_argument("--prefer", choices=("auto", "elf", "bin"), default="auto",
                    help="同一组件同时存在 .elf 与 .bin 时用哪个；auto=内容一致才通过，"
                         "不一致则报错要求明确选择")
    args = ap.parse_args()

    base_raw = codec.read_source(Path(args.base))
    base_images, base_report = codec.unpack(base_raw)
    src = Path(args.src)

    images, details, preserved = [], [], []
    for index, (name, old_image) in enumerate(base_images):
        elf_path = src / f"component{index + 1}.elf"
        bin_path = src / f"component{index + 1}.bin"
        expected = len(old_image)

        if elf_path.exists():
            image, info = image_from_elf(elf_path, index, expected, BASES[index])
            if bin_path.exists() and args.prefer != "elf":
                raw_bin = bin_path.read_bytes()
                if raw_bin != image and args.prefer == "auto":
                    raise ValueError(
                        f"component{index + 1}: .elf 与 .bin 内容不一致，无法判断要用哪个。\n"
                        f"  改的是 ELF → 加 --prefer elf；改的是 .bin（字符串补丁）→ 加 --prefer bin")
                if args.prefer == "bin":
                    image = raw_bin
                    info = {"source": bin_path.name, "machine": "raw",
                            "swapped": False, "entry": "—"}
        elif bin_path.exists():
            image = bin_path.read_bytes()
            info = {"source": bin_path.name, "machine": "raw", "swapped": False, "entry": "—"}
            if len(image) != expected:
                raise ValueError(f"{bin_path.name}: 大小 {len(image)} != 基准 {expected}")
        else:
            image, info = old_image, {"source": "基准", "machine": "raw",
                                      "swapped": False, "entry": "—"}

        if len(image) != expected and not args.allow_size_change:
            raise ValueError(f"component{index + 1}: 尺寸变化需显式 --allow-size-change")

        images.append(image)
        unchanged = image == old_image
        details.append({**info, "index": index + 1, "unchanged": unchanged,
                        "diff": diff_ranges(old_image, image)})
        preserved.append(base_raw[base_report["components"][index]["offset"]:
                                  base_report["components"][index]["offset"]
                                  + base_report["components"][index]["stored_size"]]
                         if unchanged else None)

    out = codec.pack(images, base_report["header_versions"], preserved=preserved)

    # ---- 强制回读校验 ----
    check_images, check_report = codec.unpack(out)
    ok = True
    for i, image in enumerate(images):
        got = hashlib.sha256(check_images[i][1]).hexdigest()
        want = hashlib.sha256(image).hexdigest()
        if got != want:
            ok = False
            print(f"✗ component{i + 1} 回读不一致")
    header_ok = (check_report["header_versions"] == base_report["header_versions"]
                 and out[-2:] == bytes.fromhex(base_report["trailer_hex"])
                 and out[-2:] == codec.TRAILER)
    if not header_ok:
        ok = False
        print("✗ 头部字段或 trailer 不一致")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(out)

    print(f"基准 : {args.base}  ({len(base_raw)} 字节, {base_report['input_sha256'][:16]}…)")
    print(f"版本 : {base_report['header_versions']}   trailer={base_report['trailer_hex']}")
    print()
    for d in details:
        flag = "未改" if d["unchanged"] else "已改"
        print(f"component{d['index']}: {flag:<4} 来源={d['source']:<16} 机器={d['machine']:<4}"
              f" 翻转={str(d['swapped']):<5} {d['diff'][0]}")
        for line in d["diff"][1:]:
            print(f"{'':<13}{line}")
    print()
    print(f"输出 : {out_path}  ({len(out)} 字节, {len(out) - len(base_raw):+d})")
    print(f"SHA-256 : {hashlib.sha256(out).hexdigest()}")
    print(f"回读 : {'通过（四组件内容与输入完全一致，头部与 trailer 合规）' if ok else '失败'}")
    if all(d["unchanged"] for d in details) and out == base_raw:
        print("结论 : 未做任何改动，输出与官方原包逐字节相同")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
