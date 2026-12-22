"""Main MENU icon & label sprite generator for SD App Loader (Light & Dark themes)."""

from __future__ import annotations

from pathlib import Path
from struct import pack

from PIL import Image, ImageDraw, ImageFont

from tools.apps import app_hub as hub
from tools.apps.screensaver.extract_assets import image_to_rgb565_be

MENU_ICO_W, MENU_ICO_H = 106, 55
MENU_LBL_W, MENU_LBL_H = 106, 24
MENU_SEL_BLUE_LIGHT = 0x131A  # RGB(18, 98, 212) -> RGB565
MENU_SEL_BLUE_DARK = 0x241E   # RGB(36, 130, 246) -> RGB565

IDX_ICO_LIGHT = 0
IDX_LBL_LIGHT = 1
IDX_ICO_DARK = 2
IDX_LBL_DARK = 3
IDX_LBL_LIGHT_ZH = 4
IDX_LBL_DARK_ZH = 5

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


def _lerp(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _draw_centered(d: ImageDraw.ImageDraw, box: tuple[int, int, int, int], text: str, font, fill) -> None:
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x0, y0, x1, y1 = box
    d.text((x0 + (x1 - x0 - tw) // 2 - bbox[0], y0 + (y1 - y0 - th) // 2 - bbox[1]), text, fill=fill, font=font)


def _sd_polygon(x0: int, y0: int, x1: int, y1: int) -> list[tuple[int, int]]:
    """Return a clean microSD card silhouette polygon (notched right edge)."""
    w = x1 - x0
    h = y1 - y0
    chamfer = int(w * 0.22)
    notch_y0 = y0 + int(h * 0.28)
    notch_y1 = y0 + int(h * 0.42)
    notch_in = int(w * 0.10)
    return [
        (x0, y0),
        (x1 - chamfer, y0),
        (x1, y0 + chamfer),
        (x1, notch_y0),
        (x1 - notch_in, notch_y0 + int(h * 0.04)),
        (x1 - notch_in, notch_y1),
        (x1, notch_y1 + int(h * 0.04)),
        (x1, y1),
        (x0, y1),
    ]


def make_menu_icon(dark: bool) -> Image.Image:
    """Render a 106x55 microSD 'APP' Main MENU icon for Light or Dark theme."""
    W, H = MENU_ICO_W * SS, MENU_ICO_H * SS
    bg = (0, 0, 0) if dark else (255, 255, 255)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)

    x0, y0, x1, y1 = 34 * SS, 5 * SS, 72 * SS, 49 * SS
    poly = _sd_polygon(x0, y0, x1, y1)

    # Subtle drop shadow
    sh_col = (24, 28, 36) if dark else (196, 204, 214)
    sh_poly = [(px + SS, py + 2 * SS) for px, py in poly]
    d.polygon(sh_poly, fill=sh_col)

    # Vertical gradient fill clipped to SD silhouette
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(poly, fill=255)
    top_col = (56, 134, 228) if not dark else (48, 122, 216)
    bot_col = (26, 82, 174) if not dark else (22, 66, 148)
    grad = Image.new("RGB", (W, H), bg)
    gd = ImageDraw.Draw(grad)
    for y in range(y0, y1 + 1):
        t = (y - y0) / max(1, y1 - y0)
        gd.line([(x0, y), (x1, y)], fill=_lerp(top_col, bot_col, t))
    im.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(im)

    # Crisp rim outline
    rim = (112, 172, 244) if not dark else (86, 152, 232)
    d.line(poly + [poly[0]], fill=rim, width=SS)

    # Gold contact pins along top of microSD card
    pin_top = y0 + 3 * SS
    pin_bot = y0 + 11 * SS
    pin_col = (246, 206, 82)
    pin_hi = (255, 230, 140)
    for i in range(5):
        px0 = x0 + (4 + i * 5) * SS
        px1 = px0 + 3 * SS
        d.rounded_rectangle([px0, pin_top, px1, pin_bot], radius=SS, fill=pin_col)
        d.line([(px0 + SS // 2, pin_top + SS // 2), (px1 - SS // 2, pin_top + SS // 2)], fill=pin_hi, width=max(1, SS // 2))

    # Inner badge pill with "APP"
    bx0, by0, bx1, by1 = x0 + 4 * SS, y0 + 19 * SS, x1 - 4 * SS, y1 - 6 * SS
    badge_bg = (18, 56, 124) if not dark else (14, 44, 102)
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=4 * SS, fill=badge_bg)
    f = _load_font(12 * SS, bold=True)
    _draw_centered(d, (bx0, by0 - SS // 2, bx1, by1 - SS // 2), "APP", f, (255, 255, 255))

    return im.resize((MENU_ICO_W, MENU_ICO_H), Image.Resampling.LANCZOS)


def make_menu_label(dark: bool, text: str = "SD Apps", font_path: Path | None = None) -> Image.Image:
    """Render a 106x24 Main MENU label for Light or Dark theme."""
    W, H = MENU_LBL_W * SS, MENU_LBL_H * SS
    bg = (0, 0, 0) if dark else (255, 255, 255)
    fg = (242, 242, 242) if dark else (30, 30, 30)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    if font_path is not None and font_path.exists():
        f = ImageFont.truetype(str(font_path), 16 * SS)
    else:
        f = _load_font(16 * SS, bold=True)
    _draw_centered(d, (0, 0, W, H - 2 * SS), text, f, fg)
    return im.resize((MENU_LBL_W, MENU_LBL_H), Image.Resampling.LANCZOS)


def build_menu_sprites(*, localized: bool = False) -> bytes:
    """Build PackBits16 indexed NOR payload for SD App Loader Main MENU icon & label."""
    raw_sprites = [
        image_to_rgb565_be(make_menu_icon(False)),
        image_to_rgb565_be(make_menu_label(False, "SD Apps")),
        image_to_rgb565_be(make_menu_icon(True)),
        image_to_rgb565_be(make_menu_label(True, "SD Apps")),
    ]
    if localized:
        font_path = hub.zh_build.ROOT / "assets/fonts/NotoSansSC-Regular.otf"
        raw_sprites.extend([
            image_to_rgb565_be(make_menu_label(False, "SD应用", font_path=font_path)),
            image_to_rgb565_be(make_menu_label(True, "SD应用", font_path=font_path)),
        ])
    header_size = len(raw_sprites) * 4
    offsets: list[int] = []
    payload = bytearray()
    for raw in raw_sprites:
        offsets.append(header_size + len(payload))
        payload.extend(hub.packbits16_encode(raw))
    return b"".join(pack(">I", off) for off in offsets) + bytes(payload)
