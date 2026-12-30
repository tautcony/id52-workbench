#!/usr/bin/env python3
"""ID-50 DAT 只读解包、ID-52 DAT 编解码、字库查询和字符串扫描。"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import unicodedata
import zlib
from functools import partial
from pathlib import Path

MAGIC = bytes.fromhex("33886677")
ID50_MAGIC = bytes.fromhex("44338899")
ID50_HEADER_SIZE = 0x24
ID50_EXTRAS = (0x100, 0x100)      # 每个组件存储流后的 256 字节 RSA-2048 签名
ID50_TRAILER = bytes.fromhex("4389")
SIGNATURE_SIZE = 0x100
ID50_ROLES = (
    ("Renesas RX 主控", "程序及菜单文案", (1,)),
    ("TI C55x DSP", "数字信号处理引导镜像", (2,)),
)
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
COMPONENT1_BASE = 0xFFE00000        # component1 映射基址
RESOURCE_BASE = 0x05000000          # component4 映射基址
FONT_DIRECTORY = 0x4D010            # component1 内 9 条字库记录
FONT_RECORD = struct.Struct(">BBBBHHHHIII")
GLYPH_RECORD = struct.Struct(">BBBBI")


def autokey_decode(block: bytes, feedback: int, counter: int = 0x43) -> bytes:
    """自反馈异或还原。ID-52 从 0x43 起，ID-50 从 0x59 起，逐字节与 feedback 累加。"""
    out = bytearray(len(block))
    prev = feedback & 0xFF
    for pos, cipher in enumerate(block):
        plain = cipher ^ ((prev + counter + pos) & 0xFF)
        out[pos] = plain
        prev = plain
    return bytes(out)


def autokey_encode(data: bytes, feedback: int, counter: int = 0x43) -> bytes:
    out = bytearray(len(data))
    prev = feedback & 0xFF
    for pos, plain in enumerate(data):
        out[pos] = plain ^ ((prev + counter + pos) & 0xFF)
        prev = plain
    return bytes(out)


def lzss_decompress(data: bytes, length: int) -> bytes:
    """Okumura LZSS：4KiB 环形缓冲，游标初值 0xFEE，flag 字节 LSB first，匹配 3..18 字节。"""
    if not 0 < length <= 32 * 1024 * 1024:
        raise ValueError(f"解码长度异常: {length}")
    # 前置零区模拟初始窗口，匹配可直接从已解码部分切片。
    out = bytearray(4096)
    length += 4096
    pos = 0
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
            else:
                if pos + 2 > len(data):
                    raise ValueError("LZSS 匹配对截断")
                lo, hi = data[pos], data[pos + 1]
                pos += 2
                start = lo | ((hi & 0xF0) << 4)
                count = (hi & 0x0F) + 3
                if len(out) + count > length:
                    raise ValueError("匹配超出声明长度")
                distance = ((len(out) + 0xFEE - start) & 0xFFF) or 4096
                source = len(out) - distance
                chunk = out[source:source + count]
                if distance < count:
                    chunk = (chunk * ((count + distance - 1) // distance))[:count]
                out.extend(chunk)
    if pos != len(data):
        raise ValueError(f"压缩流未消费完: 剩余 {len(data) - pos} 字节")
    return bytes(memoryview(out)[4096:])


def lzss_compress(data: bytes, depth: int = 48, *, progress=None) -> bytes:
    """用最近匹配优先的 LZSS 编码。首组使用字面量，满足 Autokey 的 0xFF 锚点。"""
    n = len(data)
    if not 0 < n <= 32 * 1024 * 1024:
        raise ValueError(f"输入长度异常: {n}")
    out = bytearray()
    table: dict[bytes, list[int]] = {}
    pos = 0
    next_update = 0
    # 分批清理旧索引，只带入仍可引用的 4096 - 18 字节，不改变编码边界。
    next_reset = 65536
    while pos < n:
        if progress and pos >= next_update:
            progress(pos, n)
            next_update = pos + 64 * 1024
        if pos >= next_reset:
            table.clear()
            for j in range(pos - 4078, pos):
                table.setdefault(data[j:j + 3], []).append(j)
            next_reset = pos + 65536
        flag_offset = len(out)
        out.append(0xFF)
        for bit in range(8):
            if pos >= n:
                break
            best_len, best_start = 0, 0
            if pos >= 8 and pos + 3 <= n:
                key = data[pos:pos + 3]
                candidates = table.get(key)
                if candidates and pos - candidates[-1] <= 4078:
                    target = data[pos:pos + 18]
                    limit = len(target)
                    for rank, cand in enumerate(reversed(candidates)):
                        if pos - cand > 4078 or (depth > 0 and rank >= depth):
                            break
                        if best_len and data[cand + best_len] != data[pos + best_len]:
                            continue
                        if data.startswith(target, cand):
                            best_len, best_start = limit, (0xFEE + cand) & 0xFFF
                            break
                        ln = 3
                        while ln < limit and data[cand + ln] == data[pos + ln]:
                            ln += 1
                        if ln > best_len:
                            best_len, best_start = ln, (0xFEE + cand) & 0xFFF
            if best_len >= 3:
                out.extend((best_start & 0xFF, ((best_start >> 4) & 0xF0) | (best_len - 3)))
                out[flag_offset] &= ~(1 << bit) & 0xFF
                step = best_len
            else:
                out.append(data[pos])
                step = 1
            for i in range(pos, min(pos + step, n - 2)):
                table.setdefault(data[i:i + 3], []).append(i)
            pos += step
    if progress:
        progress(n, n)
    return bytes(out)


def header_feedbacks(fields: list[bytes]) -> list[int]:
    """四个组件各自的 Autokey 初始 feedback，来源：0xffeacb74 / 0xffe65404 / 0xffe8f654 / 0xffe80cc3。"""
    return [
        sum(fields[0]) & 0xFF,
        sum(fields[1]) & 0xFF,
        sum(fields[2]) & 0xFF,
        sum(b"".join(fields[3:7])) & 0xFF,
    ]


def parse_header(raw: bytes) -> dict:
    id50 = raw.startswith(ID50_MAGIC)
    if not id50 and not raw.startswith(MAGIC):
        raise ValueError("未知 DAT：magic 不符")
    header_size = ID50_HEADER_SIZE if id50 else HEADER_SIZE
    if len(raw) < header_size:
        raise ValueError("DAT 文件头截断")
    roles = ID50_ROLES if id50 else COMPONENT_ROLES
    extras = ID50_EXTRAS if id50 else (16,) * len(roles)
    table = header_size - 8 * len(roles)
    fields = [raw[i:i + FIELD_SIZE] for i in range(4, table, FIELD_SIZE)]
    sizes = list(struct.iter_unpack(">II", raw[table:header_size]))
    if id50:
        if any(not stored or not 0 < decoded <= 32 * 1024 * 1024 for stored, decoded in sizes):
            raise ValueError("ID-50 组件长度非法")
    base = header_size + sum(stored for stored, _ in sizes) + sum(extras)
    tail_size = len(raw) - base
    expected_trailer = ID50_TRAILER if id50 else TRAILER
    if tail_size not in (len(expected_trailer), len(expected_trailer) + SIGNATURE_SIZE):
        raise ValueError("DAT 长度与组件布局不符")
    if raw[base:base + len(expected_trailer)] != expected_trailer:
        raise ValueError("DAT 机型 trailer 不符")
    if id50:
        if tail_size != 2 + SIGNATURE_SIZE:
            raise ValueError("ID-50 DAT 长度与组件布局不符")
    return {
        "model": "ID-50" if id50 else "ID-52",
        "versions": [f.decode("ascii").strip() for f in fields],
        "fields_raw": fields,
        "sizes": sizes,
        "feedbacks": [sum(f) & 255 for f in fields] if id50 else header_feedbacks(fields),
        "header_size": header_size,
        "roles": roles,
        "extras": extras,
        "counter": 0x59 if id50 else 0x43,
    }


def unpack(raw: bytes, *, allow_id50: bool = False) -> tuple[list[tuple[str, bytes]], dict]:
    """仅只读提取入口允许两组件布局，避免写回等流程误用 ID-52 映射。"""
    id50 = raw.startswith(ID50_MAGIC)
    if id50 and not allow_id50:
        raise ValueError("ID-50 仅支持 info 和 unpack，请使用 id52 unpack")
    header = parse_header(raw)
    pos = header["header_size"]
    images: list[tuple[str, bytes]] = []
    report = {
        "model": "ID-50" if id50 else "ID-52",
        "input_size": len(raw),
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "header_versions": header["versions"],
        "components": [],
    }
    if id50:
        report.update(header_hex=raw[:pos].hex(), integrity_verified=False)
    for index, (stored_size, decoded_size) in enumerate(header["sizes"]):
        extra_size = header["extras"][index]
        name = f"component{index + 1}.bin"
        if pos + stored_size + extra_size > len(raw):
            raise ValueError(f"component{index + 1}: 长度域非法")
        block = raw[pos:pos + stored_size]
        extra = raw[pos + stored_size:pos + stored_size + extra_size]
        feedback = header["feedbacks"][index]
        if not id50 and index == 1 and stored_size == decoded_size == 0:
            if header["fields_raw"][index] != bytes(FIELD_SIZE) or extra != bytes(extra_size):
                raise ValueError("component2: 空槽版本或校验字节非零")
            image = b""
        else:
            if not stored_size or not 0 < decoded_size <= 32 * 1024 * 1024:
                raise ValueError(f"component{index + 1}: 长度域非法")
            if not id50 and hashlib.md5(block).digest() != extra:
                raise ValueError(f"component{index + 1}: MD5 不符（文件被改动或损坏）")
            compressed = autokey_decode(block, feedback, header["counter"])
            if compressed[0] != 0xFF:
                raise ValueError(f"component{index + 1}: Autokey feedback 推导失败（首 flag != 0xFF）")
            image = lzss_decompress(compressed, decoded_size)
        images.append((name, image))
        role, purpose, fields = header["roles"][index]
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
            "signature_hex" if id50 else "stored_md5": extra.hex(),
            "decoded_sha256": hashlib.sha256(image).hexdigest(),
        })
        pos += stored_size + extra_size
    tail = raw[pos:]
    report["trailer_hex"] = tail[:2].hex()
    if len(tail) == 2 + SIGNATURE_SIZE:
        report["signature_hex"] = tail[2:].hex()
    if not id50:
        report["trailer_standard"] = tail[:2] == TRAILER
    return images, report


def pack(images: list[bytes], versions: list[str], preserved: list[bytes | None] | None = None,
         trailer: bytes = TRAILER, *, progress=None, on_verify=None) -> bytes:
    """复用未改组件的原始存储流，使其封装字节保持一致。"""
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
        if not image:
            if index != 1 or fields[index] != bytes(FIELD_SIZE):
                raise ValueError(f"component{index + 1}: 仅版本字段全零的副控可为空槽")
            blocks.append(b"")
            continue
        reuse = preserved[index] if preserved else None
        if reuse is not None:
            blocks.append(reuse)
            continue
        update = None
        if progress:
            label = f"component{index + 1} 压缩 (B)"
            update = partial(progress, label)
        stream = lzss_compress(image, progress=update)
        if stream[0] != 0xFF:
            raise ValueError(f"component{index + 1}: 压缩流首字节不是 0xFF")
        block = autokey_encode(stream, feedbacks[index])
        blocks.append(block)

    out = bytearray(MAGIC)
    for field in fields:
        out.extend(field)
    for image, block in zip(images, blocks):
        out.extend(struct.pack(">II", len(block), len(image)))
    for block in blocks:
        out.extend(block)
        out.extend(hashlib.md5(block).digest() if block else b"\x00" * 16)
    out.extend(trailer)
    result = bytes(out)
    del out, blocks
    if on_verify:
        on_verify("  回读 DAT，核对四个组件、头部和 trailer")
    decoded, report = unpack(result)
    for index, (_, actual) in enumerate(decoded):
        if actual != images[index]:
            raise ValueError(f"component{index + 1}: 编解码往返校验失败")
    if report["header_versions"] != versions or report["trailer_hex"] != trailer.hex():
        raise ValueError("头部字段或 trailer 不一致")
    return result


def word_swap(raw: bytes | bytearray) -> bytes:
    """按 4 字节整体翻转，生成分析环境可直接解码的镜像（见 docs 手册）。"""
    body = len(raw) // 4 * 4
    return b"".join(bytes(raw[i:i + 4][::-1]) for i in range(0, body, 4)) + bytes(raw[body:])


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


def load_components(root: Path) -> tuple[bytes, bytes]:
    c1 = (root / "component1.bin").read_bytes()
    c4 = (root / "component4.bin").read_bytes()
    return c1, c4


FONT0_SIGNATURE = bytes.fromhex("220020df8140e0409ffceaa4")


def _font_directory_offset(c1: bytes) -> int:
    if c1[FONT_DIRECTORY:FONT_DIRECTORY + len(FONT0_SIGNATURE)] == FONT0_SIGNATURE:
        return FONT_DIRECTORY
    pos = c1.find(FONT0_SIGNATURE)
    return pos if pos >= 0 else FONT_DIRECTORY


def read_fonts(c1: bytes, c4: bytes) -> list[dict]:
    dir_off = _font_directory_offset(c1)
    fonts = []
    for index in range(9):
        base = dir_off + FONT_RECORD.size * index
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


def cmd_info(args) -> int:
    raw = read_source(Path(args.dat))
    header = parse_header(raw)
    pos = header["header_size"]
    rows = []
    for i, (stored, decoded) in enumerate(header["sizes"]):
        role, purpose, _ = header["roles"][i]
        rows.append((str(i + 1), f"{pos:#x}", str(stored), str(decoded),
                     str(header["feedbacks"][i]), role, purpose))
        pos += stored + header["extras"][i]
    tail = raw[pos:]
    trailer = tail[:2]
    details = (("文件", f"{args.dat}  ({len(raw)} 字节)"),
               ("SHA-256", hashlib.sha256(raw).hexdigest()),
               ("版本字段", str(header["versions"])),
               ("trailer", trailer.hex()))
    if len(tail) == 2 + SIGNATURE_SIZE:
        details += (("签名", f"{SIGNATURE_SIZE} 字节 (RSA-2048/SHA-256，未验证)"),)
    label_width = max(_display_width(label) for label, _ in details)
    for label, value in details:
        print(f"{label}{' ' * (label_width - _display_width(label))} : {value}")
    headers = ("组件", "偏移", "存储字节", "解码字节", "Feedback", "硬件", "用途")
    for line in _format_info_table(headers, rows):
        print(line)
    tail_label = "尾部剩余"
    if len(tail) == 2 + SIGNATURE_SIZE:
        tail_text = f"{len(tail)} 字节 (trailer 2 + 签名 {SIGNATURE_SIZE})"
    else:
        tail_text = f"{len(tail)} 字节 (trailer)"
    print(f"{tail_label}{' ' * (label_width - _display_width(tail_label))} : {tail_text}")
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
    return extract_bins(read_source(Path(args.dat)), Path(args.outdir))


def extract_bins(raw: bytes, outdir: Path) -> int:
    images, report = unpack(raw, allow_id50=True)
    if report.get("model") == "ID-50":
        print("ID-50 仅提取裸组件；组件签名、全局签名与 trailer 已保留在 manifest.json，未复核 RSA 签名。")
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
    raw = read_source(Path(args.dat))
    header = parse_header(raw)
    if header["model"] == "ID-50":
        images, report = unpack(raw, allow_id50=True)
        rebuilt = bytearray(raw[:header["header_size"]])
        for (name, data), comp, _ in zip(images, report["components"], header["extras"], strict=True):
            compressed = lzss_compress(data)
            block = autokey_encode(compressed, comp["autokey_feedback"], header["counter"])
            struct.pack_into(">II", rebuilt, 4 + len(header["versions"]) * FIELD_SIZE + (int(name[9]) - 1) * 8,
                             len(block), len(data))
            rebuilt.extend(block)
            rebuilt.extend(bytes.fromhex(comp["signature_hex"]))
        rebuilt.extend(bytes.fromhex(report["trailer_hex"]))
        if "signature_hex" in report:
            rebuilt.extend(bytes.fromhex(report["signature_hex"]))
        decoded_again, _ = unpack(bytes(rebuilt), allow_id50=True)
        ok = True
        for (name, data), (_, again) in zip(images, decoded_again):
            same = data == again
            ok &= same
            print(f"{name}: 重压缩回读 {'一致' if same else '不一致'}  ({len(data)} 字节)")
        print("说明: 各组件签名、末尾签名与 trailer 已原样保留，未复核 RSA 签名。")
        print("结论:", "通过（容器可解码、可重压缩且内容无损）" if ok else "失败")
        return 0 if ok else 1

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
    print(f"{src} -> {dst} （4 字节翻转，以 RX:LE:32 载入即可解码）")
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
            glyph = glyph_of(f, c4, code)
            if glyph is None or glyph.get("empty"):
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
    base = 0x100000000 - len(data) if len(data) in (0x1F8000, 0x200000) else 0xFFE00000
    for h in hits[: args.limit]:
        off = f"0x{h['offset']:06x}"
        va = f"0x{base + h['offset']:08x}" if args.file.endswith("component1.bin") else ""
        print(f"{off} {va:>12}  [{h['kind']}] {h['text']}")
    return 0


def cmd_pack(args) -> int:
    base_raw = Path(args.base).read_bytes()
    base_images, base_report = unpack(base_raw)
    root = Path(args.components)
    images = []
    for i, (_name, _old) in enumerate(base_images):
        path = root / f"component{i + 1}.bin"
        images.append(path.read_bytes() if path.exists() else _old)
    preserved = []
    for i, (_name, old) in enumerate(base_images):
        preserved.append(None if images[i] != old else
                         base_raw[base_report["components"][i]["offset"]:
                                  base_report["components"][i]["offset"]
                                  + base_report["components"][i]["stored_size"]])
    out = pack(images, base_report["header_versions"], preserved=preserved)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_bytes(out)
    changed = [i + 1 for i in range(4) if images[i] != base_images[i][1]]
    print(f"改动组件: {changed or '无'}")
    print(f"输出 {args.out}: {len(out)} 字节 (原 {len(base_raw)}, {len(out) - len(base_raw):+d})")
    print("回读校验: 通过")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 dat", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("info", help="打印头部表与组件偏移")
    p.add_argument("dat")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("unpack", help="解包为 ID-50 两个或 ID-52 四个 component*.bin + manifest.json")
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

    p = sub.add_parser("swap", help="生成 4 字节翻转镜像（供静态分析载入）")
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

    args = parser.parse_args(argv)
    return args.func(args)
