"""Build an experimental ID-52E 1.27 ROM with a polished native RX71M 2048 game.

Adds a selectable, dual-theme (Light & Dark) "2048" icon to Page 2 of the
Main MENU (3x3 grid, slot 1) and a 2048.io-inspired 320x280 UI with unified
rounded board, SCORE & BEST cards, and 4x-supersampled RGB565 sprites.
"""

from __future__ import annotations

from pathlib import Path
from struct import pack, pack_into

from PIL import Image, ImageDraw, ImageFont

from tools._id52 import dat
from tools.apps import app_hub as hub
from tools.apps import screensaver as ss
from tools.analysis.paths import PROBES
from tools.apps.screensaver import BASE, Code, branch, mov

# App identity & migrated four-tier layout:
#   - component1.bin : RX code in Code Pool (0x1AC000, ~1.64 KiB) + small tables in HUB_DATA_OFF (0x1AA800)
#   - component4.bin : Dual-theme RGB565 sprites in NOR Resource Pool (0x05DC0000+, 304,352 B with NorResHeader)
#   - Heap RAM Zone 2: 36 B static state at 0x5F540..0x5F564 (stock heap pushed to 0x67D40 past 32 KiB scratchpad)
APP_ID = 3
APP_VER = 0x00020000        # v2.0.0 (NOR-migrated dual-theme)
RES_VER = 2

GAME_CODE = hub.CODE_POOL_START        # 0x1AC000 (code only, ~1.64 KiB)
GAME_CODE_RESERVE = 0x800              # 2 KiB reserved slot in component1 Code Pool
DIR_TABLE_OFF = hub.HUB_DATA_OFF + 0x00    # 16 B: 4 direction descriptors
MENU0_ITEMS_OFF = hub.HUB_DATA_OFF + 0x20  # 33 B: 11 x 3-byte Main MENU entries

# Heap state in Zone 2 (Per-App Static State Pool: 0x5F540..0x5FD3F):
GSTATE = hub.RAM_STATE_START           # 0x5F540
BOARD = GSTATE + 0          # 16 bytes: exponents 0..11 (0=empty, 1=2, ..., 11=2048)
SCORE = GSTATE + 16         # u32 big-endian
ACTIVE = GSTATE + 20        # u8: 1 while playing 2048
DRAWN_SEQ = GSTATE + 21     # u8: last rendered sequence number
SEQ = GSTATE + 22           # u8: incremented on every board change
LAST_ACTIVE = GSTATE + 23   # u8: tracks 1->0 exit for full-screen radio restore
RNG = GSTATE + 24           # u32 big-endian LCG state
PREV_KEYS = GSTATE + 28     # 4 bytes: previous scan rows 0x4BE1F..0x4BE22
BEST = GSTATE + 32          # u32 big-endian session best score
GSTATE_SIZE = 36

THEME_ADDR = ss.THEME       # u8: 0 = Light (White bg), 1 = Dark (Black bg)

# Per-theme sprite geometry & relative offsets (identical layout for Light & Dark)
TILE_SIZE = 52
TILE_BYTES = TILE_SIZE * TILE_SIZE * 2           # 5,408 B per tile (46x46 inner + 3px margin)
NUM_TILES = 12                                   # empty, 2, 4, ..., 2048
DIGIT_W, DIGIT_H = 11, 18
DIGIT_BYTES = DIGIT_W * DIGIT_H * 2              # 396 B per digit
CANVAS_W, CANVAS_H = 320, 20
CANVAS_BYTES = CANVAS_W * CANVAS_H * 2           # 12,800 B (tiled 14x -> 320x280)
BRD_H_W, BRD_H_H = 220, 6
BRD_H_BYTES = BRD_H_W * BRD_H_H * 2              # 2,640 B (top & bottom frame strips)
BRD_V_W, BRD_V_H = 6, 208
BRD_V_BYTES = BRD_V_W * BRD_V_H * 2              # 2,496 B (left & right frame strips)
TITLE_W, TITLE_H = 80, 36
TITLE_BYTES = TITLE_W * TITLE_H * 2              # 5,760 B
CARD_W, CARD_H = 76, 46
CARD_BYTES = CARD_W * CARD_H * 2                 # 6,992 B (SCORE & BEST cards)
BTN_W, BTN_H = 76, 28
BTN_BYTES = BTN_W * BTN_H * 2                    # 4,256 B ("ENT New" pill)
HINT_W, HINT_H = 76, 18
HINT_BYTES = HINT_W * HINT_H * 2                 # 2,736 B ("MENU Exit" hint)
MENU_ICO_W, MENU_ICO_H = 106, 55
MENU_ICO_BYTES = MENU_ICO_W * MENU_ICO_H * 2     # 11,660 B
MENU_LBL_W, MENU_LBL_H = 106, 24
MENU_LBL_BYTES = MENU_LBL_W * MENU_LBL_H * 2     # 5,088 B

TH_TILES = 0
TH_DIGITS = TH_TILES + NUM_TILES * TILE_BYTES
TH_CANVAS = TH_DIGITS + 10 * DIGIT_BYTES
TH_BRD_TOP = TH_CANVAS + CANVAS_BYTES
TH_BRD_BOT = TH_BRD_TOP + BRD_H_BYTES
TH_BRD_L = TH_BRD_BOT + BRD_H_BYTES
TH_BRD_R = TH_BRD_L + BRD_V_BYTES
TH_TITLE = TH_BRD_R + BRD_V_BYTES
TH_SCORE_CARD = TH_TITLE + TITLE_BYTES
TH_BEST_CARD = TH_SCORE_CARD + CARD_BYTES
TH_NEW_BTN = TH_BEST_CARD + CARD_BYTES
TH_EXIT_HINT = TH_NEW_BTN + BTN_BYTES
TH_MENU_ICO_NORM = TH_EXIT_HINT + HINT_BYTES
TH_MENU_ICO_SEL = TH_MENU_ICO_NORM + MENU_ICO_BYTES
TH_MENU_LBL_NORM = TH_MENU_ICO_SEL + MENU_ICO_BYTES
TH_MENU_LBL_SEL = TH_MENU_LBL_NORM + MENU_LBL_BYTES
THEME_STRIDE = TH_MENU_LBL_SEL + MENU_LBL_BYTES  # 152,160 B (0x25260)

OUT = PROBES / "127/game2048"

SS = 4  # 4x supersampling for crisp anti-aliased icons, curves, and typography


def rgb888_to_rgb565_be(img: Image.Image) -> bytes:
    """Convert an RGB PIL image to big-endian RGB565 bytes."""
    rgb = img.convert("RGB")
    pixels = rgb.tobytes()
    out = bytearray(rgb.width * rgb.height * 2)
    j = 0
    for i in range(0, len(pixels), 3):
        r, g, b = pixels[i], pixels[i + 1], pixels[i + 2]
        v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        out[j] = v >> 8
        out[j + 1] = v & 0xFF
        j += 2
    return bytes(out)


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
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c1, c2))


def _make_menu_icon(dark: bool, selected: bool) -> Image.Image:
    """Render a 4x-supersampled 106x55 Main MENU icon with 3D bevel & shadow."""
    W, H = MENU_ICO_W * SS, MENU_ICO_H * SS
    bg = (0, 0, 0) if dark else (255, 255, 255)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)

    if selected:
        blue = (36, 130, 246) if dark else (18, 98, 212)
        d.rounded_rectangle([1 * SS, 1 * SS, (MENU_ICO_W - 2) * SS, (MENU_ICO_H + 14) * SS], radius=8 * SS, outline=blue, width=4 * SS)

    # Rounded square app badge centered in 106x55 (46x44 px)
    bx0, by0, bx1, by1 = 30 * SS, 5 * SS, 76 * SS, 49 * SS
    rad = 9 * SS

    # Soft drop shadow
    sh_col = (24, 24, 28) if dark else (206, 202, 196)
    d.rounded_rectangle([bx0 + 1 * SS, by0 + 3 * SS, bx1 + 1 * SS, by1 + 3 * SS], radius=rad, fill=sh_col)
    sh_col2 = (36, 34, 38) if dark else (180, 174, 166)
    d.rounded_rectangle([bx0, by0 + 2 * SS, bx1, by1 + 2 * SS], radius=rad, fill=sh_col2)

    # Warm board bezel with vertical gradient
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
    # Subtle rim highlight
    rim = (224, 212, 198) if not dark else (120, 102, 82)
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=rad, outline=rim, width=SS)

    # 2x2 glossy mini-tiles ("2","0","4","8") inside the badge
    cells = [
        (0, 0, (242, 233, 223), (225, 212, 198), (110, 98, 88), "2"),
        (1, 0, (246, 184, 122), (228, 152, 84),  (255, 255, 255), "0"),
        (0, 1, (248, 134, 98),  (228, 96, 62),   (255, 255, 255), "4"),
        (1, 1, (246, 206, 68),  (222, 170, 26),  (255, 255, 255), "8"),
    ]
    f = _load_font(13 * SS, bold=True)
    for cx, cy, c_top, c_bot, fg, ch in cells:
        x0 = bx0 + 4 * SS + cx * 20 * SS
        y0 = by0 + 4 * SS + cy * 19 * SS
        x1 = x0 + 18 * SS
        y1 = y0 + 17 * SS
        # Subtle tile bottom bevel
        d.rounded_rectangle([x0, y0 + SS, x1, y1 + SS], radius=4 * SS, fill=_lerp(c_bot, (60, 45, 30), 0.35))
        # Tile body gradient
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


def _make_menu_label(dark: bool, selected: bool) -> Image.Image:
    """Render a 4x-supersampled 106x24 Main MENU label ('2048')."""
    W, H = MENU_LBL_W * SS, MENU_LBL_H * SS
    bg = (0, 0, 0) if dark else (255, 255, 255)
    fg = (242, 242, 242) if dark else (30, 30, 30)
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    if selected:
        blue = (36, 130, 246) if dark else (18, 98, 212)
        d.rounded_rectangle([1 * SS, -14 * SS, (MENU_LBL_W - 2) * SS, (MENU_LBL_H - 2) * SS], radius=8 * SS, outline=blue, width=4 * SS)
    f = _load_font(17 * SS, bold=True)
    _draw_centered(d, (0, 0, W, H - 2 * SS), "2048", f, fg)
    return _down(im, MENU_LBL_W, MENU_LBL_H)


def _build_theme_sprites(dark: bool) -> bytes:
    """Render all sprites for one theme (Light or Dark) at 4x supersampling."""
    if not dark:
        # Light theme (inspired by 2048.io Light screenshot)
        canvas_bg = (250, 248, 239)       # #FAF8EF warm cream
        board_bg = (187, 173, 160)        # #BBADA0 warm taupe
        card_bg = (187, 173, 160)         # #BBADA0 SCORE / BEST card
        card_lbl = (238, 228, 218)        # #EEE4DA caption
        card_num = (255, 255, 255)
        title_fg = (119, 110, 101)        # #776E65 bold "2048"
        btn_bg = (143, 122, 102)          # #8F7A66 "New Game" button
        btn_fg = (249, 246, 242)
        hint_fg = (148, 136, 124)
        palette = [
            ((205, 193, 180), (119, 110, 101), ""),       # 0: empty
            ((238, 228, 218), (119, 110, 101), "2"),      # 1
            ((237, 224, 200), (119, 110, 101), "4"),      # 2
            ((242, 177, 121), (249, 246, 242), "8"),      # 3
            ((245, 149, 99),  (249, 246, 242), "16"),     # 4
            ((246, 124, 95),  (249, 246, 242), "32"),     # 5
            ((246, 94, 59),   (249, 246, 242), "64"),     # 6
            ((237, 207, 114), (249, 246, 242), "128"),    # 7
            ((237, 204, 97),  (249, 246, 242), "256"),    # 8
            ((237, 200, 80),  (249, 246, 242), "512"),    # 9
            ((237, 197, 63),  (249, 246, 242), "1024"),   # 10
            ((237, 194, 46),  (249, 246, 242), "2048"),   # 11
        ]
    else:
        # Dark theme (inspired by 2048.io Dark screenshot)
        canvas_bg = (31, 27, 22)          # #1F1B16 deep espresso
        board_bg = (44, 39, 32)           # #2C2720 dark umber board
        card_bg = (53, 47, 38)            # #352F26 SCORE / BEST card
        card_lbl = (158, 147, 132)        # #9E9384 muted warm gray
        card_num = (255, 255, 255)
        title_fg = (224, 159, 82)         # #E09F52 warm gold "2048"
        btn_bg = (214, 138, 68)           # #D68A44 amber "New Game" pill
        btn_fg = (31, 27, 22)             # dark text on amber pill
        hint_fg = (132, 122, 108)
        palette = [
            ((62, 56, 46),    (158, 147, 132), ""),       # 0: empty (#3E382E)
            ((140, 111, 82),  (255, 255, 255), "2"),      # 1: warm mocha (#8C6F52)
            ((162, 120, 74),  (255, 255, 255), "4"),      # 2: roasted caramel
            ((208, 132, 66),  (255, 255, 255), "8"),      # 3: warm amber
            ((218, 112, 60),  (255, 255, 255), "16"),     # 4: burnt orange
            ((214, 88, 56),   (255, 255, 255), "32"),     # 5: terracotta
            ((204, 64, 42),   (255, 255, 255), "64"),     # 6: crimson rust
            ((218, 178, 72),  (31, 27, 22),    "128"),    # 7: soft gold
            ((224, 174, 54),  (31, 27, 22),    "256"),    # 8: honey gold
            ((232, 168, 40),  (31, 27, 22),    "512"),    # 9: bright amber
            ((240, 164, 28),  (31, 27, 22),    "1024"),   # 10: rich gold
            ((246, 196, 44),  (31, 27, 22),    "2048"),   # 11: crown gold
        ]

    buf = bytearray()

    # 1. 12 seamless 52x52 tiles (46x46 rounded tile centered with 3px board_bg margin)
    TS = TILE_SIZE * SS
    pad = 3 * SS
    for fill, fg, text in palette:
        im = Image.new("RGB", (TS, TS), board_bg)
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([pad, pad, TS - pad - 1, TS - pad - 1], radius=6 * SS, fill=fill)
        if text:
            fsize = (22 if len(text) <= 2 else (17 if len(text) == 3 else 13)) * SS
            font = _load_font(fsize, bold=True)
            _draw_centered(d, (pad, pad, TS - pad, TS - pad), text, font, fg)
        buf.extend(rgb888_to_rgb565_be(_down(im, TILE_SIZE, TILE_SIZE)))

    # 2. 10 crisp score digits (11x18) drawn on card_bg (no separate boxes per digit!)
    DW, DH = DIGIT_W * SS, DIGIT_H * SS
    dfont = _load_font(15 * SS, bold=True)
    for ch in "0123456789":
        im = Image.new("RGB", (DW, DH), card_bg)
        d = ImageDraw.Draw(im)
        _draw_centered(d, (0, 0, DW, DH), ch, dfont, card_num)
        buf.extend(rgb888_to_rgb565_be(_down(im, DIGIT_W, DIGIT_H)))

    # 3. Canvas fill strip (320x20)
    buf.extend(rgb888_to_rgb565_be(Image.new("RGB", (CANVAS_W, CANVAS_H), canvas_bg)))

    # 4. Unified 220x220 rounded board outer frame strips (top, bottom, left, right)
    # Render full 220x220 rounded rect at 4x and slice the 4 strips for seamless corners!
    BW, BH = 220 * SS, 220 * SS
    full_brd = Image.new("RGB", (BW, BH), canvas_bg)
    ImageDraw.Draw(full_brd).rounded_rectangle([0, 0, BW - 1, BH - 1], radius=10 * SS, fill=board_bg)
    full_brd = _down(full_brd, 220, 220)
    buf.extend(rgb888_to_rgb565_be(full_brd.crop((0, 0, 220, 6))))          # TH_BRD_TOP
    buf.extend(rgb888_to_rgb565_be(full_brd.crop((0, 214, 220, 220))))      # TH_BRD_BOT
    buf.extend(rgb888_to_rgb565_be(full_brd.crop((0, 6, 6, 214))))          # TH_BRD_L
    buf.extend(rgb888_to_rgb565_be(full_brd.crop((214, 6, 220, 214))))      # TH_BRD_R

    # 5. Bold "2048" title (80x36)
    im = Image.new("RGB", (TITLE_W * SS, TITLE_H * SS), canvas_bg)
    d = ImageDraw.Draw(im)
    _draw_centered(d, (0, 0, TITLE_W * SS, TITLE_H * SS), "2048", _load_font(27 * SS, bold=True), title_fg)
    buf.extend(rgb888_to_rgb565_be(_down(im, TITLE_W, TITLE_H)))

    # 6. Rounded "SCORE" and "BEST" cards (76x46)
    for label in ("SCORE", "BEST"):
        im = Image.new("RGB", (CARD_W * SS, CARD_H * SS), canvas_bg)
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([0, 0, CARD_W * SS - 1, CARD_H * SS - 1], radius=6 * SS, fill=card_bg)
        _draw_centered(d, (0, 3 * SS, CARD_W * SS, 19 * SS), label, _load_font(10 * SS, bold=True), card_lbl)
        buf.extend(rgb888_to_rgb565_be(_down(im, CARD_W, CARD_H)))

    # 7. Rounded "ENT New" button pill (76x28)
    im = Image.new("RGB", (BTN_W * SS, BTN_H * SS), canvas_bg)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, BTN_W * SS - 1, BTN_H * SS - 1], radius=6 * SS, fill=btn_bg)
    _draw_centered(d, (0, 0, BTN_W * SS, BTN_H * SS), "ENT  New", _load_font(11 * SS, bold=True), btn_fg)
    buf.extend(rgb888_to_rgb565_be(_down(im, BTN_W, BTN_H)))

    # 8. Subtle "MENU Exit" hint (76x18)
    im = Image.new("RGB", (HINT_W * SS, HINT_H * SS), canvas_bg)
    d = ImageDraw.Draw(im)
    _draw_centered(d, (0, 0, HINT_W * SS, HINT_H * SS), "MENU Exit", _load_font(10 * SS, bold=True), hint_fg)
    buf.extend(rgb888_to_rgb565_be(_down(im, HINT_W, HINT_H)))

    # 9. Main MENU Page 2 icon + label (normal & selected)
    buf.extend(rgb888_to_rgb565_be(_make_menu_icon(dark, False)))
    buf.extend(rgb888_to_rgb565_be(_make_menu_icon(dark, True)))
    buf.extend(rgb888_to_rgb565_be(_make_menu_label(dark, False)))
    buf.extend(rgb888_to_rgb565_be(_make_menu_label(dark, True)))

    assert len(buf) == THEME_STRIDE, f"theme size {len(buf)} != {THEME_STRIDE}"
    return bytes(buf)


def build_sprites() -> bytes:
    """Build both Light (index 0) and Dark (index 1) sprite banks."""
    data = _build_theme_sprites(False) + _build_theme_sprites(True)
    assert len(data) == 2 * THEME_STRIDE
    return data


class RxCode(Code):
    """Small readable RXv1/v2 emitter with 16-bit relative branch support."""

    def __init__(self, image: bytearray, pc: int) -> None:
        super().__init__(image, pc)
        self.wfixups: list[tuple[int, str]] = []

    def jw(self, cond: str, label: str) -> None:
        """Emit 3-byte 16-bit PC-relative branch (BEQ.W=0x3A, BNE.W=0x3B, BRA.W=0x38)."""
        op = {"beq": 0x3A, "bne": 0x3B, "bra": 0x38}[cond]
        self.wfixups.append((self.pc, label))
        self.emit(bytes([op, 0, 0]))

    def finish(self) -> None:
        super().finish()
        for pc, label in self.wfixups:
            disp = self.labels[label] - pc
            pack_into("<h", self.image, pc + 1, disp)


def install(rx: bytearray, *, code_off: int, sprite_va: int) -> dict[str, int]:
    """Emit RX71M 2048 routines, dual-theme NOR renderer, Main MENU Page 2 & input hooks."""
    c = RxCode(rx, code_off)
    DIR_TABLE = BASE + DIR_TABLE_OFF
    SPRITE_BASE = sprite_va

    # =========================================================================
    # 1. spawn_tile()  -- clobbers R1..R5, R14, R15
    # =========================================================================
    c.label("spawn_tile")
    spawn_pc = c.pc
    c.emit("6e67")                          # PUSHM R6-R7
    c.emit(mov(6, BOARD))                   # R6 = BOARD
    c.emit("6601 6602")                     # R1 = empty_count = 0, R2 = i = 0
    c.label("sp_cnt_loop")
    c.emit("fec623 6103")                   # MOVU.B [R2, R6], R3 ; CMP #0, R3
    c.jump(0x21, "sp_cnt_next")             # BNE next
    c.emit("6211")                          # ADD #1, R1
    c.label("sp_cnt_next")
    c.emit("6212 755210")                   # ADD #1, R2 ; CMP #16, R2
    c.jump(0x23, "sp_cnt_loop")             # BLTU loop
    c.emit("6101")                          # CMP #0, R1
    c.jump(0x20, "sp_ret")                  # BEQ ret (board full)

    # Advance LCG: rng = rng * 1103515245 + 12345
    c.emit(mov(4, RNG), "ec45")             # R4 = &RNG ; R5 = [R4]
    c.emit("74156d4ec641 72553930 e345")    # MUL #0x41C64E6D, R5 ; ADD #0x3039, R5 ; MOV.L R5, [R4]
    # target = ((rng >> 16) & 0x7FFF) % empty_count
    c.emit("ef53 6903 7623ff7f")            # R3 = (R5 >> 16) & 0x7FFF
    c.emit("ef37 fc2317 4f17 4373")         # R7 = R3; DIV R1, R7; MUL R1, R7; SUB R7, R3 -> R3 % R1
    # Tile value: (rng >> 8) & 7 == 0 -> 2 (4), else 1 (2)
    c.emit("ef57 6887 6477 6107")           # R7 = (R5 >> 8) & 7 ; CMP #0, R7
    c.emit("6614")                          # R4 = 1
    c.jump(0x21, "sp_find")                 # BNE find
    c.emit("6624")                          # R4 = 2
    c.label("sp_find")
    c.emit("6602")                          # R2 = i = 0
    c.label("sp_find_loop")
    c.emit("fec625 6105")                   # MOVU.B [R2, R6], R5 ; CMP #0, R5
    c.jump(0x21, "sp_find_next")            # BNE next
    c.emit("6103")                          # CMP #0, R3
    c.jump(0x20, "sp_place")                # BEQ place
    c.emit("6013")                          # SUB #1, R3
    c.label("sp_find_next")
    c.emit("6212 755210")                   # ADD #1, R2 ; CMP #16, R2
    c.jump(0x23, "sp_find_loop")            # BLTU loop
    c.jump(0x2E, "sp_ret")
    c.label("sp_place")
    c.emit("fe0624")                        # MOV.B R4, [R2, R6]
    c.label("sp_ret")
    c.emit("6f67 02")                       # POPM R6-R7 ; RTS

    # =========================================================================
    # 2. init_game() -- clears board & score (keeps BEST), spawns 2 tiles, SEQ++
    # =========================================================================
    c.label("init_game")
    init_pc = c.pc
    c.emit("6e67")                          # PUSHM R6-R7
    c.emit(mov(6, BOARD), "6601 6602")      # R6 = BOARD, R1 = 0, R2 = 0
    c.label("ig_clr")
    c.emit("fe0621 6212 755214")            # MOV.B R1, [R2, R6] ; i++ ; CMP #20, i (board+score)
    c.jump(0x23, "ig_clr")
    # Ensure RNG is non-zero
    c.emit(mov(6, RNG), "ec61 6101")
    c.jump(0x21, "ig_rng_ok")
    c.emit(mov(1, 0x13572468), "e361")
    c.label("ig_rng_ok")
    c.call(spawn_pc)
    c.call(spawn_pc)
    c.emit(mov(6, SEQ), "5861 6211 c361")   # SEQ++
    c.emit("6f67 02")                       # POPM R6-R7 ; RTS

    # =========================================================================
    # 3. move_board(R1 = dir 0..3) -- slides/merges all 4 lines, updates BEST
    #    Stack locals (12 bytes): [0..3]=in[4], [4..7]=out[4], [8]=moved, [9]=line
    # =========================================================================
    c.label("move_board")
    move_pc = c.pc
    c.emit("6e6b")                          # PUSHM R6-R11
    c.emit("60c0")                          # SUB #12, R0
    c.emit("6c21", mov(11, DIR_TABLE), "4b1b")
    c.emit(mov(10, BOARD))
    c.emit("3c0800 3c0900")                 # moved=0, line=0

    c.label("mv_line_loop")
    c.emit("6601 e70101")                   # MOV.L R1, 4[R0]  (clears out[0..3])
    c.emit("58b6")                          # start
    c.emit("cd0709")                        # line
    c.emit("cdbe01")                        # row_step (signed)
    c.emit("4fe7 4b76")                     # idx = start + line * row_step
    c.emit("cdbf02")                        # col_step (signed)

    c.emit("ef67 6602")                     # R7 = idx, R2 = k = 0
    c.label("mv_rd_loop")
    c.emit("feca73 fe0023")                 # in[k] = BOARD[idx]
    c.emit("4bf7 6212 6142")                # idx += col_step ; k++ ; CMP #4, k
    c.jump(0x23, "mv_rd_loop")

    c.emit("6602 6608 6609")                # k=0, write_pos=0, last_merged=0
    c.label("mv_cm_loop")
    c.emit("fec023 6103")
    c.jump(0x20, "mv_cm_next")
    c.emit("6108")
    c.jump(0x20, "mv_cm_push")
    c.emit("6109")
    c.jump(0x21, "mv_cm_push")
    c.emit("718403 fec045 4735")
    c.jump(0x21, "mv_cm_push")
    # MERGE!
    c.emit("6213 fe0043")                   # R3++ ; out[write_pos-1] = R3
    c.emit("6615 fd6235")                   # R5 = 1 << R3
    c.emit(mov(4, SCORE), "ec4e 4b5e e34e") # SCORE += R5 (R14 = new SCORE)
    # Update BEST if new SCORE > BEST
    c.emit(mov(4, BEST), "ec45 475e")       # CMP BEST, R14 (SCORE > BEST?)
    c.jump(0x25, "mv_best_ok")              # BLEU ok
    c.emit("e34e")                          # BEST = R14
    c.label("mv_best_ok")
    c.emit("6619")                          # last_merged = 1
    c.jump(0x2E, "mv_cm_next")

    c.label("mv_cm_push")
    c.emit("718404 fe0043 6218 6609")

    c.label("mv_cm_next")
    c.emit("6212 6142")
    c.jump(0x23, "mv_cm_loop")

    c.emit("ef67 6602")
    c.label("mv_wr_loop")
    c.emit("712404 fec043 fec025 4735")
    c.jump(0x20, "mv_wr_same")
    c.emit("3c0801")
    c.label("mv_wr_same")
    c.emit("fe0a73 4bf7 6212 6142")
    c.jump(0x23, "mv_wr_loop")

    c.emit("590109 6211 c70109 6141")
    c.jw("bne", "mv_line_loop")

    c.emit("590108 6101")
    c.jump(0x20, "mv_done")
    c.call(spawn_pc)
    c.emit(mov(6, SEQ), "5861 6211 c361")
    c.label("mv_done")
    c.emit("62c0 6f6b 02")

    # =========================================================================
    # 4. Helper: draw_5digits(R6 = value, R7 = y, R10 = theme_base)
    #    Centers 1..5 digits inside the 76px card (x=8..84, center=46).
    #    Clobbers R1..R8, R14, R15. Preserves R9, R10.
    # =========================================================================
    c.label("draw_5digits")
    draw5_pc = c.pc
    c.emit("6e68")                          # PUSHM R6-R8
    c.emit("6040")                          # SUB #4, R0 (Point)
    # Count digits R5 (1..5)
    c.emit("6615 ef61 66a2")                # R5 = 1, R1 = value, R2 = 10
    c.label("d5_cnt")
    c.emit("61a1")                          # CMP #10, R1
    c.jump(0x23, "d5_cnt_done")             # BLTU done
    c.emit("fc2321 6215 6155")              # R1 /= 10 ; R5++ ; CMP #5, R5
    c.jump(0x23, "d5_cnt")                  # BLTU cnt
    c.label("d5_cnt_done")
    # Rightmost digit x: R8 = 35 + ((R5 * 11) >> 1)
    c.emit("ef58 75180b 6818 718823")       # R8 = 35 + ((R5 * 11) >> 1)
    c.label("d5_loop")
    c.emit("66a2 ef63 fc2326")              # R2=10; R3=old; R6=old/10
    c.emit("ef64 4f24 4343")                # R3 = digit (0..9)
    c.emit("76138c01")                      # R3 *= 396 (0x018C = DIGIT_BYTES)
    c.emit(mov(4, TH_DIGITS), "4ba4 4b34")  # R4 = theme_base + TH_DIGITS + digit*396
    c.emit("d308 900f")                     # MOV.W R8, [R0] (x) ; MOV.W R7, 2[R0] (y)
    c.emit("754112 75420b ef03")            # h=18, w=11, R3=Point*
    c.emit("7ea5")                          # PUSH.L R5
    c.call(0x11023D)
    c.emit("7eb5")                          # POP R5
    c.emit("7188f5 6015 6105")              # x -= 11 ; R5-- ; CMP #0, R5
    c.jump(0x21, "d5_loop")
    c.emit("6240 6f68 02")                  # ADD #4, R0 ; POPM R6-R8 ; RTS

    # =========================================================================
    # 5. render_2048() -- full 2048.io dual-theme UI via 0xFFF1023D
    # =========================================================================
    c.label("render_2048")
    render_pc = c.pc
    c.emit("6e6a")                          # PUSHM R6-R10
    c.emit("6040")                          # SUB #4, R0 (Point {u16 x, u16 y})

    # Compute R10 = theme_base (Light if byte[THEME_ADDR]==0, Dark otherwise)
    c.emit(mov(10, SPRITE_BASE))
    c.emit(mov(1, THEME_ADDR), "5811 6101")
    c.jump(0x20, "rd_th_ok")
    c.emit(mov(1, THEME_STRIDE), "4b1a")    # R10 += THEME_STRIDE
    c.label("rd_th_ok")

    # 1) Fill 320x280 canvas using 14 strips of 320x20 (y = 0, 20, ..., 260)
    c.emit("6606")                          # R6 = y = 0
    c.label("rd_bg_loop")
    c.emit("6601 d301 900e")                # x=0, y=R6 (MOV.W R6, 2[R0])
    c.emit("754114 fb2a4001 ef03")          # h=20, w=320 (0x0140), R3=R0
    c.emit(mov(4, TH_CANVAS), "4ba4")       # R4 = theme_base + TH_CANVAS
    c.call(0x11023D)
    c.emit("716614 fb1a1801 4716")          # R6 += 20 ; CMP #280 (0x0118), R6
    c.jump(0x23, "rd_bg_loop")

    # 2) Left sidebar static cards (Title, SCORE card, BEST card, ENT New pill, MENU Exit hint)
    def blit_const(x: int, y: int, w: int, h: int, rel_off: int) -> None:
        # Set Point.x and Point.y
        c.emit(mov(1, x) if x >= 16 else f"66{x:x}1", "d301")
        c.emit(mov(1, y) if y >= 16 else f"66{y:x}1", "9009")
        c.emit(mov(1, h) if h >= 256 else f"7541{h:02x}")
        c.emit(mov(2, w) if w >= 256 else f"7542{w:02x}")
        c.emit("ef03", mov(4, rel_off), "4ba4")
        c.call(0x11023D)

    blit_const(6, 30, TITLE_W, TITLE_H, TH_TITLE)
    blit_const(8, 76, CARD_W, CARD_H, TH_SCORE_CARD)
    blit_const(8, 130, CARD_W, CARD_H, TH_BEST_CARD)
    blit_const(8, 188, BTN_W, BTN_H, TH_NEW_BTN)
    blit_const(8, 224, HINT_W, HINT_H, TH_EXIT_HINT)

    # 3) Draw SCORE & BEST 5-digit numbers inside their cards
    c.emit(mov(6, SCORE), "ec66 754761")    # R6 = SCORE, R7 = y = 97 (0x61)
    c.call(draw5_pc)
    c.emit(mov(6, BEST), "ec66 754797")     # R6 = BEST,  R7 = y = 151 (0x97)
    c.call(draw5_pc)

    # 4) Unified 220x220 rounded board outer frame strips at (92, 30)
    blit_const(92, 30, BRD_H_W, BRD_H_H, TH_BRD_TOP)
    blit_const(92, 244, BRD_H_W, BRD_H_H, TH_BRD_BOT)
    blit_const(92, 36, BRD_V_W, BRD_V_H, TH_BRD_L)
    blit_const(306, 36, BRD_V_W, BRD_V_H, TH_BRD_R)

    # 5) Draw 4x4 seamless 52x52 tiles at x = 98 + c*52, y = 36 + r*52
    c.emit(mov(9, BOARD))
    c.emit("6606")                          # R6 = r = 0
    c.label("rd_row_loop")
    c.emit("6607")                          # R7 = c = 0
    c.label("rd_col_loop")
    c.emit("ef61 6c21 4b71 fec914")         # R4 = BOARD[r*4 + c]
    c.emit("61b4")
    c.jump(0x25, "rd_val_ok")
    c.emit("66b4")
    c.label("rd_val_ok")
    c.emit("76142015 4ba4")                 # R4 = theme_base + val * 5408 (TH_TILES == 0)
    c.emit("ef71 751134 72116200 d301")     # x = c*52 + 98 (0x62)
    c.emit("ef61 751134 72112400 9009")     # y = r*52 + 36 (0x24)
    c.emit("754134 754234 ef03")            # h=52, w=52, R3=Point*
    c.call(0x11023D)
    c.emit("6217 6147")
    c.jump(0x23, "rd_col_loop")
    c.emit("6216 6146")
    c.jump(0x23, "rd_row_loop")

    c.emit("6240 6f6a 02")                  # ADD #4, R0 ; POPM R6-R10 ; RTS

    # =========================================================================
    # 6. Main MENU Page 2 hooks (with Light/Dark theme auto-switching):
    # =========================================================================
    rx[0x7898F:0x78991] = bytes.fromhex("66bf")  # mov.l #11, r15 (Main MENU total items)
    rx[0x9F741:0x9F743] = bytes.fromhex("61a3")  # cmp #10, r3 (RIGHT wrap: 0..10 -> 0)
    rx[0x9F74F:0x9F751] = bytes.fromhex("66a4")  # mov.l #10, r4 (LEFT wrap: 0 -> 10)

    c.label("menu_id_hook")
    rx[0x789FB:0x78A03] = branch(0x789FB, c.pc) + b"\x03\x03\x03\x03"
    c.emit("ec78 621e 6215 5888")           # R8 = byte[[R7]], R14++, R5++
    c.emit("61be")                          # CMP #11, R14 (was item index 10?)
    c.jump(0x21, "mih_ret")
    c.emit("66b8")                          # MOV.L #11, R8 (2048 icon ID)
    c.label("mih_ret")
    c.emit(branch(c.pc, 0x78A03))

    c.label("menu_icon_hook")
    c.hook(0x12E162)                        # replaces ec6f cfe7 ec02 (6 bytes)
    c.emit("61be")                          # CMP #11, R14 (icon ID == 11?)
    c.jump(0x20, "mico_draw_2048")
    c.emit("ec6f cfe7 ec02")
    c.emit(branch(c.pc, 0x12E168))

    c.label("mico_draw_2048")
    # R10 = slot, [R0] = selected slot, R6 = &slot_rects, R13 = rect_table_base
    # Use R7 = theme_base (R7, R9, R14, R15 are scratch in 0xFFF2E162..B9)
    c.emit("ec02 472a fcdb90")              # R9 = (R10 == [R0]) ? 1 : 0
    c.emit(mov(7, SPRITE_BASE))
    c.emit(mov(1, THEME_ADDR), "5811 6101")
    c.jump(0x20, "mico_th_ok")
    c.emit(mov(1, THEME_STRIDE), "4b17")    # R7 += THEME_STRIDE (Dark theme)
    c.label("mico_th_ok")

    # 1) Draw 106x55 icon at [R6] rect
    c.emit("ec6f 6c3f 4bdf")                # R15 = R13 + ([R6] << 3)
    c.emit("dcf1 9201 d5f00109")            # 16[R0] = x, 18[R0] = y
    c.emit("6109")
    c.jump(0x21, "mico_ico_sel")
    c.emit(mov(4, TH_MENU_ICO_NORM))
    c.jump(0x2E, "mico_ico_blit")
    c.label("mico_ico_sel")
    c.emit(mov(4, TH_MENU_ICO_SEL))
    c.label("mico_ico_blit")
    c.emit("4b74 754137 75426a 710310")     # R4 += R7; h=55, w=106, R3=R0+16
    c.call(0x11023D)

    # 2) Draw 106x24 label at 4[R6] rect
    c.emit("ed6f01 6c3f 4bdf")              # R15 = R13 + (4[R6] << 3)
    c.emit("dcf1 9201 d5f00109")
    c.emit("6109")
    c.jump(0x21, "mico_lbl_sel")
    c.emit(mov(4, TH_MENU_LBL_NORM))
    c.jump(0x2E, "mico_lbl_blit")
    c.label("mico_lbl_sel")
    c.emit(mov(4, TH_MENU_LBL_SEL))
    c.label("mico_lbl_blit")
    c.emit("4b74 754118 75426a 710310")     # R4 += R7; h=24, w=106, R3=R0+16
    c.call(0x11023D)
    c.emit(branch(c.pc, 0x12E1B9))

    # =========================================================================
    # 7. Hook 0xFFEAFE2A (keypad scan loop)
    # =========================================================================
    c.label("key_hook")
    c.hook(0xAFE2A)
    c.emit(mov(6, ACTIVE), "586e 610e")
    c.jw("bne", "kh_playing")

    c.emit(mov(6, 0x3D932), "5c6e 611e")
    c.jump(0x21, "kh_normal")
    c.emit(mov(6, 0x44300), "5c6e 61ae")
    c.jump(0x21, "kh_normal")
    c.emit(mov(6, 0x4BE20), "586e 7c1e")
    c.jump(0x20, "kh_normal")
    c.emit(mov(6, 0x4BD74), "586e 7c1e")
    c.jump(0x21, "kh_normal")

    # Launch 2048!
    c.emit(mov(6, ACTIVE), "f86401")
    c.emit(mov(6, 0x4BE1F), mov(7, PREV_KEYS), "ec6e e37e")
    c.emit("6e15")
    c.call(init_pc)
    c.call(0x89B03)
    c.emit("6f15")
    c.jw("bra", "kh_swallow")

    c.label("kh_normal")
    c.emit(mov(6, 0x4BD67))
    c.emit(branch(c.pc, 0xAFE30))

    c.label("kh_playing")
    c.emit(mov(6, RNG), "ec6e 621e e36e")
    c.emit("6e15")
    c.emit(mov(6, 0x4BE1F), mov(7, PREV_KEYS))

    # Row 1: LEFT (bit 1), MENU (bit 2)
    c.emit("5861 5872 c371 7e02 5321")
    c.emit("7c21")
    c.jump(0x20, "kh_chk_left")
    c.emit(mov(6, ACTIVE), "f86400")
    c.call(0x89B03)
    c.jw("bra", "kh_done_keys")

    c.label("kh_chk_left")
    c.emit("7c11")
    c.jump(0x20, "kh_row2")
    c.emit("6601")
    c.call(move_pc)
    c.call(0x89B03)
    c.jw("bra", "kh_done_keys")

    # Row 2: DOWN (bit 0), ENT (bit 1), UP (bit 2)
    c.label("kh_row2")
    c.emit("596101 597201 c77101 7e02 5321")
    c.emit("7c01")
    c.jump(0x20, "kh_chk_up")
    c.emit("6631")
    c.call(move_pc)
    c.call(0x89B03)
    c.jump(0x2E, "kh_done_keys")

    c.label("kh_chk_up")
    c.emit("7c21")
    c.jump(0x20, "kh_chk_ent")
    c.emit("6621")
    c.call(move_pc)
    c.call(0x89B03)
    c.jump(0x2E, "kh_done_keys")

    c.label("kh_chk_ent")
    c.emit("7c11")
    c.jump(0x20, "kh_row3")
    c.call(init_pc)
    c.call(0x89B03)
    c.jump(0x2E, "kh_done_keys")

    # Row 3: RIGHT (bit 1)
    c.label("kh_row3")
    c.emit("596102 597202 c77102 7e02 5321")
    c.emit("7c11")
    c.jump(0x20, "kh_done_keys")
    c.emit("6611")
    c.call(move_pc)
    c.call(0x89B03)

    c.label("kh_done_keys")
    c.call(0x197300)
    c.emit("6f15")

    c.label("kh_swallow")
    c.emit(mov(6, 0x4BE1F), mov(7, 0x4BD73), "ec6e e37e")
    c.emit("6f6a 02")

    # =========================================================================
    # 8. LCD compare & render hooks (chained ahead of Screen Saver)
    # =========================================================================
    c.label("lcd_cmp_hook")
    lcd_cmp_pc = c.pc
    rx[0x12B951:0x12B955] = branch(0x12B951, lcd_cmp_pc, 5)
    c.emit(mov(14, ACTIVE), "58ef 59e503 475f")
    c.jump(0x21, "lc_changed")
    c.emit("610f")
    c.jump(0x20, "lc_chain_ss")
    c.emit("59ef02 59e501 475f")
    c.jump(0x21, "lc_changed")
    c.label("lc_chain_ss")
    c.emit(branch(c.pc, 0x197380))
    c.label("lc_changed")
    c.emit("6611 02")

    c.label("lcd_draw_hook")
    lcd_draw_pc = c.pc
    rx[0x12B732:0x12B738] = branch(0x12B732, lcd_draw_pc) + b"\x03\x03"
    c.emit(mov(15, ACTIVE), "58ff 610f")
    c.jump(0x21, "ld_game")
    c.emit(mov(1, LAST_ACTIVE), "5812 6102")
    c.jump(0x20, "ld_chain_ss")
    c.emit("f81400", mov(8, 0xFFFF), "ef81")
    c.call(0x12D808)
    c.emit("5b7e")
    c.label("ld_chain_ss")
    c.emit(branch(c.pc, 0x197400))

    c.label("ld_game")
    c.emit(mov(1, LAST_ACTIVE), "5812 6102")
    c.jump(0x20, "ld_do_draw")
    c.emit(mov(2, SEQ), "5822", mov(1, DRAWN_SEQ), "5813 4723")
    c.jump(0x21, "ld_do_draw")
    c.emit(branch(c.pc, 0x12B91B))
    c.label("ld_do_draw")
    c.emit(mov(1, LAST_ACTIVE), "f81401")
    c.emit(mov(2, SEQ), "5822", mov(1, DRAWN_SEQ), "c312")
    c.emit(mov(1, 0xFFFF))
    c.call(0x12D808)
    c.call(render_pc)
    c.emit(branch(c.pc, 0x12B91B))

    # =========================================================================
    # 9. Startup state clear (36 bytes = 9 words at GSTATE)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc
    old_target = 0x197000 + int.from_bytes(rx[0x197001:0x197004], "little", signed=True)
    rx[0x197000:0x197006] = branch(0x197000, startup_pc) + b"\x03\x03"
    c.emit(mov(14, GSTATE), "660f")
    for i in range(GSTATE_SIZE // 4):
        if i == 0:
            c.emit("e3ef")
        else:
            c.emit(bytes([0xE7, 0xEF, i]))
    c.emit(branch(c.pc, old_target))

    c.finish()
    code_size = c.pc - code_off
    if code_size > GAME_CODE_RESERVE:
        raise ValueError(f"2048 code overflowed reserved slot: {code_size} B > {GAME_CODE_RESERVE} B")
    return {
        "code_bytes": code_size,
        "spawn_pc": spawn_pc,
        "init_pc": init_pc,
        "move_pc": move_pc,
        "render_pc": render_pc,
    }


def install_bundle(ctx: hub.BundleContext) -> None:
    """Install dual-theme 2048 via App Hub: code in comp1, RGB565 sprites in comp4 NOR."""
    code_off = ctx.alloc_code(GAME_CODE_RESERVE, "game_2048")
    ram_addr = ctx.alloc_ram_state(GSTATE_SIZE, "game_2048")
    assert ram_addr == GSTATE, f"Expected GSTATE {GSTATE:#x}, got {ram_addr:#x}"

    # Pack Light + Dark dual-theme RGB565 sprites with NorResHeader into component4.bin
    sprites = build_sprites()
    nor_blob = hub.pack_nor_resource(
        APP_ID,
        RES_VER,
        sprites,
        theme_stride=THEME_STRIDE,
        flags=hub.NOR_FLAG_RGB565_DIRECT,
    )
    nor_va, nor_size = ctx.alloc_nor(nor_blob, "game_2048")
    sprite_va = nor_va + hub.NOR_RES_HDR_SIZE

    # Relocate Main MENU (menu[0] @ 0x01FD38) item list and add 11th entry (Page 2 slot 1)
    orig_menu0 = bytes(ctx.comp1[0x002076 : 0x002076 + 30])
    new_menu0 = orig_menu0 + pack(">BH", 1, 30)
    if ctx.comp1[DIR_TABLE_OFF : MENU0_ITEMS_OFF + len(new_menu0)].strip(b"\xff"):
        raise ValueError("Hub data area occupied")
    ctx.comp1[MENU0_ITEMS_OFF : MENU0_ITEMS_OFF + len(new_menu0)] = new_menu0
    pack_into(">B3xI", ctx.comp1, 0x01FD38, 11, BASE + MENU0_ITEMS_OFF)

    # Direction table at DIR_TABLE_OFF
    dirs = [
        (0, 4, 1, 0),      # 0: LEFT
        (3, 4, -1, 0),     # 1: RIGHT
        (0, 1, 4, 0),      # 2: UP
        (12, 1, -4, 0),    # 3: DOWN
    ]
    for i, (s, rs, cs, p) in enumerate(dirs):
        pack_into(">BbbB", ctx.comp1, DIR_TABLE_OFF + i * 4, s, rs, cs, p)

    rx = bytearray(dat.word_swap(ctx.comp1))
    info = install(rx, code_off=code_off, sprite_va=sprite_va)
    ctx.comp1[:] = dat.word_swap(rx)

    ctx.register_app(
        hub.AppDescriptor(
            app_id=APP_ID,
            flags=hub.FLAG_MAIN_MENU | hub.FLAG_DUAL_THEME,
            app_ver=APP_VER,
            slug="game_2048",
            code_start=BASE + code_off,
            code_size=info["code_bytes"],
            nor_res_addr=nor_va,
            nor_res_size=nor_size,
            ram_state_addr=ram_addr,
            ram_state_size=GSTATE_SIZE,
            fn_on_enter=BASE + info["init_pc"],
            fn_on_render=BASE + info["render_pc"],
        )
    )
    print(
        f"2048 migrated (App Hub + NOR): comp1 code={info['code_bytes']} B @ {BASE + code_off:#010x}, "
        f"comp4 NOR={nor_size} B @ {nor_va:#010x} (sprites @ {sprite_va:#010x}), "
        f"RAM state={GSTATE_SIZE} B @ {ram_addr:#x}"
    )


if __name__ == "__main__":
    hub.build_bundle_dat(
        OUT / "game2048.dat",
        hub.resolve_modules(["screensaver", "mem_scope", "game_2048"]),
    )
