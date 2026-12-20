"""1.27 RGB565 图像表、主题引用与人工核对的图中文字。"""

import hashlib
import struct
from pathlib import Path

from . import dat
from .preview import IMG_TABLE_HIGH, IMG_TABLE_LOW, UI_ROLE_TABLE

STOCK_HASH = "ab2e0c1535faffc23d36bc49a85c07a7a96ad037ead93fbffe2b9fb5f754ff94"
MENU_JP = ("ボイス送信", "音声メモ", "FMラジオ", "メモリー管理", "受信履歴",
           "DVゲートウェイ", "GPS", "SET", "画像伝送", "スコープ")
MENU_EN = ("VOICE", "RECORD", "FM RADIO", "MEMORY", "CD",
           "DV GW", "GPS", "SET", "PICTURE", "SCOPE")


def markings():
    marks = {
        40: "G", 41: "?", 50: "HAM", 52: "SPD", 94: "D", 95: "G", 109: "PC",
        114: "SS", 115: "ATV", 116: "WX", 121: "DF", 123: "WX", 192: "MR",
        249: "A", 257: "N E S W", 406: "MR", 407: "MR", 412: "CH",
        433: "F", 434: "S", 437: "SD", 438: "SD", 441: "USB COM",
        442: "VFO", 443: "VFO", 459: "VOX", 460: "WX", 461: "WX",
    }
    for start, labels in (
        (57, "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
        (147, "CALL CALL 144 144 430 430 GW GPS ITEM OBJ WX".split()),
        (166, "CALL 144 430".split()), (195, "DR DR FROM FROM".split()),
        (199, ["TO"] * 50), (262, "QUICK PTT ENT MAIN A B AP TM MAIN A B TM".split()),
        (388, ["N"] * 16), (414, "ICOM ID-52 ID-52E ID-52A ID-52E-T".split()),
    ):
        marks.update(enumerate(labels, start))
    for i, label in {277: "123456789*0#", 280: "CS", 281: "DV", 283: "LOG",
                     288: "SD", 290: "etc.", 294: "ICOM", 295: "ICOM"}.items():
        marks[i] = marks[i + 26] = label
    return marks


def inventory(main, data):
    if hashlib.sha256(data).hexdigest() != STOCK_HASH:
        raise ValueError("component4 与已审校的 ID-52E 1.27 位图基线不符")
    rows = []
    for i in range(842):
        table = (IMG_TABLE_LOW if i < 38 else IMG_TABLE_HIGH) + 8 * i
        w, h, ptr = struct.unpack_from(">HHI", data, table)
        rows.append(dict(id=i, table_offset=hex(table), offset=hex(ptr - dat.RESOURCE_BASE),
                         width=w, height=h, light_roles=[], dark_roles=[], kind="graphic"))
    light, dark = (struct.unpack_from(">444I", main, pos) for pos in (UI_ROLE_TABLE, 0x42818))
    marks = markings()
    for role, (a, b) in enumerate(zip(light, dark)):
        if not (0 <= a < len(rows) and 0 <= b < len(rows)):
            raise ValueError(
                f"component1 图像角色表偏移与 ID-52E 1.27 基线不符（role={role}, light={a}, dark={b}）"
            )
        rows[a]["light_roles"].append(role)
        rows[b]["dark_roles"].append(role)
        if a in marks:
            for i in (a, b):
                rows[i].update(kind="mark", text=marks[a])
        if a in (111, 159, 160):
            for i in (a, b):
                rows[i].update(kind="unresolved", text=None)
    if any(not (r["light_roles"] or r["dark_roles"]) for r in rows):
        raise ValueError("图像角色表未覆盖全部位图")
    groups = {}

    def variants(first, selected):
        ids = [first, first + 10] if selected else [first]
        return ids + [dark[light.index(i)] for i in ids]

    def add(j, e, jp, en, layout):
        ids = variants(j, layout == "menu")
        en_ids = variants(e, layout == "menu")
        groups[str(j)] = dict(jp=jp, en=en, ids=ids, en_ids=en_ids, layout=layout)
        for images, label, lang in ((ids, jp, "jp"), (en_ids, en, "en")):
            for i in images:
                rows[i].update(kind="label", group=str(j), language=lang, text=label)

    for n, (jp, en) in enumerate(zip(MENU_JP, MENU_EN)):
        add(347 + n, 327 + n, jp, en, "menu")
    add(410, 409, "書き込み先", "DESTINATION", "destination")
    add(440, 439, "FMラジオ", "FM RADIO", "radio")
    return rows, groups


def rgb_image(data, offset, w, h):
    from PIL import Image

    pixels = struct.unpack_from(f">{w*h}H", data, offset)
    image = Image.new("RGB", (w, h))
    image.putdata([((v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63,
                    (v & 31) * 255 // 31) for v in pixels])
    return image


def changed_ids(original, patched, catalog, labels):
    allowed = {i for key in labels for i in catalog["bitmap_texts"][key]["ids"]}
    changed = []
    for row in catalog["bitmaps"]:
        start = int(row["offset"], 16)
        end = start + 2 * row["width"] * row["height"]
        if original[start:end] != patched[start:end]:
            if row["id"] not in allowed:
                raise ValueError(f"意外改动位图 {row['id']}")
            changed.append(row["id"])
    return changed


def atlas(data, rows, out: Path):
    from PIL import Image, ImageDraw

    out.mkdir(exist_ok=True, parents=True)
    for start, end in ((0, 219), (219, 462), (462, 663), (663, 842)):
        sheet = Image.new("RGB", (1050, 2400), "#8795a5")
        draw = ImageDraw.Draw(sheet)
        x = y = height = 0
        for row in rows[start:end]:
            w, h = row["width"], row["height"]
            if x + max(w, 23) + 5 > sheet.width:
                x, y, height = 0, y + height + 17, 0
            image = rgb_image(data, int(row["offset"], 16), w, h)
            draw.text((x, y), str(row["id"]), fill="black")
            sheet.paste(image, (x, y + 12))
            x += max(w, 23) + 5
            height = max(height, h)
        sheet.crop((0, 0, sheet.width, y + height + 16)).save(out / f"{start}.png")


def export_review(original, patched, catalog, changed, out: Path):
    """按相同 ID 输出两套原尺寸 PNG、总览及离线逐图对照。"""
    from html import escape

    from PIL import Image, ImageDraw

    rows = catalog["bitmaps"]
    for name, data in (("before", original), ("after", patched)):
        atlas(data, rows, out / name)
        (out / name / "images").mkdir(exist_ok=True)

    page = ["""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>component4 位图核验</title>
<style>
body{font:16px system-ui;margin:auto;max-width:1100px;background:#f5f7fa;color:#16263b}
header{position:sticky;top:0;background:#f5f7fa;padding:12px 0}
section,nav{display:grid;grid-template-columns:22% 39% 39%;align-items:center;text-align:center}
section{border-bottom:1px solid #ced6e1;background:#8795a5;padding:8px 0}
section.changed{background:#bde5d9}section[hidden]{display:none}
img{margin:auto;image-rendering:pixelated;max-width:100%}
nav{margin-top:12px;font-weight:bold}input{margin:0 10px}
</style><header><strong>component4 位图核验</strong>
<input id="query" type="search" placeholder="搜索 ID 或原文">
<label><input type="checkbox" id="only">只看改动</label>
<label><input type="checkbox" id="zoom">放大两倍</label>
<span id="count"></span><nav><div>图像 ID · 原尺寸</div><div>原厂</div><div>汉化后</div></nav></header>"""]
    changed = set(changed)
    width = max((r["width"] for r in rows if r["id"] in changed), default=150)
    height = sum(r["height"] + 6 for r in rows if r["id"] in changed)
    sheet = Image.new("RGB", (2 * width + 66, height + 24), "#8795a5")
    draw = ImageDraw.Draw(sheet)
    for x, title in ((6, "ID"), (50, "Before"), (58 + width, "After")):
        draw.text((x, 4), title, fill="black")
    y = 24
    for row in rows:
        i, w, h = row["id"], row["width"], row["height"]
        label = escape(row.get("text") or "")
        status = "changed" if i in changed else "same"
        page.append(f'<section class="{status}"><div>#{i} · {w}×{h}<br>{label}</div>')
        for column, (name, data) in enumerate((("before", original), ("after", patched))):
            image = rgb_image(data, int(row["offset"], 16), w, h)
            path = f"{name}/images/{i:03}.png"
            image.save(out / path)
            page.append(f'<img loading="lazy" width="{w}" src="{path}" alt="{name} {i}">')
            if i in changed:
                sheet.paste(image, (50 + column * (width + 8), y))
        if i in changed:
            draw.text((6, y), str(i), fill="black")
            y += h + 6
        page.append("</section>")
    sheet.save(out / "changes.png")
    page.append("""<script>
const rows = document.querySelectorAll('section');
const [query, only, zoom] = document.querySelectorAll('input');
function filter() {
  let n = 0;
  for (const row of rows) {
    row.hidden = (only.checked && !row.classList.contains('changed')) ||
      !row.firstChild.textContent.toLowerCase().includes(query.value.trim().toLowerCase());
    if (!row.hidden) n++;
  }
  document.getElementById('count').textContent = n + ' / ' + rows.length;
}
query.oninput = only.onchange = filter;
zoom.onchange = () => {
  for (const img of document.images) img.style.width = img.getAttribute('width') * (zoom.checked ? 2 : 1) + 'px';
};
filter();
</script></html>""")
    (out / "index.html").write_text("\n".join(page), encoding="utf-8")
