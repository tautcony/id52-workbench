"""ID-52E RX71M 2048 game (supports v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Loads Light & Dark PNG icons, tiles, digits, and UI cards from
`tools/apps/game_2048/assets/{light,dark}/*.png`. To regenerate PNGs, run:
    python3 -m tools.apps.game_2048.generate_assets --out tools/apps/game_2048/assets
"""

from __future__ import annotations

from pathlib import Path
from struct import pack, pack_into, unpack

from PIL import Image

from tools._id52 import dat
from tools._id52 import text as firmware_text
from tools.apps import app_hub as hub
from tools.apps import fw_resolve
from tools.apps.game_2048.generate_assets import ASSETS_DIR, localized_sidebar
from tools.apps.rx_asm import (
    BASE,
    R0,
    R1,
    R2,
    R3,
    R4,
    R5,
    R6,
    R7,
    R8,
    R9,
    R10,
    R11,
    R13,
    R14,
    R15,
    RxAsm,
    branch,
    disp,
    idx,
    ind,
    postinc,
)
from tools.apps.screensaver.extract_assets import image_to_rgb565_be

# App identity & memory layout:
APP_ID = 3
APP_VER = 0x00020000        # v2.0.0
RES_VER = 3

GAME_CODE = hub.CODE_POOL_START        # 0x1AC000 (code only, < 2 KiB)
GAME_CODE_RESERVE = 0x800              # 2 KiB reserved slot in component1 Code Pool
DIR_TABLE_OFF = hub.HUB_DATA_OFF + 0x00    # 16 B: 4 direction descriptors
MENU0_ITEMS_OFF = hub.HUB_DATA_OFF + 0x20  # 33 B: 11 x 3-byte Main MENU entries
SCRATCHPAD = hub.SCRATCHPAD_ADDR           # 0x5FD40 (32 KiB foreground scratchpad)

# Heap state in Zone 2 (Per-App Static State Pool: 0x5F540..0x5FD3F):
GSTATE = hub.RAM_STATE_START           # 0x5F540
BOARD = GSTATE + 0          # 16 bytes: exponents 0..11 (0=empty, 1=2, ..., 11=2048)
SCORE = GSTATE + 16         # u32 big-endian
ACTIVE = GSTATE + 20        # u8: 1 while playing 2048
DRAWN_SEQ = GSTATE + 21     # u8: last rendered sequence number
SEQ = GSTATE + 22           # u8: incremented on every board change
LAST_ACTIVE = GSTATE + 23   # u8: tracks 1->0 exit for full-screen radio restore
RNG = GSTATE + 24           # u32 big-endian LCG state
PREV_KEYS = GSTATE + 28     # 4 bytes: previous scan rows
BEST = GSTATE + 32          # u32 big-endian session best score
GSTATE_SIZE = 36

# Per-theme sprite geometry
TILE_SIZE = 52
NUM_TILES = 12                                   # empty, 2, 4, ..., 2048
DIGIT_W, DIGIT_H = 11, 18
CANVAS_W, CANVAS_H = 320, 20
CANVAS_COLOR = 0xFFDD                            # solid light canvas RGB565
BRD_H_W, BRD_H_H = 220, 6
BRD_V_W, BRD_V_H = 6, 208
TITLE_W, TITLE_H = 80, 36
CARD_W, CARD_H = 76, 46
BTN_W, BTN_H = 76, 28
HINT_W, HINT_H = 76, 18
MENU_ICO_W, MENU_ICO_H = 106, 55
MENU_LBL_W, MENU_LBL_H = 106, 24
MENU_SEL_BLUE_LIGHT = 0x131A                     # RGB(18, 98, 212) -> RGB565
MENU_SEL_BLUE_DARK = 0x241E                      # RGB(36, 130, 246) -> RGB565

# PackBits16 indexed sprite table (offsets stored as u32 BE from SPRITE_BASE):
#   [0..11]  : tile_0 .. tile_11
#   [12..21] : digit_0 .. digit_9
#   [22..25] : brd_top, brd_bot, brd_left, brd_right
#   [26]     : title
#   [27..30] : score_card, best_card, new_btn, exit_hint (EN)
#   [31..32] : light menu_icon_norm, menu_label_norm
#   [33..34] : dark  menu_icon_norm, menu_label_norm
#   [35..38] : (optional, zh_cn only) localized score_card..exit_hint
IDX_TILES = 0
IDX_DIGITS = 12
IDX_BRD_TOP = 22
IDX_BRD_BOT = 23
IDX_BRD_L = 24
IDX_BRD_R = 25
IDX_TITLE = 26
IDX_SCORE_CARD = 27
IDX_BEST_CARD = 28
IDX_NEW_BTN = 29
IDX_EXIT_HINT = 30
IDX_MENU_ICO_LIGHT = 31
IDX_MENU_LBL_LIGHT = 32
IDX_MENU_ICO_DARK = 33
IDX_MENU_LBL_DARK = 34
IDX_ZH_SIDEBAR = 35
BASE_SPRITE_COUNT = 35
ZH_SIDEBAR_COUNT = 4


rgb888_to_rgb565_be = image_to_rgb565_be

# Ordered sprite manifest matching the PackBits16 offset table in component4 NOR:
_GAME_UI_FILES: list[tuple[str, tuple[int, int]]] = [
    *[(f"tile_{i}.png", (TILE_SIZE, TILE_SIZE)) for i in range(NUM_TILES)],
    *[(f"digit_{ch}.png", (DIGIT_W, DIGIT_H)) for ch in "0123456789"],
    ("brd_top.png", (BRD_H_W, BRD_H_H)),
    ("brd_bot.png", (BRD_H_W, BRD_H_H)),
    ("brd_left.png", (BRD_V_W, BRD_V_H)),
    ("brd_right.png", (BRD_V_W, BRD_V_H)),
    ("title.png", (TITLE_W, TITLE_H)),
    ("score_card.png", (CARD_W, CARD_H)),
    ("best_card.png", (CARD_W, CARD_H)),
    ("new_btn.png", (BTN_W, BTN_H)),
    ("exit_hint.png", (HINT_W, HINT_H)),
]

_MENU_FILES: list[tuple[str, tuple[int, int]]] = [
    ("menu_icon_norm.png", (MENU_ICO_W, MENU_ICO_H)),
    ("menu_label_norm.png", (MENU_LBL_W, MENU_LBL_H)),
]


def _load_png_items(folder: Path, files: list[tuple[str, tuple[int, int]]]) -> list[bytes]:
    if not folder.is_dir():
        raise FileNotFoundError(
            f"Missing 2048 assets directory {folder}. "
            "Run `python3 -m tools.apps.game_2048.generate_assets --out tools/apps/game_2048/assets` to generate them."
        )
    items: list[bytes] = []
    for fname, expected_size in files:
        p = folder / fname
        if not p.exists():
            raise FileNotFoundError(f"Missing 2048 sprite {p}")
        with Image.open(p) as img:
            if img.size != expected_size:
                raise ValueError(f"Sprite {p} size {img.size} != expected {expected_size}")
            items.append(image_to_rgb565_be(img))
    return items


def pack_sprite_table(raw_sprites: list[bytes]) -> bytes:
    """Pack RGB565 BE sprites into `[u32 BE offsets...][PackBits16 blobs...]`."""
    header_size = len(raw_sprites) * 4
    offsets: list[int] = []
    payload = bytearray()
    for raw in raw_sprites:
        offsets.append(header_size + len(payload))
        payload.extend(hub.packbits16_encode(raw))
    return b"".join(pack(">I", off) for off in offsets) + bytes(payload)


def unpack_sprite_entry(blob: bytes, index: int, pixel_count: int) -> bytes:
    """Decode one sprite by index from a `pack_sprite_table` blob (used by tests)."""
    off = unpack(">I", blob[index * 4 : index * 4 + 4])[0]
    return hub.packbits16_decode(blob[off:], pixel_count)


def build_raw_sprites(assets_dir: Path = ASSETS_DIR) -> list[bytes]:
    """Load raw RGB565 BE bytes for the 35 kept sprites (no canvas, no *_sel)."""
    items = (
        _load_png_items(assets_dir / "light", _GAME_UI_FILES + _MENU_FILES)
        + _load_png_items(assets_dir / "dark", _MENU_FILES)
    )
    assert len(items) == BASE_SPRITE_COUNT, f"sprite count {len(items)} != {BASE_SPRITE_COUNT}"
    return items


def build_sprites(
    assets_dir: Path = ASSETS_DIR,
    extra_sidebar: list[bytes] | None = None,
) -> bytes:
    """Build PackBits16 indexed NOR payload (35 base sprites + optional 4 ZH sidebar)."""
    raw = build_raw_sprites(assets_dir)
    if extra_sidebar:
        assert len(extra_sidebar) == ZH_SIDEBAR_COUNT
        raw.extend(extra_sidebar)
    return pack_sprite_table(raw)



def install(
    rx: bytearray,
    *,
    code_off: int,
    sprite_va: int,
    ram_base: int = GSTATE,
    menu_slot: int = 10,
    menu_icon_id: int = 11,
    main_menu_count: int = 11,
    menu_id_next: int | None = None,
    menu_ico_next: int | None = None,
    localized: bool = False,
    profile: fw_resolve.FirmwareProfile | None = None,
    startup_next: int | None = None,
    lcd_cmp_next: int | None = None,
    lcd_draw_next: int | None = None,
    key_hook_next: int | None = None,
    on_activity_fns: list[int] | None = None,
) -> dict[str, int]:
    """Emit RX71M 2048 routines, dual-theme NOR renderer, Main MENU Page 2 & input hooks."""
    p = profile if profile is not None else fw_resolve.resolve_profile(dat.word_swap(rx))
    if lcd_cmp_next is None:
        lcd_cmp_next = p.ss_lcd_cmp_target
    key_scan_base = p.g2048_key_ram + (0x4BE1F - 0x4BD67)
    key_scan_row1 = key_scan_base + 1
    key_prev_base = p.g2048_key_ram + (0x4BD73 - 0x4BD67)
    key_prev_row1 = key_prev_base + 1
    gstate = ram_base
    BOARD = gstate + 0
    SCORE = gstate + 16
    ACTIVE = gstate + 20
    DRAWN_SEQ = gstate + 21
    SEQ = gstate + 22
    LAST_ACTIVE = gstate + 23
    RNG = gstate + 24
    PREV_KEYS = gstate + 28
    BEST = gstate + 32
    c = RxAsm(rx, code_off)
    DIR_TABLE = BASE + DIR_TABLE_OFF
    SPRITE_BASE = sprite_va

    # =========================================================================
    # 1. spawn_tile()  -- clobbers R1..R5, R14, R15
    # =========================================================================
    c.label("spawn_tile")
    spawn_pc = c.pc
    c.pushm(R6, R7)
    c.mov_l(BOARD, R6)
    c.mov_l(0, R1)                          # empty_count = 0
    c.mov_l(0, R2)                          # i = 0
    c.label("sp_cnt_loop")
    c.movu_b(idx(R2, R6), R3)
    c.cmp(0, R3)
    c.bne("sp_cnt_next")
    c.add(1, R1)
    c.label("sp_cnt_next")
    c.add(1, R2)
    c.cmp(16, R2)
    c.bltu("sp_cnt_loop")
    c.cmp(0, R1)
    c.beq("sp_ret")                         # board full

    # Advance LCG: rng = rng * 1103515245 + 12345
    c.mov_l(RNG, R4)
    c.mov_l(ind(R4), R5)
    c.mul(0x41C64E6D, R5)
    c.add(0x3039, R5)
    c.mov_l(R5, ind(R4))
    # target = ((rng >> 16) & 0x7FFF) % empty_count
    c.mov_l(R5, R3)
    c.shlr(16, R3)
    c.and_(0x7FFF, R3)
    c.mov_l(R3, R7)
    c.div(R1, R7)
    c.mul(R1, R7)
    c.sub(R7, R3)                           # R3 %= R1
    # Tile value: (rng >> 8) & 7 == 0 -> 2 (4), else 1 (2)
    c.mov_l(R5, R7)
    c.shlr(8, R7)
    c.and_(7, R7)
    c.cmp(0, R7)
    c.mov_l(1, R4)
    c.bne("sp_find")
    c.mov_l(2, R4)
    c.label("sp_find")
    c.mov_l(0, R2)                          # i = 0
    c.label("sp_find_loop")
    c.movu_b(idx(R2, R6), R5)
    c.cmp(0, R5)
    c.bne("sp_find_next")
    c.cmp(0, R3)
    c.beq("sp_place")
    c.sub(1, R3)
    c.label("sp_find_next")
    c.add(1, R2)
    c.cmp(16, R2)
    c.bltu("sp_find_loop")
    c.bra("sp_ret")
    c.label("sp_place")
    c.mov_b(R4, idx(R2, R6))
    c.label("sp_ret")
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 2. init_game() -- clears board & score (keeps BEST), spawns 2 tiles, SEQ++
    # =========================================================================
    c.label("init_game")
    init_pc = c.pc
    c.pushm(R6, R7)
    c.mov_l(BOARD, R6)
    c.mov_l(0, R1)
    c.mov_l(0, R2)
    c.label("ig_clr")
    c.mov_b(R1, idx(R2, R6))
    c.add(1, R2)
    c.cmp(20, R2)                           # board (16) + score (4)
    c.bltu("ig_clr")
    # Ensure RNG is non-zero
    c.mov_l(RNG, R6)
    c.mov_l(ind(R6), R1)
    c.cmp(0, R1)
    c.bne("ig_rng_ok")
    c.mov_l(0x13572468, R1)
    c.mov_l(R1, ind(R6))
    c.label("ig_rng_ok")
    c.call(spawn_pc)
    c.call(spawn_pc)
    c.mov_l(SEQ, R6)
    c.movu_b(ind(R6), R1)
    c.add(1, R1)
    c.mov_b(R1, ind(R6))                    # SEQ++
    c.popm(R6, R7)
    c.rts()

    # =========================================================================
    # 3. move_board(R1 = dir 0..3) -- slides/merges all 4 lines, updates BEST
    #    Stack locals (12 bytes): [0..3]=in[4], [4..7]=out[4], [8]=moved, [9]=line
    # =========================================================================
    c.label("move_board")
    move_pc = c.pc
    c.pushm(R6, R11)
    c.sub(12, R0)
    c.shll(2, R1)
    c.mov_l(DIR_TABLE, R11)
    c.add(R1, R11)
    c.mov_l(BOARD, R10)
    c.mov_b(0, disp(R0, 8))                 # moved = 0
    c.mov_b(0, disp(R0, 9))                 # line = 0

    c.label("mv_line_loop")
    c.mov_l(0, R1)
    c.mov_l(R1, disp(R0, 4))                # clear out[0..3]
    c.movu_b(ind(R11), R6)                  # start
    c.mov_b(disp(R0, 9), R7)                # line
    c.mov_b(disp(R11, 1), R14)              # row_step (signed)
    c.mul(R14, R7)
    c.add(R7, R6)                           # idx = start + line * row_step
    c.mov_b(disp(R11, 2), R15)              # col_step (signed)

    c.mov_l(R6, R7)                         # idx
    c.mov_l(0, R2)                          # k = 0
    c.label("mv_rd_loop")
    c.movu_b(idx(R7, R10), R3)              # in[k] = BOARD[idx]
    c.mov_b(R3, idx(R2, R0))
    c.add(R15, R7)                          # idx += col_step
    c.add(1, R2)
    c.cmp(4, R2)
    c.bltu("mv_rd_loop")

    c.mov_l(0, R2)                          # k = 0
    c.mov_l(0, R8)                          # write_pos = 0
    c.mov_l(0, R9)                          # last_merged = 0
    c.label("mv_cm_loop")
    c.movu_b(idx(R2, R0), R3)
    c.cmp(0, R3)
    c.beq("mv_cm_next")
    c.cmp(0, R8)
    c.beq("mv_cm_push")
    c.cmp(0, R9)
    c.bne("mv_cm_push")
    c.add(3, R8, R4)
    c.movu_b(idx(R4, R0), R5)
    c.cmp(R3, R5)
    c.bne("mv_cm_push")
    # MERGE!
    c.add(1, R3)
    c.mov_b(R3, idx(R4, R0))                # out[write_pos - 1] = R3
    c.mov_l(1, R5)
    c.shll(R3, R5)                          # R5 = 1 << R3
    c.mov_l(SCORE, R4)
    c.mov_l(ind(R4), R14)
    c.add(R5, R14)
    c.mov_l(R14, ind(R4))                   # SCORE += R5
    # Update BEST if new SCORE > BEST
    c.mov_l(BEST, R4)
    c.mov_l(ind(R4), R5)
    c.cmp(R5, R14)
    c.bleu("mv_best_ok")
    c.mov_l(R14, ind(R4))                   # BEST = R14
    c.label("mv_best_ok")
    c.mov_l(1, R9)                          # last_merged = 1
    c.bra("mv_cm_next")

    c.label("mv_cm_push")
    c.add(4, R8, R4)
    c.mov_b(R3, idx(R4, R0))
    c.add(1, R8)
    c.mov_l(0, R9)

    c.label("mv_cm_next")
    c.add(1, R2)
    c.cmp(4, R2)
    c.bltu("mv_cm_loop")

    c.mov_l(R6, R7)
    c.mov_l(0, R2)
    c.label("mv_wr_loop")
    c.add(4, R2, R4)
    c.movu_b(idx(R4, R0), R3)
    c.movu_b(idx(R2, R0), R5)
    c.cmp(R3, R5)
    c.beq("mv_wr_same")
    c.mov_b(1, disp(R0, 8))                 # moved = 1
    c.label("mv_wr_same")
    c.mov_b(R3, idx(R7, R10))
    c.add(R15, R7)
    c.add(1, R2)
    c.cmp(4, R2)
    c.bltu("mv_wr_loop")

    c.movu_b(disp(R0, 9), R1)
    c.add(1, R1)
    c.mov_b(R1, disp(R0, 9))
    c.cmp(4, R1)
    c.bne("mv_line_loop", wide=True)

    c.movu_b(disp(R0, 8), R1)
    c.cmp(0, R1)
    c.beq("mv_done")
    c.call(spawn_pc)
    c.mov_l(SEQ, R6)
    c.movu_b(ind(R6), R1)
    c.add(1, R1)
    c.mov_b(R1, ind(R6))
    c.label("mv_done")
    c.add(12, R0)
    c.popm(R6, R11)
    c.rts()

    # =========================================================================
    # 3b. Helpers: decode_pb16, blit_pb16, draw_menu_border
    # =========================================================================
    # decode_pb16(R1 = src, R2 = dst, R3 = pixel_count)
    # Clobbers R1..R3, R14, R15. Preserves R4..R13.
    c.label("decode_pb16")
    decode_pb16_pc = c.pc
    c.pushm(R4, R5)
    c.label("pb_loop")
    c.cmp(0, R3)
    c.beq("pb_done", wide=True)
    c.movu_b(postinc(R1), R4)               # ctrl byte
    c.btst(7, R4)
    c.bne("pb_rep", wide=True)
    c.add(1, R4)                            # literal count = ctrl + 1
    c.sub(R4, R3)
    c.label("pb_lit_loop")
    c.movu_b(postinc(R1), R5)
    c.shll(8, R5)
    c.movu_b(postinc(R1), R14)
    c.or_(R14, R5)
    c.mov_w(R5, postinc(R2))
    c.sub(1, R4)
    c.bne("pb_lit_loop")
    c.bra("pb_loop")
    c.label("pb_rep")
    c.and_(0x7F, R4)
    c.add(1, R4)                            # repeat count = (ctrl & 0x7F) + 1
    c.sub(R4, R3)
    c.movu_b(postinc(R1), R5)
    c.shll(8, R5)
    c.movu_b(postinc(R1), R14)
    c.or_(R14, R5)
    c.label("pb_rep_loop")
    c.mov_w(R5, postinc(R2))
    c.sub(1, R4)
    c.bne("pb_rep_loop")
    c.bra("pb_loop")
    c.label("pb_done")
    c.popm(R4, R5)
    c.rts()

    # decode_idx(R1 = h, R2 = w, R4 = sprite_idx) -> SCRATCHPAD
    # Clobbers R1..R3, R14, R15. Preserves R4..R13.
    c.label("decode_idx")
    decode_idx_pc = c.pc
    c.mul(R1, R2)                           # R2 = pixel_count
    c.mov_l(R2, R3)                         # R3 = pixel_count
    c.mov_l(SPRITE_BASE, R14)
    c.mov_l(R4, R1)
    c.shll(2, R1)
    c.add(R14, R1)
    c.mov_l(ind(R1), R1)                    # offset = *(u32*)(SPRITE_BASE + idx*4)
    c.add(R14, R1)                          # R1 = src
    c.mov_l(SCRATCHPAD, R2)                 # R2 = dst
    c.bra("decode_pb16", wide=True)         # tail call

    # blit_pb16(R1 = h, R2 = w, R3 = Point*, R4 = sprite_idx)
    # Decodes sprite into SCRATCHPAD and blits via fn_11023d.
    # Preserves R6..R13.
    c.label("blit_pb16")
    blit_pb16_pc = c.pc
    c.pushm(R1, R3)                         # h, w, Point*
    c.call(decode_idx_pc)
    c.popm(R1, R3)
    c.mov_l(SCRATCHPAD, R4)
    c.bra_a(p.fn_11023d)                    # tail call fn_11023d

    # draw_menu_border(R1 = is_label 0/1, R2 = rgb565)
    # Draws a 2px selection frame inside the 106px-wide SCRATCHPAD sprite.
    # Clobbers R1..R5. Preserves R6..R13.
    c.label("draw_menu_border")
    border_pc = c.pc
    c.pushm(R1, R3)
    c.cmp(0, R1)
    c.bne("dmb_lbl", wide=True)
    # Icon (106x55): top horizontal bars at rows 1 & 2, cols 1..104
    c.mov_l(SCRATCHPAD + 212 + 2, R1)
    c.mov_l(104, R3)
    c.sstr_w()
    c.mov_l(SCRATCHPAD + 424 + 2, R1)
    c.mov_l(104, R3)
    c.sstr_w()
    c.mov_l(SCRATCHPAD + 212, R4)           # start at row 1
    c.mov_l(54, R5)                         # rows 1..54
    c.bra("dmb_sides", wide=True)
    c.label("dmb_lbl")
    # Label (106x24): bottom horizontal bars at rows 21 & 22, cols 1..104
    c.mov_l(SCRATCHPAD + 21 * 212 + 2, R1)
    c.mov_l(104, R3)
    c.sstr_w()
    c.mov_l(SCRATCHPAD + 22 * 212 + 2, R1)
    c.mov_l(104, R3)
    c.sstr_w()
    c.mov_l(SCRATCHPAD, R4)                 # start at row 0
    c.mov_l(23, R5)                         # rows 0..22
    c.label("dmb_sides")
    c.mov_w(R2, disp(R4, 2))                # col 1
    c.mov_w(R2, disp(R4, 4))                # col 2
    c.mov_w(R2, disp(R4, 206))              # col 103
    c.mov_w(R2, disp(R4, 208))              # col 104
    c.add(212, R4)
    c.sub(1, R5)
    c.bne("dmb_sides")
    c.popm(R1, R3)
    c.rts()

    # =========================================================================
    # 4. Helper: draw_5digits(R6 = value, R7 = y)
    #    Centers 1..5 digits inside the 76px card (x=8..84, center=46).
    #    Clobbers R1..R5, R8, R14, R15. Preserves R6, R7, R9, R10.
    # =========================================================================
    c.label("draw_5digits")
    draw5_pc = c.pc
    c.pushm(R6, R8)
    c.sub(4, R0)                            # Point
    # Count digits R5 (1..5)
    c.mov_l(1, R5)
    c.mov_l(R6, R1)
    c.mov_l(10, R2)
    c.label("d5_cnt")
    c.cmp(10, R1)
    c.bltu("d5_cnt_done")
    c.div(R2, R1)
    c.add(1, R5)
    c.cmp(5, R5)
    c.bltu("d5_cnt")
    c.label("d5_cnt_done")
    # Rightmost digit x: R8 = 35 + ((R5 * 11) >> 1)
    c.mov_l(R5, R8)
    c.mul(11, R8)
    c.shlr(1, R8)
    c.add(35, R8)
    c.label("d5_loop")
    c.mov_l(10, R2)
    c.mov_l(R6, R3)
    c.div(R2, R6)                           # R6 = old / 10
    c.mov_l(R6, R4)
    c.mul(R2, R4)
    c.sub(R4, R3)                           # R3 = digit (0..9)
    c.mov_l(R3, R4)
    c.add(IDX_DIGITS, R4)                   # R4 = sprite index (12..21)
    c.mov_w(R8, ind(R0))                    # x
    c.mov_w(R7, disp(R0, 2))                # y
    c.mov_l(DIGIT_H, R1)
    c.mov_l(DIGIT_W, R2)
    c.mov_l(R0, R3)
    c.push_l(R5)
    c.call(blit_pb16_pc)
    c.pop(R5)
    c.add(-11, R8)                          # x -= 11
    c.sub(1, R5)
    c.cmp(0, R5)
    c.bne("d5_loop")
    c.add(4, R0)
    c.popm(R6, R8)
    c.rts()

    # =========================================================================
    # 5. render_2048() -- full 2048.io UI (solid canvas + PackBits16 sprites)
    # =========================================================================
    c.label("render_2048")
    render_pc = c.pc
    c.pushm(R6, R10)
    c.sub(4, R0)                            # Point {u16 x, u16 y}

    # 1) Fill 320x20 canvas strip in SCRATCHPAD with solid CANVAS_COLOR, blit 14x
    c.mov_l(SCRATCHPAD, R1)
    c.mov_l(CANVAS_COLOR, R2)
    c.mov_l(CANVAS_W * CANVAS_H, R3)
    c.sstr_w()
    c.mov_l(0, R6)                          # y = 0
    c.label("rd_bg_loop")
    c.mov_l(0, R1)
    c.mov_w(R1, ind(R0))                    # x = 0
    c.mov_w(R6, disp(R0, 2))                # y = R6
    c.mov_l(CANVAS_H, R1)
    c.mov_l(CANVAS_W, R2)
    c.mov_l(R0, R3)
    c.mov_l(SCRATCHPAD, R4)
    c.call(p.fn_11023d)
    c.add(CANVAS_H, R6)
    c.mov_l(280, R1)
    c.cmp(R1, R6)
    c.bltu("rd_bg_loop")

    # 2) Left sidebar static cards (Title, SCORE card, BEST card, MENU New pill, VFO Exit hint)
    def blit_const(x: int, y: int, w: int, h: int, spr_idx: int) -> None:
        c.mov_l(x, R1)
        c.mov_w(R1, ind(R0))
        c.mov_l(y, R1)
        c.mov_w(R1, disp(R0, 2))
        c.mov_l(h, R1)
        c.mov_l(w, R2)
        c.mov_l(R0, R3)
        c.mov_l(spr_idx, R4)
        c.call(blit_pb16_pc)

    blit_const(6, 30, TITLE_W, TITLE_H, IDX_TITLE)
    if localized:
        c.mov_l(p.settings_base + 0x1AAF, R1)
        c.movu_b(ind(R1), R1)
        c.cmp(0, R1)
        c.beq("sb_en")
        c.mov_l(IDX_ZH_SIDEBAR - IDX_SCORE_CARD, R10)
        c.bra("sb_draw")
        c.label("sb_en")
        c.mov_l(0, R10)
        c.label("sb_draw")

        def blit_sidebar(x: int, y: int, w: int, h: int, spr_idx: int) -> None:
            c.mov_l(x, R1)
            c.mov_w(R1, ind(R0))
            c.mov_l(y, R1)
            c.mov_w(R1, disp(R0, 2))
            c.mov_l(h, R1)
            c.mov_l(w, R2)
            c.mov_l(R0, R3)
            c.mov_l(spr_idx, R4)
            c.add(R10, R4)                  # R4 += R10 (0 for EN, +8 for ZH)
            c.call(blit_pb16_pc)

        blit_sidebar(8, 76, CARD_W, CARD_H, IDX_SCORE_CARD)
        blit_sidebar(8, 130, CARD_W, CARD_H, IDX_BEST_CARD)
        blit_sidebar(8, 188, BTN_W, BTN_H, IDX_NEW_BTN)
        blit_sidebar(8, 224, HINT_W, HINT_H, IDX_EXIT_HINT)
    else:
        blit_const(8, 76, CARD_W, CARD_H, IDX_SCORE_CARD)
        blit_const(8, 130, CARD_W, CARD_H, IDX_BEST_CARD)
        blit_const(8, 188, BTN_W, BTN_H, IDX_NEW_BTN)
        blit_const(8, 224, HINT_W, HINT_H, IDX_EXIT_HINT)

    # 3) Draw SCORE & BEST 5-digit numbers inside their cards
    c.mov_l(SCORE, R6)
    c.mov_l(ind(R6), R6)
    c.mov_l(97, R7)                         # y = 97 (0x61)
    c.call(draw5_pc)
    c.mov_l(BEST, R6)
    c.mov_l(ind(R6), R6)
    c.mov_l(151, R7)                        # y = 151 (0x97)
    c.call(draw5_pc)

    # 4) Unified 220x220 rounded board outer frame strips at (92, 30)
    blit_const(92, 30, BRD_H_W, BRD_H_H, IDX_BRD_TOP)
    blit_const(92, 244, BRD_H_W, BRD_H_H, IDX_BRD_BOT)
    blit_const(92, 36, BRD_V_W, BRD_V_H, IDX_BRD_L)
    blit_const(306, 36, BRD_V_W, BRD_V_H, IDX_BRD_R)

    # 5) Draw 4x4 seamless 52x52 tiles at x = 98 + c*52, y = 36 + r*52
    c.mov_l(BOARD, R9)
    c.mov_l(0, R6)                          # r = 0
    c.label("rd_row_loop")
    c.mov_l(0, R7)                          # c = 0
    c.label("rd_col_loop")
    c.mov_l(R6, R1)
    c.shll(2, R1)
    c.add(R7, R1)
    c.movu_b(idx(R1, R9), R4)               # BOARD[r*4 + c]
    c.cmp(11, R4)
    c.bleu("rd_val_ok")
    c.mov_l(11, R4)
    c.label("rd_val_ok")                    # R4 = tile index 0..11 (IDX_TILES == 0)
    c.mov_l(R7, R1)
    c.mul(TILE_SIZE, R1)
    c.add(98, R1)
    c.mov_w(R1, ind(R0))                    # x = c*52 + 98
    c.mov_l(R6, R1)
    c.mul(TILE_SIZE, R1)
    c.add(36, R1)
    c.mov_w(R1, disp(R0, 2))                # y = r*52 + 36
    c.mov_l(TILE_SIZE, R1)
    c.mov_l(TILE_SIZE, R2)
    c.mov_l(R0, R3)
    c.call(blit_pb16_pc)
    c.add(1, R7)
    c.cmp(4, R7)
    c.bltu("rd_col_loop")
    c.add(1, R6)
    c.cmp(4, R6)
    c.bltu("rd_row_loop")

    c.add(4, R0)
    c.popm(R6, R10)
    c.rts()

    # =========================================================================
    # 6. Main MENU Page 2 hooks (with Light/Dark theme + runtime selection box):
    # =========================================================================
    rx[p.g2048_menu_cnt : p.g2048_menu_cnt + 2] = bytes([0x66, (main_menu_count << 4) | 0x0F])
    rx[p.g2048_menu_rwrap : p.g2048_menu_rwrap + 2] = bytes([0x61, ((main_menu_count - 1) << 4) | 0x03])
    rx[p.g2048_menu_lwrap : p.g2048_menu_lwrap + 2] = bytes([0x66, ((main_menu_count - 1) << 4) | 0x04])

    c.label("menu_id_hook")
    rx[p.g2048_menu_id_hook : p.g2048_menu_id_hook + 8] = branch(p.g2048_menu_id_hook, c.pc) + b"\x03\x03\x03\x03"
    c.mov_l(ind(R7), R8)
    c.add(1, R14)
    c.add(1, R5)
    c.movu_b(ind(R8), R8)                   # R8 = byte[[R7]], R14++, R5++
    c.label("menu_id_check")
    menu_id_check_pc = c.pc
    c.cmp(menu_icon_id, R14)
    c.bne("mih_next")
    c.mov_l(menu_icon_id, R8)               # 2048 icon ID
    c.bra_a(p.g2048_menu_id_hook + 8)
    c.label("mih_next")
    if menu_id_next is not None:
        c.bra_a(menu_id_next)
    else:
        c.bra_a(p.g2048_menu_id_hook + 8)

    c.label("menu_icon_hook")
    menu_ico_pc = c.pc
    c.hook(p.g2048_menu_ico_hook)           # replaces ec6f cfe7 ec02 (6 bytes)
    c.cmp(menu_icon_id, R14)
    c.beq("mico_draw_2048")
    if menu_ico_next is not None:
        c.bra_a(menu_ico_next)
    else:
        c.mov_l(ind(R6), R15)
        c.mov_b(R14, R7)
        c.mov_l(ind(R0), R2)
        c.bra_a(p.g2048_menu_ico_hook + 6)

    c.label("mico_draw_2048")
    # R10 = slot, [R0] = selected slot, R6 = &slot_rects, R13 = rect_table_base
    # Use R7 = theme_is_dark (0 or 1); R9 = is_selected (0 or 1)
    c.mov_l(ind(R0), R2)
    c.cmp(R2, R10)
    c.sceq_l(R9)                            # R9 = (R10 == [R0]) ? 1 : 0
    c.mov_l(p.theme_ram, R1)
    c.movu_b(ind(R1), R7)                   # R7 = 0 (light) or !=0 (dark)

    # 1) Decode & optionally border 106x55 icon, blit at [R6] rect
    c.mov_l(ind(R6), R15)
    c.shll(3, R15)
    c.add(R13, R15)                         # R15 = R13 + ([R6] << 3)
    c.mov_w(ind(R15), R1)
    c.mov_w(R1, disp(R0, 16))               # 16[R0] = x
    c.mov_w(disp(R15, 2), disp(R0, 18))     # 18[R0] = y
    c.mov_l(MENU_ICO_H, R1)
    c.mov_l(MENU_ICO_W, R2)
    c.mov_l(IDX_MENU_ICO_LIGHT, R4)
    c.cmp(0, R7)
    c.beq("mico_ico_th")
    c.mov_l(IDX_MENU_ICO_DARK, R4)
    c.label("mico_ico_th")
    c.call(decode_idx_pc)
    c.cmp(0, R9)
    c.beq("mico_ico_blit")
    c.mov_l(0, R1)
    c.mov_l(MENU_SEL_BLUE_LIGHT, R2)
    c.cmp(0, R7)
    c.beq("mico_ico_bcol")
    c.mov_l(MENU_SEL_BLUE_DARK, R2)
    c.label("mico_ico_bcol")
    c.call(border_pc)
    c.label("mico_ico_blit")
    c.mov_l(MENU_ICO_H, R1)
    c.mov_l(MENU_ICO_W, R2)
    c.add(16, R0, R3)                       # R3 = R0 + 16
    c.mov_l(SCRATCHPAD, R4)
    c.call(p.fn_11023d)

    # 2) Decode & optionally border 106x24 label, blit at 4[R6] rect
    c.mov_l(disp(R6, 4), R15)
    c.shll(3, R15)
    c.add(R13, R15)                         # R15 = R13 + (4[R6] << 3)
    c.mov_w(ind(R15), R1)
    c.mov_w(R1, disp(R0, 16))               # 16[R0] = x
    c.mov_w(disp(R15, 2), disp(R0, 18))     # 18[R0] = y
    c.mov_l(MENU_LBL_H, R1)
    c.mov_l(MENU_LBL_W, R2)
    c.mov_l(IDX_MENU_LBL_LIGHT, R4)
    c.cmp(0, R7)
    c.beq("mico_lbl_th")
    c.mov_l(IDX_MENU_LBL_DARK, R4)
    c.label("mico_lbl_th")
    c.call(decode_idx_pc)
    c.cmp(0, R9)
    c.beq("mico_lbl_blit")
    c.mov_l(1, R1)
    c.mov_l(MENU_SEL_BLUE_LIGHT, R2)
    c.cmp(0, R7)
    c.beq("mico_lbl_bcol")
    c.mov_l(MENU_SEL_BLUE_DARK, R2)
    c.label("mico_lbl_bcol")
    c.call(border_pc)
    c.label("mico_lbl_blit")
    c.mov_l(MENU_LBL_H, R1)
    c.mov_l(MENU_LBL_W, R2)
    c.add(16, R0, R3)                       # R3 = R0 + 16
    c.mov_l(SCRATCHPAD, R4)
    c.call(p.fn_11023d)
    c.bra_a(p.fn_12e1b9)

    # =========================================================================
    # 7. Hook keypad scan loop
    # =========================================================================
    c.label("key_hook")
    key_hook_pc = c.pc
    c.hook(p.g2048_key_hook)
    c.mov_l(ACTIVE, R6)
    c.movu_b(ind(R6), R14)
    c.cmp(0, R14)
    c.bne("kh_playing", wide=True)

    c.mov_l(p.ram_screen, R6)
    c.movu_w(ind(R6), R14)
    c.cmp(1, R14)
    c.bne("kh_normal")
    c.mov_l(p.ram_menu_idx, R6)
    c.movu_w(ind(R6), R14)
    c.cmp(menu_slot, R14)
    c.bne("kh_normal")
    c.mov_l(key_scan_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)
    c.beq("kh_normal")
    c.mov_l(key_prev_row1, R6)
    c.movu_b(ind(R6), R14)
    c.btst(1, R14)
    c.bne("kh_normal")

    # Launch 2048!
    c.mov_l(ACTIVE, R6)
    c.mov_b(1, ind(R6))
    c.mov_l(key_scan_base, R6)
    c.mov_l(PREV_KEYS, R7)
    c.mov_l(ind(R6), R14)
    c.mov_l(R14, ind(R7))
    c.pushm(R1, R5)
    c.call(init_pc)
    c.call(p.fn_89b03)
    c.call(p.ss_backlight)
    c.popm(R1, R5)
    c.bra("kh_swallow", wide=True)

    c.label("kh_normal")
    if key_hook_next is not None:
        c.bra_a(key_hook_next)
    else:
        c.mov_l(p.g2048_key_ram, R6)
        c.bra_a(p.g2048_key_hook + 6)

    c.label("kh_playing")
    c.mov_l(RNG, R6)
    c.mov_l(ind(R6), R14)
    c.add(1, R14)
    c.mov_l(R14, ind(R6))
    c.pushm(R1, R5)
    c.mov_l(key_scan_base, R6)
    c.mov_l(PREV_KEYS, R7)

    # Any front-panel key rising edge refreshes the LCD backlight auto-off timer.
    c.mov_l(ind(R6), R1)
    c.mov_l(ind(R7), R2)
    c.not_(R2)
    c.and_(R2, R1)
    c.cmp(0, R1)
    c.beq("kh_no_bl_wake")
    c.call(p.ss_backlight)
    c.label("kh_no_bl_wake")

    # Row 1: LEFT (bit 1), MENU (bit 2 -> New game)
    c.movu_b(ind(R6), R1)
    c.movu_b(ind(R7), R2)
    c.mov_b(R1, ind(R7))
    c.not_(R2)
    c.and_(R2, R1)
    c.btst(2, R1)
    c.beq("kh_chk_left")
    c.call(init_pc)
    c.call(p.fn_89b03)
    c.bra("kh_done_keys", wide=True)

    c.label("kh_chk_left")
    c.btst(1, R1)
    c.beq("kh_row2")
    c.mov_l(0, R1)
    c.call(move_pc)
    c.call(p.fn_89b03)
    c.bra("kh_done_keys", wide=True)

    # Row 2: DOWN (bit 0), UP (bit 2)
    c.label("kh_row2")
    c.movu_b(disp(R6, 1), R1)
    c.movu_b(disp(R7, 1), R2)
    c.mov_b(R1, disp(R7, 1))
    c.not_(R2)
    c.and_(R2, R1)
    c.btst(0, R1)
    c.beq("kh_chk_up")
    c.mov_l(3, R1)
    c.call(move_pc)
    c.call(p.fn_89b03)
    c.bra("kh_done_keys")

    c.label("kh_chk_up")
    c.btst(2, R1)
    c.beq("kh_row3")
    c.mov_l(2, R1)
    c.call(move_pc)
    c.call(p.fn_89b03)
    c.bra("kh_done_keys")

    # Row 3: RIGHT (bit 1), V_MHZ / VFO (bit 2 -> Exit)
    c.label("kh_row3")
    c.movu_b(disp(R6, 2), R1)
    c.movu_b(disp(R7, 2), R2)
    c.mov_b(R1, disp(R7, 2))
    c.not_(R2)
    c.and_(R2, R1)
    c.btst(2, R1)
    c.beq("kh_chk_right")
    c.mov_l(ACTIVE, R6)
    c.mov_b(0, ind(R6))
    c.call(p.fn_89b03)
    c.bra("kh_done_keys")

    c.label("kh_chk_right")
    c.btst(1, R1)
    c.beq("kh_done_keys")
    c.mov_l(1, R1)
    c.call(move_pc)
    c.call(p.fn_89b03)

    c.label("kh_done_keys")
    for fn_pc in on_activity_fns or ():
        c.call(fn_pc)
    c.popm(R1, R5)

    c.label("kh_swallow")
    c.mov_l(key_scan_base, R6)
    c.mov_l(key_prev_base, R7)
    c.mov_l(ind(R6), R14)
    c.mov_l(R14, ind(R7))
    c.popm(R6, R10)
    c.rts()

    # =========================================================================
    # 8. LCD compare & render hooks (chained via generic next-handler vectors)
    # =========================================================================
    c.label("lcd_cmp_hook")
    lcd_cmp_pc = c.pc
    rx[p.ss_lcd_cmp : p.ss_lcd_cmp + 4] = branch(p.ss_lcd_cmp, lcd_cmp_pc, 5)
    c.mov_l(ACTIVE, R14)
    c.movu_b(ind(R14), R15)
    c.movu_b(disp(R14, 3), R5)
    c.cmp(R5, R15)
    c.bne("lc_changed")
    c.cmp(0, R15)
    c.beq("lc_chain_next")
    c.movu_b(disp(R14, 2), R15)
    c.movu_b(disp(R14, 1), R5)
    c.cmp(R5, R15)
    c.bne("lc_changed")
    c.label("lc_chain_next")
    c.bra_a(lcd_cmp_next)
    c.label("lc_changed")
    c.mov_l(1, R1)
    c.rts()

    c.label("lcd_draw_hook")
    lcd_draw_pc = c.pc
    c.hook(p.ss_lcd_draw)
    c.mov_l(ACTIVE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(0, R15)
    c.bne("ld_game")
    c.mov_l(LAST_ACTIVE, R1)
    c.movu_b(ind(R1), R2)
    c.cmp(0, R2)
    c.beq("ld_chain_next")
    c.mov_b(0, ind(R1))
    c.mov_l(0xFFFF, R8)
    c.mov_l(R8, R1)
    c.call(p.fn_12d808)
    c.movu_b(R7, R14)
    c.label("ld_chain_next")
    if lcd_draw_next is not None:
        c.bra_a(lcd_draw_next)
    else:
        c.mov_l(p.ss_lcd_draw_imm, R15)
        c.bra_a(p.ss_lcd_draw + 6)

    c.label("ld_game")
    c.mov_l(LAST_ACTIVE, R1)
    c.movu_b(ind(R1), R2)
    c.cmp(0, R2)
    c.beq("ld_do_draw")
    c.mov_l(SEQ, R2)
    c.movu_b(ind(R2), R2)
    c.mov_l(DRAWN_SEQ, R1)
    c.movu_b(ind(R1), R3)
    c.cmp(R2, R3)
    c.bne("ld_do_draw")
    c.bra_a(p.fn_12b91b)
    c.label("ld_do_draw")
    c.mov_l(LAST_ACTIVE, R1)
    c.mov_b(1, ind(R1))
    c.mov_l(SEQ, R2)
    c.movu_b(ind(R2), R2)
    c.mov_l(DRAWN_SEQ, R1)
    c.mov_b(R2, ind(R1))
    c.mov_l(0xFFFF, R1)
    c.call(p.fn_12d808)
    c.call(render_pc)
    c.bra_a(p.fn_12b91b)

    # =========================================================================
    # 9. Startup state clear (36 bytes = 9 words at GSTATE)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc

    def _clear_state() -> None:
        c.mov_l(gstate, R14)
        c.mov_l(0, R15)
        for off in range(0, GSTATE_SIZE, 4):
            c.mov_l(R15, disp(R14, off))

    c.startup(p, startup_next, _clear_state)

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
        "startup_pc": startup_pc,
        "lcd_cmp_pc": lcd_cmp_pc,
        "lcd_draw_pc": lcd_draw_pc,
        "key_hook_pc": key_hook_pc,
        "menu_id_check_pc": menu_id_check_pc,
        "menu_ico_pc": menu_ico_pc,
    }


def install_bundle(ctx: hub.BundleContext) -> None:
    """Install dual-theme 2048 via App Hub: code in comp1, RGB565 sprites in comp4 NOR."""
    p = ctx.profile
    app_id = ctx.alloc_app_id()
    code_off = ctx.alloc_code(GAME_CODE_RESERVE, "game_2048")
    ram_addr = ctx.alloc_ram_state(GSTATE_SIZE, "game_2048")

    # Pack PackBits16 indexed sprites with NorResHeader into component4.bin
    labels = ctx.app_labels.get("game_2048")
    extra_sidebar: list[bytes] | None = None
    if labels:
        from tools.apps import zh_cn

        translated = {k.decode("ascii"): firmware_text.decode_text(v, ctx.zh_mapping) for k, v in labels.items()}
        extra_sidebar = [image_to_rgb565_be(im) for im in localized_sidebar(translated, zh_cn.DEFAULT_FONT)]
    sprites = build_sprites(extra_sidebar=extra_sidebar)
    nor_blob = hub.pack_nor_resource(
        app_id,
        RES_VER,
        sprites,
        theme_stride=0,
        flags=hub.NOR_FLAG_PACKBITS16,
    )
    nor_va, nor_size = ctx.alloc_nor(nor_blob, "game_2048")
    sprite_va = nor_va + hub.NOR_RES_HDR_SIZE

    # Allocate composable Main MENU (menu[0]) Page 2 slot (right of sd_loader when both installed)
    menu_slot, menu_icon_id = ctx.alloc_main_menu_slot("game_2048")

    # Direction table at DIR_TABLE_OFF (16 B)
    if ctx.comp1[DIR_TABLE_OFF : DIR_TABLE_OFF + 16].strip(b"\xff"):
        raise ValueError("Hub direction table area occupied")
    dirs = [
        (0, 4, 1, 0),      # 0: LEFT
        (3, 4, -1, 0),     # 1: RIGHT
        (0, 1, 4, 0),      # 2: UP
        (12, 1, -4, 0),    # 3: DOWN
    ]
    for i, (s, rs, cs, pad) in enumerate(dirs):
        pack_into(">BbbB", ctx.comp1, DIR_TABLE_OFF + i * 4, s, rs, cs, pad)

    rx = bytearray(dat.word_swap(ctx.comp1))
    info = install(
        rx,
        code_off=code_off,
        sprite_va=sprite_va,
        ram_base=ram_addr,
        menu_slot=menu_slot,
        menu_icon_id=menu_icon_id,
        main_menu_count=ctx.main_menu_count,
        menu_id_next=ctx.main_menu_id_next,
        menu_ico_next=ctx.main_menu_ico_next,
        localized=bool(labels),
        profile=p,
        startup_next=ctx.startup_next,
        lcd_cmp_next=ctx.lcd_cmp_next,
        lcd_draw_next=ctx.lcd_draw_next,
        key_hook_next=ctx.key_hook_next,
        on_activity_fns=ctx.on_activity_fns,
    )
    ctx.startup_next = info["startup_pc"]
    ctx.lcd_cmp_next = info["lcd_cmp_pc"]
    ctx.lcd_draw_next = info["lcd_draw_pc"]
    ctx.key_hook_next = info["key_hook_pc"]
    ctx.main_menu_id_next = info["menu_id_check_pc"]
    ctx.main_menu_ico_next = info["menu_ico_pc"]
    ctx.comp1[:] = dat.word_swap(rx)

    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=hub.FLAG_MAIN_MENU | hub.FLAG_DUAL_THEME | hub.FLAG_USES_SCRATCHPAD,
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
        f"2048 (App Hub): comp1 code={info['code_bytes']} B @ {BASE + code_off:#010x}, "
        f"comp4 NOR={nor_size} B @ {nor_va:#010x} (sprites @ {sprite_va:#010x}), "
        f"RAM state={GSTATE_SIZE} B @ {ram_addr:#x}"
    )


if __name__ == "__main__":
    import argparse
    from tools.analysis.paths import BUILD

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=Path("52E127.dat"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    hub.build_bundle_dat(
        args.out or BUILD / "bundles" / f"{args.base.stem}-game2048.dat",
        hub.resolve_modules(["screensaver", "mem_scope", "game_2048"]),
        base_dat=args.base,
    )
