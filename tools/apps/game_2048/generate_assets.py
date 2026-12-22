"""PNG asset generator for 2048 (Light & Dark 4x-supersampled sprites).

Regenerates 2048 artwork:
    python3 -m tools.apps.game_2048.generate_assets

`id52 bundle` reads icons, tiles, digits, and cards from `assets/light/*.png` and `assets/dark/*.png`.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from tools.analysis.paths import ASSET_OUTPUT

GENERATED = ASSET_OUTPUT / "game_2048"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"

TILE_SIZE = 52
DIGIT_W, DIGIT_H = 11, 18
CANVAS_W, CANVAS_H = 320, 20
BRD_H_W, BRD_H_H = 220, 6
BRD_V_W, BRD_V_H = 6, 208
TITLE_W, TITLE_H = 80, 36
CARD_W, CARD_H = 76, 46
BTN_W, BTN_H = 76, 28
HINT_W, HINT_H = 76, 18
MENU_ICO_W, MENU_ICO_H = 106, 55
MENU_LBL_W, MENU_LBL_H = 106, 24

SS = 4  # 4x supersampling


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 0),
        ("/Library/Fonts/Arial Bold.ttf", 0),
        ("/System/Library/Fonts/Helvetica.ttc", 1 if bold else 0),
        ("/System/Library/Fonts/SFNS.ttf", 0),
    )
    for path, idx in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size, index=idx)
            except OSError:
                continue
    return ImageFont.load_default()


def _down(img: Image.Image, w: int, h: int) -> Image.Image:
    return img.resize((w, h), Image.Resampling.LANCZOS)


def _draw_centered(d: ImageDraw.ImageDraw, box: tuple[int, int, int, int], text: str, font, fill) -> None:
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x0, y0, x1, y1 = box
    d.text((x0 + (x1 - x0 - tw) // 2 - bbox[0], y0 + (y1 - y0 - th) // 2 - bbox[1]), text, fill=fill, font=font)


def _lerp(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _make_menu_icon(dark: bool) -> Image.Image:
    W, H = MENU_ICO_W * SS, MENU_ICO_H * SS
    bg = (0, 0, 0) if dark else (255, 255, 255)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)

    bx0, by0, bx1, by1 = 30 * SS, 5 * SS, 76 * SS, 49 * SS
    rad = 9 * SS

    sh_col = (24, 24, 28) if dark else (206, 202, 196)
    d.rounded_rectangle([bx0 + 1 * SS, by0 + 3 * SS, bx1 + 1 * SS, by1 + 3 * SS], radius=rad, fill=sh_col)
    sh_col2 = (36, 34, 38) if dark else (180, 174, 166)
    d.rounded_rectangle([bx0, by0 + 2 * SS, bx1, by1 + 2 * SS], radius=rad, fill=sh_col2)

    outer_top = (206, 188, 168) if not dark else (92, 78, 62)
    outer_bot = (162, 144, 126) if not dark else (58, 49, 39)
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle([bx0, by0, bx1, by1], radius=rad, fill=255)
    grad = Image.new("RGB", (W, H), bg)
    gd = ImageDraw.Draw(grad)
    for y in range(by0, by1 + 1):
        t = (y - by0) / max(1, by1 - by0)
        gd.line([(bx0, y), (bx1, y)], fill=_lerp(outer_top, outer_bot, t))
    im.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(im)
    rim = (224, 212, 198) if not dark else (120, 102, 82)
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=rad, outline=rim, width=SS)

    cells = [
        (0, 0, (242, 233, 223), (225, 212, 198), (110, 98, 88), "2"),
        (1, 0, (246, 184, 122), (228, 152, 84), (255, 255, 255), "0"),
        (0, 1, (248, 134, 98), (228, 96, 62), (255, 255, 255), "4"),
        (1, 1, (246, 206, 68), (222, 170, 26), (255, 255, 255), "8"),
    ]
    f = _load_font(13 * SS, bold=True)
    for cx, cy, c_top, c_bot, fg, ch in cells:
        x0 = bx0 + 4 * SS + cx * 20 * SS
        y0 = by0 + 4 * SS + cy * 19 * SS
        x1 = x0 + 18 * SS
        y1 = y0 + 17 * SS
        d.rounded_rectangle([x0, y0 + SS, x1, y1 + SS], radius=4 * SS, fill=_lerp(c_bot, (60, 45, 30), 0.35))
        tm = Image.new("L", (W, H), 0)
        ImageDraw.Draw(tm).rounded_rectangle([x0, y0, x1, y1], radius=4 * SS, fill=255)
        tg = Image.new("RGB", (W, H), c_top)
        tgd = ImageDraw.Draw(tg)
        for y in range(y0, y1 + 1):
            t = (y - y0) / max(1, y1 - y0)
            tgd.line([(x0, y), (x1, y)], fill=_lerp(c_top, c_bot, t))
        im.paste(tg, (0, 0), tm)
        d = ImageDraw.Draw(im)
        _draw_centered(d, (x0, y0 - SS // 2, x1, y1 - SS // 2), ch, f, fg)

    return _down(im, MENU_ICO_W, MENU_ICO_H)


_STOCK_FONT3_CACHE: tuple[dict, bytes] | None = None


def _load_stock_font3() -> tuple[dict, bytes] | None:
    """Load stock ID-52E font 3 from local fixtures or 52E127.dat for exact menu label matching."""
    global _STOCK_FONT3_CACHE
    if _STOCK_FONT3_CACHE is not None:
        return _STOCK_FONT3_CACHE
    from tools._id52 import dat
    from tools.analysis.paths import FIXTURES
    from tools.apps.zh_cn import ROOT

    c1 = c4 = None
    fixture_dir = FIXTURES / "127"
    if (fixture_dir / "component1.bin").exists() and (fixture_dir / "component4.bin").exists():
        c1 = (fixture_dir / "component1.bin").read_bytes()
        c4 = (fixture_dir / "component4.bin").read_bytes()
    elif (ROOT / "52E127.dat").exists():
        pairs, _ = dat.unpack(dat.read_source(ROOT / "52E127.dat"))
        imgs = dict(pairs)
        c1, c4 = imgs["component1.bin"], imgs["component4.bin"]
    if c1 is None or c4 is None:
        return None
    f3 = next(f for f in dat.read_fonts(c1, c4) if f["index"] == 3)
    _STOCK_FONT3_CACHE = (f3, c4)
    return _STOCK_FONT3_CACHE


def _make_menu_label(dark: bool) -> Image.Image:
    stock = _load_stock_font3()
    if stock is not None:
        from tools._id52 import menu_tiles

        f3, c4 = stock
        return menu_tiles.render_label_image(c4, f3, "2048", dark=dark)

    W, H = MENU_LBL_W * SS, MENU_LBL_H * SS
    bg = (0, 0, 0) if dark else (255, 255, 255)
    fg = (189, 190, 189) if dark else (41, 40, 41)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    f = _load_font(19 * SS, bold=False)
    _draw_centered(d, (0, 1 * SS, W, H - 3 * SS), "2048", f, fg)
    return _down(im, MENU_LBL_W, MENU_LBL_H)


def localized_sidebar(labels: dict[str, str], font_path: Path):
    """Render only the four translated light-theme sidebar sprites."""
    for source, height, bg, fg in (
        ("SCORE", CARD_H, (187, 173, 160), (255, 255, 255)),
        ("BEST", CARD_H, (187, 173, 160), (255, 255, 255)),
        ("MENU New", BTN_H, (143, 122, 102), (249, 246, 242)),
        ("VFO Exit", HINT_H, None, (119, 110, 101)),
    ):
        text = labels.get(source, source)
        width = CARD_W
        im = Image.new("RGB", (width * SS, height * SS), (250, 248, 239))
        d = ImageDraw.Draw(im)
        if bg:
            d.rounded_rectangle((0, 0, im.width - 1, im.height - 1), radius=6 * SS, fill=bg)
        box = (0, 3 * SS, im.width, 19 * SS) if height == CARD_H else (0, 0, im.width, im.height)
        font = ImageFont.truetype(str(font_path), 12 * SS)
        if d.textlength(text, font=font) > im.width - 4 * SS:
            raise ValueError(f"2048 sidebar label too wide: {text!r}")
        _draw_centered(d, box, text, font, fg)
        yield _down(im, width, height)


def generate_theme(dark: bool, out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    if not dark:
        canvas_bg = (250, 248, 239)
        board_bg = (187, 173, 160)
        card_bg = (187, 173, 160)
        card_lbl = (238, 228, 218)
        card_num = (255, 255, 255)
        title_fg = (119, 110, 101)
        btn_bg = (143, 122, 102)
        btn_fg = (249, 246, 242)
        hint_fg = (148, 136, 124)
        palette = [
            ((205, 193, 180), (119, 110, 101), ""),
            ((238, 228, 218), (119, 110, 101), "2"),
            ((237, 224, 200), (119, 110, 101), "4"),
            ((242, 177, 121), (249, 246, 242), "8"),
            ((245, 149, 99), (249, 246, 242), "16"),
            ((246, 124, 95), (249, 246, 242), "32"),
            ((246, 94, 59), (249, 246, 242), "64"),
            ((237, 207, 114), (249, 246, 242), "128"),
            ((237, 204, 97), (249, 246, 242), "256"),
            ((237, 200, 80), (249, 246, 242), "512"),
            ((237, 197, 63), (249, 246, 242), "1024"),
            ((237, 194, 46), (249, 246, 242), "2048"),
        ]
    else:
        canvas_bg = (31, 27, 22)
        board_bg = (44, 39, 32)
        card_bg = (53, 47, 38)
        card_lbl = (158, 147, 132)
        card_num = (255, 255, 255)
        title_fg = (224, 159, 82)
        btn_bg = (214, 138, 68)
        btn_fg = (31, 27, 22)
        hint_fg = (132, 122, 108)
        palette = [
            ((62, 56, 46), (158, 147, 132), ""),
            ((140, 111, 82), (255, 255, 255), "2"),
            ((162, 120, 74), (255, 255, 255), "4"),
            ((208, 132, 66), (255, 255, 255), "8"),
            ((218, 112, 60), (255, 255, 255), "16"),
            ((214, 88, 56), (255, 255, 255), "32"),
            ((204, 64, 42), (255, 255, 255), "64"),
            ((218, 178, 72), (31, 27, 22), "128"),
            ((224, 174, 54), (31, 27, 22), "256"),
            ((232, 168, 40), (31, 27, 22), "512"),
            ((240, 164, 28), (31, 27, 22), "1024"),
            ((246, 196, 44), (31, 27, 22), "2048"),
        ]

    count = 0

    def save(name: str, img: Image.Image) -> None:
        nonlocal count
        img.save(out_dir / name, format="PNG")
        count += 1

    # 1. 12 tiles
    TS = TILE_SIZE * SS
    pad = 3 * SS
    for idx, (fill, fg, text) in enumerate(palette):
        im = Image.new("RGB", (TS, TS), board_bg)
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([pad, pad, TS - pad - 1, TS - pad - 1], radius=6 * SS, fill=fill)
        if text:
            fsize = (22 if len(text) <= 2 else (17 if len(text) == 3 else 13)) * SS
            _draw_centered(d, (pad, pad, TS - pad, TS - pad), text, _load_font(fsize, bold=True), fg)
        save(f"tile_{idx}.png", _down(im, TILE_SIZE, TILE_SIZE))

    # 2. 10 digits
    DW, DH = DIGIT_W * SS, DIGIT_H * SS
    dfont = _load_font(15 * SS, bold=True)
    for ch in "0123456789":
        im = Image.new("RGB", (DW, DH), card_bg)
        _draw_centered(ImageDraw.Draw(im), (0, 0, DW, DH), ch, dfont, card_num)
        save(f"digit_{ch}.png", _down(im, DIGIT_W, DIGIT_H))

    # 3. Canvas & board frame strips
    save("canvas.png", Image.new("RGB", (CANVAS_W, CANVAS_H), canvas_bg))
    BW, BH = 220 * SS, 220 * SS
    full_brd = Image.new("RGB", (BW, BH), canvas_bg)
    ImageDraw.Draw(full_brd).rounded_rectangle([0, 0, BW - 1, BH - 1], radius=10 * SS, fill=board_bg)
    full_brd = _down(full_brd, 220, 220)
    save("brd_top.png", full_brd.crop((0, 0, 220, 6)))
    save("brd_bot.png", full_brd.crop((0, 214, 220, 220)))
    save("brd_left.png", full_brd.crop((0, 6, 6, 214)))
    save("brd_right.png", full_brd.crop((214, 6, 220, 214)))

    # 4. Title, SCORE/BEST cards, MENU New pill, VFO Exit hint
    im = Image.new("RGB", (TITLE_W * SS, TITLE_H * SS), canvas_bg)
    _draw_centered(ImageDraw.Draw(im), (0, 0, TITLE_W * SS, TITLE_H * SS), "2048", _load_font(27 * SS, bold=True), title_fg)
    save("title.png", _down(im, TITLE_W, TITLE_H))

    for fname, label in (("score_card.png", "SCORE"), ("best_card.png", "BEST")):
        im = Image.new("RGB", (CARD_W * SS, CARD_H * SS), canvas_bg)
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([0, 0, CARD_W * SS - 1, CARD_H * SS - 1], radius=6 * SS, fill=card_bg)
        _draw_centered(d, (0, 3 * SS, CARD_W * SS, 19 * SS), label, _load_font(10 * SS, bold=True), card_lbl)
        save(fname, _down(im, CARD_W, CARD_H))

    im = Image.new("RGB", (BTN_W * SS, BTN_H * SS), canvas_bg)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, BTN_W * SS - 1, BTN_H * SS - 1], radius=6 * SS, fill=btn_bg)
    _draw_centered(d, (0, 0, BTN_W * SS, BTN_H * SS), "MENU New", _load_font(10 * SS, bold=True), btn_fg)
    save("new_btn.png", _down(im, BTN_W, BTN_H))

    im = Image.new("RGB", (HINT_W * SS, HINT_H * SS), canvas_bg)
    _draw_centered(ImageDraw.Draw(im), (0, 0, HINT_W * SS, HINT_H * SS), "VFO Exit", _load_font(10 * SS, bold=True), hint_fg)
    save("exit_hint.png", _down(im, HINT_W, HINT_H))

    # 5. Main MENU icon & label (selection border is drawn at runtime)
    save("menu_icon_norm.png", _make_menu_icon(dark))
    save("menu_label_norm.png", _make_menu_label(dark))
    for obsolete in ("menu_icon_sel.png", "menu_label_sel.png"):
        (out_dir / obsolete).unlink(missing_ok=True)
    return count


def generate_dark_menu_only(out_dir: Path) -> int:
    """Generate only the 2 Dark-theme Main MENU icon/label PNGs (in-game UI is Light-only)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "menu_icon_norm.png": _make_menu_icon(True),
        "menu_label_norm.png": _make_menu_label(True),
    }
    for fname, img in files.items():
        img.save(out_dir / fname, format="PNG")
    for old in out_dir.glob("*.png"):
        if old.name not in files:
            old.unlink()
    return len(files)


def generate_all(assets_dir: Path = GENERATED) -> None:
    n_light = generate_theme(False, assets_dir / "light")
    n_dark = generate_dark_menu_only(assets_dir / "dark")
    print(f"Generated {n_light} light + {n_dark} dark-menu PNG sprites -> {assets_dir}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=GENERATED, help="Asset directory (default: %(default)s)")
    generate_all(parser.parse_args().out)
