#!/usr/bin/env python3
"""Icom ID-52A/E 官方固件 (.dat) 容器编解码 / 字库 / 字符串工具 —— 纯标准库，无第三方依赖。

针对 ID-52E 1.27 (52E127.dat) 实测通过，也适用于同族 1.23/1.25/1.26 容器（decode 路径一致）。

用法：
    python3 tools/id52_dat.py info     52E127.dat
    python3 tools/id52_dat.py unpack   52E127.dat build/127
    python3 tools/id52_dat.py verify   52E127.dat
    python3 tools/id52_dat.py swap     build/127/component1.bin build/127/component1_swapped.bin
    python3 tools/id52_dat.py fonts    build/127
    python3 tools/id52_dat.py coverage build/127 --text "菜单 设置 频率 信道"
    python3 tools/id52_dat.py glyphs   build/127 --font 3 --out build/127/glyphs
    python3 tools/id52_dat.py strings  build/127/component1.bin --min 5
    python3 tools/id52_dat.py pack     --base 52E127.dat --components build/127 --out build/52E127mod.dat

容器格式（全部大端）：
    0x00  4B   magic 33 88 66 77
    0x04  56B  7 个 8 字节 ASCII 版本字段（空格右填充），即 0x04..0x3b
    0x3c  32B  4 组 (stored_size, decoded_size)，各 BE uint32
    0x5c  ...  4 段存储流，每段后紧跟 16 字节 MD5（对该段「存储字节」计算）
    EOF-2  2B  trailer 38 67（非校验和，是机型 ID "3867"）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import unicodedata
import zlib
from pathlib import Path

MAGIC = bytes.fromhex("33886677")
TRAILER = bytes.fromhex("3867")
HEADER_SIZE = 0x5C
FIELD_COUNT = 7
FIELD_SIZE = 8
COMPONENT_ROLES = (
    ("Renesas RX 主控", "菜单、语言选择、文本与字库目录", (1,)),
    ("ARM Cortex-M 副控", "设备辅助控制，菜单汉化保留原块", (2,)),
    ("TI C55x DSP", "数字信号处理，菜单汉化保留原块", (3,)),
    ("外部 NOR 资源", "界面图像、字形描述符与点阵等，补字位于 Bank 1", (4, 5, 6, 7)),
)
RESOURCE_BASE = 0x05000000          # component4 映射基址
FONT_DIRECTORY = 0x4D010            # component1 内 9 条字库记录
FONT_RECORD = struct.Struct(">BBBBHHHHIII")
GLYPH_RECORD = struct.Struct(">BBBBI")

# ---------------------------------------------------------------- 编解码核心


def autokey_decode(block: bytes, feedback: int) -> bytes:
    """自反馈异或还原。counter 从 0x43(=67) 起，逐字节与 feedback 累加。"""
    out = bytearray(len(block))
    prev = feedback & 0xFF
    for pos, cipher in enumerate(block):
        plain = cipher ^ ((prev + 0x43 + pos) & 0xFF)
        out[pos] = plain
        prev = plain
    return bytes(out)


def autokey_encode(data: bytes, feedback: int) -> bytes:
    out = bytearray(len(data))
    prev = feedback & 0xFF
    for pos, plain in enumerate(data):
        out[pos] = plain ^ ((prev + 0x43 + pos) & 0xFF)
        prev = plain
    return bytes(out)


def lzss_decompress(data: bytes, length: int) -> bytes:
    """Okumura LZSS：4KiB 环形缓冲，游标初值 0xFEE，flag 字节 LSB first，匹配 3..18 字节。"""
    if not 0 < length <= 32 * 1024 * 1024:
        raise ValueError(f"解码长度异常: {length}")
    ring = bytearray(4096)
    cursor = 0xFEE
    pos = 0
    out = bytearray()
    while len(out) < length:
        if pos >= len(data):
            raise ValueError("LZSS flag 流截断")
        flags = data[pos]
        pos += 1
        for bit in range(8):
            if len(out) == length:
                break
            if flags & (1 << bit):
                if pos >= len(data):
                    raise ValueError("LZSS 字面量截断")
                v = data[pos]
                pos += 1
                out.append(v)
                ring[cursor] = v
                cursor = (cursor + 1) & 0xFFF
            else:
                if pos + 2 > len(data):
                    raise ValueError("LZSS 匹配对截断")
                lo, hi = data[pos], data[pos + 1]
                pos += 2
                start = lo | ((hi & 0xF0) << 4)
                count = (hi & 0x0F) + 3
                if len(out) + count > length:
                    raise ValueError("匹配超出声明长度")
                for j in range(count):
                    v = ring[(start + j) & 0xFFF]
                    out.append(v)
                    ring[cursor] = v
                    cursor = (cursor + 1) & 0xFFF
    if pos != len(data):
        raise ValueError(f"压缩流未消费完: 剩余 {len(data) - pos} 字节")
    return bytes(out)


def lzss_compress(data: bytes, depth: int = 48) -> bytes:
    """贪心 LZSS 压缩，3 字节前缀哈希链 + 最近优先，语义与解码器严格对称。

    首组固定全字面量，保证 Autokey 首字节锚点 (compressed[0] == 0xFF) 成立。
    """
    n = len(data)
    if not 0 < n <= 32 * 1024 * 1024:
        raise ValueError(f"输入长度异常: {n}")
    out = bytearray()
    table: dict[bytes, list[int]] = {}
    pos = 0
    while pos < n:
        flag_offset = len(out)
        out.append(0xFF)
        for bit in range(8):
            if pos >= n:
                break
            best_len, best_start = 0, 0
            if pos >= 8 and pos + 3 <= n:
                key = data[pos:pos + 3]
                for cand in reversed(table.get(key, ())[-depth:]):
                    dist = pos - cand
                    if dist > 4078:
                        continue
                    limit = min(18, n - pos)
                    ln = 3
                    while ln < limit and data[cand + ln] == data[pos + ln]:
                        ln += 1
                    if ln > best_len:
                        best_len, best_start = ln, (0xFEE + cand) & 0xFFF
                        if ln == 18:
                            break
            if best_len >= 3:
                out.extend((best_start & 0xFF, ((best_start >> 4) & 0xF0) | (best_len - 3)))
                out[flag_offset] &= ~(1 << bit) & 0xFF
                step = best_len
            else:
                out.append(data[pos])
                step = 1
            for i in range(pos, pos + step):
                if i + 3 <= n:
                    table.setdefault(data[i:i + 3], []).append(i)
            pos += step
    return bytes(out)


# ---------------------------------------------------------------- 容器读写


def header_feedbacks(fields: list[bytes]) -> list[int]:
    """四个组件各自的 Autokey 初始 feedback，来源：0xffeacb74 / 0xffe65404 / 0xffe8f654 / 0xffe80cc3。"""
    return [
        sum(fields[0]) & 0xFF,
        sum(fields[1]) & 0xFF,
        sum(fields[2]) & 0xFF,
        sum(b"".join(fields[3:7])) & 0xFF,
    ]


def parse_header(raw: bytes) -> dict:
    if len(raw) < HEADER_SIZE or raw[:4] != MAGIC:
        raise ValueError("不是 ID-52 DAT：magic 不符")
    fields = [raw[4 + i * 8: 12 + i * 8] for i in range(FIELD_COUNT)]
    sizes = [struct.unpack_from(">II", raw, 0x3C + i * 8) for i in range(4)]
    return {
        "versions": [f.decode("ascii").strip() for f in fields],
        "fields_raw": fields,
        "sizes": sizes,
        "feedbacks": header_feedbacks(fields),
    }


def unpack(raw: bytes) -> tuple[list[tuple[str, bytes]], dict]:
    header = parse_header(raw)
    pos = HEADER_SIZE
    images: list[tuple[str, bytes]] = []
    report = {
        "input_size": len(raw),
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "header_versions": header["versions"],
        "components": [],
    }
    for index, (stored_size, decoded_size) in enumerate(header["sizes"]):
        if not stored_size or pos + stored_size + 16 > len(raw):
            raise ValueError(f"component{index + 1}: 长度域非法")
        block = raw[pos:pos + stored_size]
        stored_md5 = raw[pos + stored_size:pos + stored_size + 16]
        if not 0 < decoded_size <= 32 * 1024 * 1024:
            raise ValueError(f"component{index + 1}: 解码长度异常")
        if hashlib.md5(block).digest() != stored_md5:
            raise ValueError(f"component{index + 1}: MD5 不符（文件被改动或损坏）")
        feedback = header["feedbacks"][index]
        compressed = autokey_decode(block, feedback)
        if compressed[0] != 0xFF:
            raise ValueError(f"component{index + 1}: Autokey feedback 推导失败（首 flag != 0xFF）")
        image = lzss_decompress(compressed, decoded_size)
        name = f"component{index + 1}.bin"
        images.append((name, image))
        role, purpose, fields = COMPONENT_ROLES[index]
        report["components"].append({
            "role": role,
            "purpose": purpose,
            "header_fields": list(fields),
            "versions": [header["versions"][i - 1] for i in fields],
            "file": name,
            "offset": pos,
            "stored_size": stored_size,
            "decoded_size": decoded_size,
            "autokey_feedback": feedback,
            "stored_md5": stored_md5.hex(),
            "decoded_sha256": hashlib.sha256(image).hexdigest(),
        })
        pos += stored_size + 16
    report["trailer_hex"] = raw[pos:].hex()
    if raw[pos:] != TRAILER:
        raise ValueError(f"trailer 异常: {raw[pos:]!r}，应为 38 67")
    return images, report


def pack(images: list[bytes], versions: list[str], preserved: list[bytes | None] | None = None,
         trailer: bytes = TRAILER) -> bytes:
    """重新封装。preserved[i] 给定时复用原始存储段（该组件未改动），避免体积膨胀。"""
    if len(images) != 4 or len(versions) != FIELD_COUNT:
        raise ValueError("需要 4 个组件与 7 个版本字段")
    fields = []
    for value in versions:
        raw = value.encode("ascii")
        if len(raw) > FIELD_SIZE:
            raise ValueError(f"版本字段过长: {value!r}")
        fields.append(raw.ljust(FIELD_SIZE, b" "))
    feedbacks = header_feedbacks(fields)

    blocks: list[bytes] = []
    for index, image in enumerate(images):
        reuse = preserved[index] if preserved else None
        if reuse is not None:
            plain = autokey_decode(reuse, feedbacks[index])
            if lzss_decompress(plain, len(image)) != image:
                raise ValueError(f"component{index + 1}: 复用段与原图不一致，拒绝复用")
            blocks.append(reuse)
            continue
        stream = lzss_compress(image)
        if stream[0] != 0xFF:
            raise ValueError(f"component{index + 1}: 压缩流首字节不是 0xFF")
        block = autokey_encode(stream, feedbacks[index])
        # 自检：改包必须能解回原图
        if lzss_decompress(autokey_decode(block, feedbacks[index]), len(image)) != image:
            raise ValueError(f"component{index + 1}: 编解码往返校验失败")
        blocks.append(block)

    out = bytearray(MAGIC)
    for field in fields:
        out.extend(field)
    for image, block in zip(images, blocks):
        out.extend(struct.pack(">II", len(block), len(image)))
    for block in blocks:
        out.extend(block)
        out.extend(hashlib.md5(block).digest())
    out.extend(trailer)
    return bytes(out)


def word_swap(raw: bytes) -> bytes:
    """按 4 字节整体翻转，生成 Ghidra 可直接反汇编的镜像（见 docs 手册）。"""
    body = len(raw) // 4 * 4
    return b"".join(raw[i:i + 4][::-1] for i in range(0, body, 4)) + raw[body:]


def read_source(source: Path) -> bytes:
    """读取 .dat；若给的是只含一个 .dat 的 .zip 也一并支持。"""
    source = Path(source)
    if source.suffix.lower() == ".zip":
        import zipfile
        with zipfile.ZipFile(source) as archive:
            entries = [e for e in archive.infolist()
                       if not e.is_dir() and e.filename.lower().endswith(".dat")]
            if len(entries) != 1:
                raise ValueError(f"zip 内应恰好有 1 个 .dat，实际 {len(entries)} 个")
            return archive.read(entries[0])
    return source.read_bytes()


# ---------------------------------------------------------------- 字库


def load_components(root: Path) -> tuple[bytes, bytes]:
    c1 = (root / "component1.bin").read_bytes()
    c4 = (root / "component4.bin").read_bytes()
    return c1, c4


def read_fonts(c1: bytes, c4: bytes) -> list[dict]:
    fonts = []
    for index in range(9):
        base = FONT_DIRECTORY + FONT_RECORD.size * index
        height, mode, lo, hi, lo2, lo3, hi2, hi3, p1, p2, p3 = FONT_RECORD.unpack_from(c1, base)
        groups = [(a, b, ptr - RESOURCE_BASE) for a, b, ptr in
                  ((lo, hi, p1), (lo2, hi2, p2), (lo3, hi3, p3)) if ptr]
        fonts.append({
            "index": index,
            "line_height": height,
            "pixel_format": {0: "gray2", 1: "gray4"}[mode],
            "groups": groups,
        })
    return fonts


def glyph_of(font: dict, c4: bytes, code: int) -> dict | None:
    for lo, hi, start in font["groups"]:
        if lo <= code <= hi:
            desc = start + (code - lo) * GLYPH_RECORD.size
            width, top, bottom, height, pointer = GLYPH_RECORD.unpack_from(c4, desc)
            if not pointer:
                return {"descriptor": desc, "advance": width, "empty": True}
            return {"descriptor": desc, "advance": width, "top": top, "bottom": bottom,
                    "height": height, "offset": pointer - RESOURCE_BASE, "empty": False}
    return None


def glyph_raster(font: dict, c4: bytes, code: int) -> list[list[int]] | None:
    g = glyph_of(font, c4, code)
    if g is None or g.get("empty"):
        return None
    bits = 4 if font["pixel_format"] == "gray4" else 2
    row_size = (g["advance"] * bits + 7) // 8
    rows = []
    for r in range(g["height"]):
        start = g["offset"] + r * row_size
        data = c4[start:start + row_size]
        values = []
        for x in range(g["advance"]):
            bit = x * bits
            byte = data[bit // 8]
            shift = 8 - bits - (bit % 8)
            values.append((byte >> shift) & ((1 << bits) - 1))
        rows.append(values)
    return rows


def encode_sjis(ch: str) -> int | None:
    try:
        raw = ch.encode("shift_jis")
    except UnicodeEncodeError:
        return None
    if len(raw) == 1:
        return raw[0]
    return (raw[0] << 8) | raw[1]


def glyph_png(rows: list[list[int]], bits: int) -> bytes:
    """无依赖灰度 PNG（白底黑字），放大 4 倍便于目视。"""
    scale = 4
    h = len(rows) * scale
    w = len(rows[0]) * scale if rows else 0
    maxv = (1 << bits) - 1
    lines = []
    for row in rows:
        expanded = []
        for v in row:
            gray = 255 - v * 255 // maxv            # 0=黑墨, max=白底
            expanded.extend([gray] * scale)
        line = bytes(expanded)
        lines.extend([b"\x00" + line] * scale)

    def chunk(name: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + name + payload
                + struct.pack(">I", zlib.crc32(name + payload) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"".join(lines))) + chunk(b"IEND", b""))


# ---------------------------------------------------------------- 字符串扫描


def scan_strings(data: bytes, min_len: int = 5) -> list[dict]:
    """扫描 ASCII 与双字节 Shift-JIS 文本段，给出文件偏移与文本。"""
    hits: list[dict] = []
    n = len(data)
    # ASCII
    i = 0
    while i < n:
        if 0x20 <= data[i] <= 0x7E:
            j = i
            while j < n and 0x20 <= data[j] <= 0x7E:
                j += 1
            if j - i >= min_len:
                hits.append({"offset": i, "kind": "ascii", "text": data[i:j].decode("ascii")})
            i = j
        else:
            i += 1
    # Shift-JIS 双字节（lead 0x81-0x9F / 0xE0-0xEF）
    i = 0
    while i < n - 1:
        lead = data[i]
        if (0x81 <= lead <= 0x9F or 0xE0 <= lead <= 0xEF) and 0x40 <= data[i + 1] <= 0xFC and data[i + 1] != 0x7F:
            j = i
            buf = bytearray()
            while j < n - 1:
                ld = data[j]
                if not (0x81 <= ld <= 0x9F or 0xE0 <= ld <= 0xEF):
                    break
                tr = data[j + 1]
                if not (0x40 <= tr <= 0xFC) or tr == 0x7F:
                    break
                buf.extend((ld, tr))
                j += 2
            if len(buf) >= 4:
                try:
                    text = bytes(buf).decode("shift_jis")
                except UnicodeDecodeError:
                    text = None
                if text and len(text) >= 2:
                    hits.append({"offset": i, "kind": "sjis", "text": text, "bytes": len(buf)})
            i = max(j, i + 1)
        else:
            i += 1
    return hits


# ---------------------------------------------------------------- CLI


def cmd_info(args) -> int:
    raw = Path(args.dat).read_bytes()
    header = parse_header(raw)
    pos = HEADER_SIZE
    details = (("文件", f"{args.dat}  ({len(raw)} 字节)"),
               ("SHA-256", hashlib.sha256(raw).hexdigest()),
               ("版本字段", str(header["versions"])),
               ("trailer", raw[-2:].hex()))
    label_width = max(_display_width(label) for label, _ in details)
    for label, value in details:
        print(f"{label}{' ' * (label_width - _display_width(label))} : {value}")
    rows = []
    for i, (stored, decoded) in enumerate(header["sizes"]):
        role, purpose, _ = COMPONENT_ROLES[i]
        rows.append((str(i + 1), f"{pos:#x}", str(stored), str(decoded),
                     str(header["feedbacks"][i]), role, purpose))
        pos += stored + 16
    headers = ("组件", "偏移", "存储字节", "解码字节", "Feedback", "硬件", "用途")
    for line in _format_info_table(headers, rows):
        print(line)
    print(f"尾部剩余{' ' * (label_width - _display_width('尾部剩余'))} : {len(raw) - pos} 字节 (trailer)")
    return 0


def _display_width(value: str) -> int:
    """Return terminal cell width for ordinary Unicode text."""
    return sum(0 if unicodedata.combining(char) else
               2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
               for char in value)


def _format_info_table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    widths = [max(_display_width(headers[i]), *(_display_width(row[i]) for row in rows))
              for i in range(len(headers))]
    right_aligned = {0, 1, 2, 3, 4}

    def render(cells: tuple[str, ...]) -> str:
        parts = []
        for index, cell in enumerate(cells):
            pad = widths[index] - _display_width(cell)
            parts.append((" " * pad + cell) if index in right_aligned
                         else (cell + " " * pad))
        return "  ".join(parts).rstrip()

    return [render(headers), *(render(row) for row in rows)]


def cmd_unpack(args) -> int:
    raw = Path(args.dat).read_bytes()
    images, report = unpack(raw)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    for name, data in images:
        (outdir / name).write_bytes(data)
    (outdir / "manifest.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for comp in report["components"]:
        print(f"{comp['file']} {comp['role']}: {comp['stored_size']} -> {comp['decoded_size']} 字节  "
              f"sha256={comp['decoded_sha256'][:16]}…")
    print(f"已写出到 {outdir}/  (含 manifest.json)")
    return 0


def cmd_verify(args) -> int:
    raw = Path(args.dat).read_bytes()
    images, report = unpack(raw)
    rebuilt = pack([d for _, d in images], report["header_versions"])
    ok = True
    decoded_again, _ = unpack(rebuilt)
    for (name, data), (_, again) in zip(images, decoded_again):
        same = data == again
        ok &= same
        print(f"{name}: 重封装后 {'一致' if same else '不一致'}  ({len(data)} 字节)")
    print(f"原文件 {len(raw)} 字节 -> 重封装 {len(rebuilt)} 字节 "
          f"({len(rebuilt) - len(raw):+d}, {(len(rebuilt) / len(raw) - 1) * 100:+.1f}%)")
    print("结论:", "通过（容器可解码、可重封装、内容无损）" if ok else "失败")
    return 0 if ok else 1


def cmd_swap(args) -> int:
    src, dst = Path(args.src), Path(args.dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(word_swap(src.read_bytes()))
    print(f"{src} -> {dst} （4 字节翻转，Ghidra 用 RX:LE:32:RXv2 载入）")
    return 0


def cmd_fonts(args) -> int:
    root = Path(args.components)
    c1, c4 = load_components(root)
    fonts = read_fonts(c1, c4)
    print(f"{'ID':<3}{'行高':>5}{'格式':>7}  字形区间（起点为 component4 内偏移）")
    for f in fonts:
        rng = ", ".join(f"0x{a:02X}" if a < 0x100 else f"0x{a:04X}-0x{b:04X}@{s:#08x}"
                        for a, b, s in f["groups"])
        print(f"{f['index']:<3}{f['line_height']:>5}{f['pixel_format']:>7}  {rng or '—'}")
    return 0


def cmd_coverage(args) -> int:
    root = Path(args.components)
    c1, c4 = load_components(root)
    fonts = read_fonts(c1, c4)
    text = args.text
    chars = sorted({ch for ch in text if not ch.isspace()})
    print(f"待检字符 {len(chars)} 个")
    for f in fonts:
        if not f["groups"]:
            continue
        ok, no_code, no_glyph = [], [], []
        for ch in chars:
            code = encode_sjis(ch)
            if code is None:
                no_code.append(ch)
                continue
            if glyph_of(f, c4, code) is None or glyph_of(f, c4, code).get("empty"):
                no_glyph.append(ch)
            else:
                ok.append(ch)
        print(f"font{f['index']} ({f['line_height']}px): 可显示 {len(ok)}/{len(chars)}"
              f"  无字形 {''.join(no_glyph) or '—'}  不可编码 {''.join(no_code) or '—'}")
    return 0


def cmd_glyphs(args) -> int:
    root = Path(args.components)
    c1, c4 = load_components(root)
    fonts = read_fonts(c1, c4)
    font = fonts[args.font]
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    text = args.text
    for ch in dict.fromkeys(text):
        code = encode_sjis(ch)
        if code is None:
            print(f"{ch}: 无法用 Shift-JIS 编码")
            continue
        rows = glyph_raster(font, c4, code)
        if rows is None:
            print(f"{ch} (0x{code:04X}): 空槽")
            continue
        name = f"{code:04X}_{ord(ch):04X}.png"
        (outdir / name).write_bytes(glyph_png(rows, 4 if font["pixel_format"] == "gray4" else 2))
        if args.ascii:
            print(f"--- {ch} 0x{code:04X} ---")
            for row in rows:
                print("".join("#" if (v * 255 // ((1 << (4 if font['pixel_format'] == 'gray4' else 2)) - 1)) < 96
                              else "." for v in row))
    print(f"已输出 {len(list(outdir.glob('*.png')))} 张字形到 {outdir}/")
    return 0


def cmd_strings(args) -> int:
    data = Path(args.file).read_bytes()
    hits = scan_strings(data, args.min)
    if args.filter:
        key = args.filter.lower()
        hits = [h for h in hits if key in h["text"].lower()]
    hits.sort(key=lambda h: h["offset"])
    print(f"共 {len(hits)} 条匹配")
    for h in hits[: args.limit]:
        off = f"0x{h['offset']:06x}"
        va = f"0x{0xFFE00000 + h['offset']:08x}" if args.file.endswith("component1.bin") else ""
        print(f"{off} {va:>12}  [{h['kind']}] {h['text']}")
    return 0


def cmd_pack(args) -> int:
    base_raw = Path(args.base).read_bytes()
    base_images, base_report = unpack(base_raw)
    root = Path(args.components)
    images = []
    for i, (name, _old) in enumerate(base_images):
        path = root / f"component{i + 1}.bin"
        images.append(path.read_bytes() if path.exists() else _old)
    preserved = []
    for i, (name, old) in enumerate(base_images):
        preserved.append(None if images[i] != old else
                         base_raw[base_report["components"][i]["offset"]:
                                  base_report["components"][i]["offset"]
                                  + base_report["components"][i]["stored_size"]])
    out = pack(images, base_report["header_versions"], preserved=preserved)
    Path(args.out).write_bytes(out)
    changed = [i + 1 for i in range(4) if images[i] != base_images[i][1]]
    print(f"改动组件: {changed or '无'}")
    print(f"输出 {args.out}: {len(out)} 字节 (原 {len(base_raw)}, {len(out) - len(base_raw):+d})")
    # 回读校验
    check, rep = unpack(out)
    ok = all(check[i][1] == images[i] for i in range(4))
    print("回读校验:", "通过" if ok else "失败")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("info", help="打印头部表与组件偏移")
    p.add_argument("dat")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("unpack", help="解包为 4 个 component*.bin + manifest.json")
    p.add_argument("dat")
    p.add_argument("outdir")
    p.set_defaults(func=cmd_unpack)

    p = sub.add_parser("verify", help="解码 + 重封装 + 内容回读校验")
    p.add_argument("dat")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("pack", help="用组件目录重新封装（未改动的组件复用原始存储段）")
    p.add_argument("--base", required=True)
    p.add_argument("--components", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("swap", help="生成 4 字节翻转镜像供 Ghidra 反汇编")
    p.add_argument("src")
    p.add_argument("dst")
    p.set_defaults(func=cmd_swap)

    p = sub.add_parser("fonts", help="打印 9 条字库记录")
    p.add_argument("components")
    p.set_defaults(func=cmd_fonts)

    p = sub.add_parser("coverage", help="检查一段文本的字形覆盖")
    p.add_argument("components")
    p.add_argument("--text", required=True)
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("glyphs", help="导出字形的 PNG 预览")
    p.add_argument("components")
    p.add_argument("--font", type=int, default=3)
    p.add_argument("--text", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--ascii", action="store_true")
    p.set_defaults(func=cmd_glyphs)

    p = sub.add_parser("strings", help="扫描 ASCII / Shift-JIS 字符串")
    p.add_argument("file")
    p.add_argument("--min", type=int, default=5)
    p.add_argument("--filter", default="")
    p.add_argument("--limit", type=int, default=60)
    p.set_defaults(func=cmd_strings)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
