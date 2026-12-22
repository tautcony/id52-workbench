#!/usr/bin/env python3
"""从官方 ID-52E 1.27 DAT 提取 9 套原厂字库的基线统计与样张 PNG。

用法：
    uv run --locked python tools/analysis/extract_font_baseline.py
    uv run --locked python tools/analysis/extract_font_baseline.py --dat 52E127.dat --images-dir docs/images/fonts --json build/scratch/font_baseline.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools._id52 import dat as datmod
from tools.analysis.paths import BUILD, input_name

SMALL_FONT_LAYOUT = {
    1: (4, 6),   # (scale, cols)
    2: (3, 12),
    5: (2, 6),
    8: (3, 4),
}

FULL_FONT_INDICES = (0, 3, 4, 6, 7)
UI_FONT_CANDIDATES = (
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
)


def decode_sjis_code(code: int) -> str:
    if code < 0x100:
        if 0x20 <= code <= 0x7E:
            return chr(code)
        try:
            return bytes([code]).decode("shift_jis")
        except UnicodeDecodeError:
            return f"\\x{code:02X}"
    b = bytes([(code >> 8) & 0xFF, code & 0xFF])
    try:
        return b.decode("shift_jis")
    except UnicodeDecodeError:
        return f"\\x{code:04X}"


def classify_code(code: int) -> str:
    if code < 0x100:
        if 0x20 <= code <= 0x7E:
            return "ascii"
        if 0xA1 <= code <= 0xDF:
            return "halfwidth_kana"
        return "single_other"
    ch = decode_sjis_code(code)
    if len(ch) == 1:
        cp = ord(ch)
        if 0x3040 <= cp <= 0x309F:
            return "hiragana"
        if 0x30A0 <= cp <= 0x30FF:
            return "katakana"
        if 0x4E00 <= cp <= 0x9FFF:
            if 0x889F <= code <= 0x9872:
                return "kanji_jis1"
            if 0x989F <= code <= 0xEAA4:
                return "kanji_jis2"
            return "kanji_other"
        if 0xFF01 <= cp <= 0xFF60:
            return "fullwidth_ascii"
        if 0x0391 <= cp <= 0x03C9:
            return "greek"
        if 0x0401 <= cp <= 0x0451:
            return "cyrillic"
        if 0x2500 <= cp <= 0x254B:
            return "box_drawing"
        return "symbol_other"
    return "unmapped_sjis"


def _find_clusters(entries: list[tuple[int, int, int, int, int, int, int]], gap: int = 64) -> list[dict]:
    if not entries:
        return []
    ordered = sorted(entries, key=lambda x: x[0])
    clusters = []
    cs, ce, cc = ordered[0][0], ordered[0][0] + ordered[0][1], 1
    for boff, sz, *_ in ordered[1:]:
        if boff - ce > gap:
            clusters.append({"start": hex(cs), "end": hex(ce), "bytes": ce - cs, "glyphs": cc})
            cs, ce, cc = boff, boff + sz, 1
        else:
            ce = max(ce, boff + sz)
            cc += 1
    clusters.append({"start": hex(cs), "end": hex(ce), "bytes": ce - cs, "glyphs": cc})
    return clusters


def analyze_fonts(c1: bytes, c4: bytes) -> dict:
    fonts = datmod.read_fonts(c1, c4)
    all_bmp_ptrs: dict[tuple[int, int], set[int]] = {}
    full_sets: dict[int, set[int]] = {}
    items = []

    for f in fonts:
        idx = f["index"]
        lh = f["line_height"]
        fmt = f["pixel_format"]
        bits = 4 if fmt == "gray4" else 2
        dir_off = datmod.FONT_DIRECTORY + datmod.FONT_RECORD.size * idx
        raw_rec = c1[dir_off:dir_off + datmod.FONT_RECORD.size]

        desc_ranges = []
        desc_bytes = 0
        slots = 0
        non_empty_codes: list[int] = []
        cats: Counter[str] = Counter()
        advs: list[int] = []
        heights: list[int] = []
        tops: list[int] = []
        bots: list[int] = []
        seen_bmp: dict[int, int] = {}
        bmp_entries: list[tuple[int, int, int, int, int, int, int]] = []

        for lo_g, hi_g, start in f["groups"]:
            cnt = hi_g - lo_g + 1
            end = start + cnt * datmod.GLYPH_RECORD.size
            desc_ranges.append({
                "code_lo": hex(lo_g),
                "code_hi": hex(hi_g),
                "offset_start": hex(start),
                "offset_end": hex(end),
                "slots": cnt,
                "bytes": cnt * datmod.GLYPH_RECORD.size,
            })
            desc_bytes += cnt * datmod.GLYPH_RECORD.size
            slots += cnt
            for code in range(lo_g, hi_g + 1):
                desc = start + (code - lo_g) * datmod.GLYPH_RECORD.size
                adv, top, bot, h, bptr = struct.unpack_from(">BBBBI", c4, desc)
                if not bptr or h == 0 or adv == 0:
                    continue
                boff = bptr - datmod.RESOURCE_BASE
                bpl = (adv * bits + 7) >> 3
                sz = bpl * h
                non_empty_codes.append(code)
                cats[classify_code(code)] += 1
                advs.append(adv)
                heights.append(h)
                tops.append(top)
                bots.append(bot)
                if boff not in seen_bmp or seen_bmp[boff] < sz:
                    seen_bmp[boff] = sz
                all_bmp_ptrs.setdefault((boff, sz), set()).add(idx)
                bmp_entries.append((boff, sz, code, adv, h, top, bot))

        if idx in FULL_FONT_INDICES:
            full_sets[idx] = set(non_empty_codes)

        bmp_bytes = sum(seen_bmp.values())
        entry: dict = {
            "index": idx,
            "line_height": lh,
            "pixel_format": fmt,
            "directory_offset": hex(dir_off),
            "directory_raw_hex": raw_rec.hex(),
            "slots": slots,
            "non_empty": len(non_empty_codes),
            "unique_bitmaps": len(seen_bmp),
            "descriptor_bytes": desc_bytes,
            "bitmap_bytes": bmp_bytes,
            "total_bytes": desc_bytes + bmp_bytes,
            "descriptor_ranges": desc_ranges,
            "bitmap_clusters": _find_clusters(bmp_entries),
            "categories": dict(sorted(cats.items())),
            "metrics": {
                "advance_min": min(advs) if advs else 0,
                "advance_max": max(advs) if advs else 0,
                "advance_common": Counter(advs).most_common(3),
                "height_min": min(heights) if heights else 0,
                "height_max": max(heights) if heights else 0,
                "height_common": Counter(heights).most_common(3),
                "top_min": min(tops) if tops else 0,
                "top_max": max(tops) if tops else 0,
                "bottom_min": min(bots) if bots else 0,
                "bottom_max": max(bots) if bots else 0,
            },
        }
        if idx in SMALL_FONT_LAYOUT:
            entry["glyphs"] = [
                {
                    "code": hex(code),
                    "char": decode_sjis_code(code),
                    "advance": adv,
                    "height": h,
                    "top": top,
                    "bottom": bot,
                    "bitmap_offset": hex(boff),
                    "bytes": sz,
                }
                for boff, sz, code, adv, h, top, bot in sorted(bmp_entries, key=lambda x: x[2])
            ]
        items.append(entry)

    global_bmp: dict[int, int] = {}
    shared_count = 0
    for (off, sz), idxs in all_bmp_ptrs.items():
        if len(idxs) > 1:
            shared_count += 1
        if off not in global_bmp or global_bmp[off] < sz:
            global_bmp[off] = sz

    base_set = full_sets[0]
    full_equal = {str(idx): (full_sets[idx] == base_set) for idx in FULL_FONT_INDICES}
    total_desc = sum(x["descriptor_bytes"] for x in items)
    total_bmp = sum(global_bmp.values())

    return {
        "summary": {
            "font_count": len(items),
            "descriptor_bytes": total_desc,
            "unique_bitmap_bytes": total_bmp,
            "total_bytes": total_desc + total_bmp,
            "shared_bitmaps_across_fonts": shared_count,
            "full_font_code_set_equal": full_equal,
            "missing_single_byte_0x20_0xdf": [hex(c) for c in range(0x20, 0xE0) if c not in base_set],
            "nec_cp932_codes": [hex(c) for c in sorted(base_set) if 0x8740 <= c <= 0x879C],
        },
        "fonts": items,
    }


def _load_ui_fonts(ImageFont):
    for path in UI_FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, 14), ImageFont.truetype(path, 11), ImageFont.truetype(path, 10)
    default = ImageFont.load_default()
    return default, default, default


def render_samples(c1: bytes, c4: bytes, out_dir: Path, dat_name: str) -> list[str]:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise SystemExit("生成样张图片需要 Pillow，请安装后再运行或加 --no-images") from exc

    fonts = datmod.read_fonts(c1, c4)
    out_dir.mkdir(parents=True, exist_ok=True)
    ui_title, ui_label, ui_small = _load_ui_fonts(ImageFont)

    f0 = fonts[0]
    nec_codes = sorted(
        c for lo_g, hi_g, _ in f0["groups"] for c in range(lo_g, hi_g + 1)
        if 0x8740 <= c <= 0x879C and (g := datmod.glyph_of(f0, c4, c)) and not g.get("empty")
    )

    def render_glyph_gray(font: dict, code: int):
        g = datmod.glyph_of(font, c4, code)
        if g is None or g.get("empty"):
            return None
        rows = datmod.glyph_raster(font, c4, code)
        if rows is None:
            return None
        bits = 4 if font["pixel_format"] == "gray4" else 2
        maxv = (1 << bits) - 1
        h, w = g["height"], g["advance"]
        img = Image.new("L", (w, h), 255)
        px = img.load()
        assert px is not None
        for y, row in enumerate(rows):
            for x, v in enumerate(row):
                # 固件点阵极性：v=0 为黑墨，v=maxv 为白底/透明
                px[x, y] = v * 255 // maxv
        return img, w, g["top"], h

    def str_to_codes(s: str) -> list[int]:
        out: list[int] = []
        for ch in s:
            if ch == " ":
                out.append(0x20)
            else:
                code = datmod.encode_sjis(ch)
                if code is not None:
                    out.append(code)
        return out

    def render_line(font: dict, codes: list[int], pad_x: int = 10, pad_y: int = 4, spacing: int = 2):
        lh = font["line_height"]
        items = []
        total_w = 0
        for code in codes:
            if code == 0x20:
                items.append(("space", lh // 3))
                total_w += lh // 3 + spacing
                continue
            res = render_glyph_gray(font, code)
            if res is None:
                continue
            gimg, w, top, h = res
            items.append(("glyph", gimg, w, top, h))
            total_w += w + spacing
        total_w = max(total_w, 40)
        canvas = Image.new("RGB", (total_w + pad_x * 2, lh + pad_y * 2), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([pad_x - 2, pad_y, pad_x + total_w, pad_y + lh - 1], outline=(230, 236, 245))
        x = pad_x
        for item in items:
            if item[0] == "space":
                x += item[1] + spacing
                continue
            _, gimg, w, top, _ = item
            canvas.paste(gimg.convert("RGB"), (x, pad_y + top))
            x += w + spacing
        return canvas

    def render_grid(title: str, subtitle: str, font: dict, codes: list[int], scale: int, cols: int, cell_pad: int = 6):
        lh = font["line_height"]
        rendered = []
        max_adv = 0
        for code in codes:
            res = render_glyph_gray(font, code)
            if res is None:
                continue
            gimg, w, top, h = res
            max_adv = max(max_adv, w)
            rendered.append((code, gimg, w, top, h))
        cell_w = max(max_adv * scale + cell_pad * 2, 54)
        label_h = 16
        cell_h = lh * scale + cell_pad * 2 + label_h
        rows_n = (len(rendered) + cols - 1) // cols
        header_h = 48
        img_w = max(cols * cell_w + 24, 520)
        img_h = header_h + rows_n * cell_h + 16
        canvas = Image.new("RGB", (img_w, img_h), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, img_w, header_h - 4], fill=(244, 246, 250))
        draw.text((12, 6), title, fill=(20, 30, 48), font=ui_title)
        draw.text((12, 26), subtitle, fill=(85, 98, 115), font=ui_small)
        for i, (code, gimg, w, top, h) in enumerate(rendered):
            r, c = divmod(i, cols)
            x0 = 12 + c * cell_w
            y0 = header_h + r * cell_h
            draw.rectangle([x0, y0, x0 + cell_w - 2, y0 + cell_h - 2], outline=(224, 229, 236))
            gx = x0 + (cell_w - 2 - w * scale) // 2
            gy = y0 + cell_pad + top * scale
            canvas.paste(gimg.resize((w * scale, h * scale), Image.Resampling.NEAREST).convert("RGB"), (gx, gy))
            lbl = f"{code:02X}" if code < 0x100 else f"{code:04X}"
            draw.text((x0 + 4, y0 + cell_h - label_h - 2), lbl, fill=(95, 108, 125), font=ui_small)
        return canvas

    written: list[str] = []

    for idx, (scale, cols) in SMALL_FONT_LAYOUT.items():
        f = fonts[idx]
        codes = [
            c for lo_g, hi_g, _ in f["groups"] for c in range(lo_g, hi_g + 1)
            if (g := datmod.glyph_of(f, c4, c)) and not g.get("empty")
        ]
        sheet = render_grid(
            f"Font {idx} — h={f['line_height']}px, {f['pixel_format']}, ALL {len(codes)} glyphs (scale {scale}x)",
            f"Complete baseline character set from {dat_name} (black ink on white)",
            f, codes, scale=scale, cols=cols,
        )
        p = out_dir / f"font-{idx}.png"
        sheet.save(p)
        written.append(str(p))

    strip_defs = [
        ("ASCII digits / letters", str_to_codes("0123456789 ABCDEFGHIJ abcdefghij")),
        ("ASCII symbols (0x5C=yen) + 0xA0 (backslash)", str_to_codes("!\"#$%&'()*+,-./:;=?@[]\\^_~") + [0xA0]),
        ("Halfwidth kana (0xA1-0xDF sample)", list(range(0xA1, 0xBB))),
        ("Hiragana / Katakana", str_to_codes("あいうえおかきくけこ アイウエオカキクケコ")),
        ("NEC/CP932 (0x8740-0x879C sample)", nec_codes[:20]),
        ("Kanji JIS1 / JIS2", str_to_codes("日中電界設定周波数受信送信 亜唖娃阿哀")),
    ]
    for idx in FULL_FONT_INDICES:
        f = fonts[idx]
        strips = [(label, render_line(f, codes)) for label, codes in strip_defs]
        max_w = max(im.size[0] for _, im in strips)
        header_h = 48
        row_gap = 20
        total_h = header_h + sum(im.size[1] + row_gap for _, im in strips) + 12
        canvas = Image.new("RGB", (max(max_w + 24, 600), total_h), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, canvas.size[0], header_h - 4], fill=(244, 246, 250))
        draw.text((12, 6), f"Font {idx} — h={f['line_height']}px, {f['pixel_format']}, 7,113 glyphs (1:1 native px)", fill=(20, 30, 48), font=ui_title)
        draw.text((12, 26), f"Representative sample strips from {dat_name} (identical 7,113 codepoint set across Font 0/3/4/6/7)", fill=(85, 98, 115), font=ui_small)
        y = header_h + 6
        for label, im in strips:
            draw.text((12, y), label, fill=(70, 82, 100), font=ui_label)
            y += 14
            canvas.paste(im, (12, y))
            y += im.size[1] + 6
        p = out_dir / f"font-{idx}.png"
        canvas.save(p)
        written.append(str(p))

    overview_rows = []
    for idx in range(9):
        f = fonts[idx]
        if idx == 1:
            sample_codes, note = str_to_codes("12:34.56"), "12 glyphs (h=14, gray4)"
        elif idx == 2:
            sample_codes, note = str_to_codes("ID-52E 145.000MHz ") + [0x817E], "96 glyphs (h=18, gray4)"
        elif idx == 5:
            sample_codes, note = str_to_codes("12:34"), "11 glyphs (h=34, gray4)"
        elif idx == 8:
            sample_codes, note = str_to_codes("NESW"), "4 glyphs (h=18, gray4)"
        else:
            sample_codes, note = str_to_codes("145.00 設定 日中電"), f"7,113 glyphs (h={f['line_height']}, {f['pixel_format']})"
        overview_rows.append((f"Font {idx}", note, render_line(f, sample_codes, pad_x=8, pad_y=4)))

    label_col_w = 225
    ov_w = label_col_w + max(im.size[0] for _, _, im in overview_rows) + 24
    ov_h = 52 + sum(max(im.size[1], 32) + 8 for _, _, im in overview_rows) + 12
    ov = Image.new("RGB", (ov_w, ov_h), (255, 255, 255))
    draw = ImageDraw.Draw(ov)
    draw.rectangle([0, 0, ov_w, 46], fill=(244, 246, 250))
    draw.text((12, 8), "ID-52E 1.27 Official Firmware — All 9 Fonts Baseline (1:1 native pixel scale)", fill=(20, 30, 48), font=ui_title)
    draw.text((12, 27), f"Source: {dat_name} (component4.bin)  |  0x4D010 font directory (9 x 24B)", fill=(85, 98, 115), font=ui_small)
    y = 54
    for name, note, im in overview_rows:
        row_h = max(im.size[1], 32)
        draw.line([12, y + row_h + 4, ov_w - 12, y + row_h + 4], fill=(235, 238, 242))
        draw.text((14, y + row_h // 2 - 12), name, fill=(20, 30, 48), font=ui_title)
        draw.text((14, y + row_h // 2 + 4), note, fill=(95, 108, 125), font=ui_small)
        ov.paste(im, (label_col_w, y + (row_h - im.size[1]) // 2))
        y += row_h + 8
    ov_path = out_dir / "overview.png"
    ov.save(ov_path)
    written.append(str(ov_path))
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dat", type=Path, default=REPO_ROOT / "52E127.dat", help="输入官方 DAT 文件路径")
    parser.add_argument("--images-dir", type=Path, help="样张 PNG 输出目录（默认 build/fonts/<底包名>）")
    parser.add_argument("--json", type=Path, default=None, help="可选：导出结构化基线 JSON")
    parser.add_argument("--no-images", action="store_true", help="仅统计并打印基线信息，不生成 PNG")
    args = parser.parse_args(argv)

    if args.images_dir is None:
        args.images_dir = BUILD / "fonts" / input_name(args.dat)
    raw = args.dat.read_bytes()
    images, _ = datmod.unpack(raw)
    c1, c4 = images[0][1], images[3][1]
    result = analyze_fonts(c1, c4)
    result["source"] = {
        "file": args.dat.name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
    }

    s = result["summary"]
    print(f"Source : {args.dat.name} ({len(raw):,} B, sha256={result['source']['sha256'][:16]}…)")
    print(f"Fonts  : {s['font_count']} 套 | 描述符 {s['descriptor_bytes']:,} B | 点阵 {s['unique_bitmap_bytes']:,} B | 合计 {s['total_bytes']:,} B | 跨字体共享 {s['shared_bitmaps_across_fonts']}")
    for f in result["fonts"]:
        clusters = ", ".join(f"{c['start']}-{c['end']}({c['glyphs']}字)" for c in f["bitmap_clusters"])
        print(f"  Font {f['index']}: h={f['line_height']:2d} {f['pixel_format']:5} non_empty={f['non_empty']:4d}/{f['slots']:5d} desc={f['descriptor_bytes']:6,} B bmp={f['bitmap_bytes']:9,} B [{clusters}]")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"JSON   : {args.json}")

    if not args.no_images:
        written = render_samples(c1, c4, args.images_dir, args.dat.name)
        print(f"Images : 已输出 {len(written)} 张样张到 {args.images_dir}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
