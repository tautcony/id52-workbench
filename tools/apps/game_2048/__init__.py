"""ID-52E RX71M 2048 game (supports v1.22 / v1.23 / v1.25 / v1.26 / v1.27).

Loads Light & Dark PNG icons, tiles, digits, and UI cards from
`tools/apps/game_2048/assets/{light,dark}/*.png`. To regenerate PNGs, run:
    python3 -m tools.apps.game_2048.generate_assets
"""

from __future__ import annotations

from pathlib import Path
from struct import pack, pack_into

from PIL import Image

from tools._id52 import dat, text as firmware_text
from tools.analysis.paths import PROBES
from tools.apps import app_hub as hub
from tools.apps import fw_resolve
from tools.apps import screensaver as ss
from tools.apps.game_2048.generate_assets import ASSETS_DIR, localized_sidebar
from tools.apps.screensaver import BASE, Code, branch, mov
from tools.apps.screensaver.extract_assets import image_to_rgb565_be

# App identity & memory layout:
APP_ID = 3
APP_VER = 0x00020000        # v2.0.0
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
PREV_KEYS = GSTATE + 28     # 4 bytes: previous scan rows
BEST = GSTATE + 32          # u32 big-endian session best score
GSTATE_SIZE = 36

# Per-theme sprite geometry & relative offsets (identical layout for Light & Dark)
TILE_SIZE = 52
TILE_BYTES = TILE_SIZE * TILE_SIZE * 2           # 5,408 B per tile
NUM_TILES = 12                                   # empty, 2, 4, ..., 2048
DIGIT_W, DIGIT_H = 11, 18
DIGIT_BYTES = DIGIT_W * DIGIT_H * 2              # 396 B per digit
CANVAS_W, CANVAS_H = 320, 20
CANVAS_BYTES = CANVAS_W * CANVAS_H * 2           # 12,800 B (tiled 14x -> 320x280)
BRD_H_W, BRD_H_H = 220, 6
BRD_H_BYTES = BRD_H_W * BRD_H_H * 2              # 2,640 B
BRD_V_W, BRD_V_H = 6, 208
BRD_V_BYTES = BRD_V_W * BRD_V_H * 2              # 2,496 B
TITLE_W, TITLE_H = 80, 36
TITLE_BYTES = TITLE_W * TITLE_H * 2              # 5,760 B
CARD_W, CARD_H = 76, 46
CARD_BYTES = CARD_W * CARD_H * 2                 # 6,992 B
BTN_W, BTN_H = 76, 28
BTN_BYTES = BTN_W * BTN_H * 2                    # 4,256 B
HINT_W, HINT_H = 76, 18
HINT_BYTES = HINT_W * HINT_H * 2                 # 2,736 B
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
MENU_THEME_STRIDE = 2 * (MENU_ICO_BYTES + MENU_LBL_BYTES)  # 33,496 B (Light menu -> Dark menu)
TOTAL_SPRITE_BYTES = TH_MENU_ICO_NORM + 2 * MENU_THEME_STRIDE  # 185,656 B

OUT = PROBES / "127/game2048"

rgb888_to_rgb565_be = image_to_rgb565_be

# Ordered sprite manifest matching the binary layout in component4 NOR:
#   [0 .. TH_MENU_ICO_NORM)          : Light in-game UI (32 sprites, 118,664 B)
#   [TH_MENU_ICO_NORM .. +33,496 B)  : Light Main MENU icon & label (4 sprites)
#   [+33,496 B .. +66,992 B)         : Dark Main MENU icon & label (4 sprites)
_GAME_UI_FILES: list[tuple[str, tuple[int, int]]] = [
    *[(f"tile_{i}.png", (TILE_SIZE, TILE_SIZE)) for i in range(NUM_TILES)],
    *[(f"digit_{ch}.png", (DIGIT_W, DIGIT_H)) for ch in "0123456789"],
    ("canvas.png", (CANVAS_W, CANVAS_H)),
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
    ("menu_icon_sel.png", (MENU_ICO_W, MENU_ICO_H)),
    ("menu_label_norm.png", (MENU_LBL_W, MENU_LBL_H)),
    ("menu_label_sel.png", (MENU_LBL_W, MENU_LBL_H)),
]


def _load_png_list(folder: Path, files: list[tuple[str, tuple[int, int]]]) -> bytes:
    if not folder.is_dir():
        raise FileNotFoundError(
            f"Missing 2048 assets directory {folder}. "
            "Run `python3 -m tools.apps.game_2048.generate_assets` to generate them."
        )
    buf = bytearray()
    for fname, expected_size in files:
        p = folder / fname
        if not p.exists():
            raise FileNotFoundError(f"Missing 2048 sprite {p}")
        with Image.open(p) as img:
            if img.size != expected_size:
                raise ValueError(f"Sprite {p} size {img.size} != expected {expected_size}")
            buf.extend(image_to_rgb565_be(img))
    return bytes(buf)


def build_sprites(assets_dir: Path = ASSETS_DIR) -> bytes:
    """Load Light in-game UI + Light & Dark Main MENU icons/labels from local PNGs."""
    data = (
        _load_png_list(assets_dir / "light", _GAME_UI_FILES + _MENU_FILES)
        + _load_png_list(assets_dir / "dark", _MENU_FILES)
    )
    assert len(data) == TOTAL_SPRITE_BYTES, f"sprite size {len(data)} != {TOTAL_SPRITE_BYTES}"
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


def install(
    rx: bytearray,
    *,
    code_off: int,
    sprite_va: int,
    localized: bool = False,
    profile: fw_resolve.FirmwareProfile | None = None,
    startup_next: int | None = None,
    lcd_cmp_next: int | None = None,
    lcd_draw_next: int | None = None,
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
    c.call(p.fn_11023d)
    c.emit("7eb5")                          # POP R5
    c.emit("7188f5 6015 6105")              # x -= 11 ; R5-- ; CMP #0, R5
    c.jump(0x21, "d5_loop")
    c.emit("6240 6f68 02")                  # ADD #4, R0 ; POPM R6-R8 ; RTS

    # =========================================================================
    # 5. render_2048() -- full 2048.io dual-theme UI via fn_11023d
    # =========================================================================
    c.label("render_2048")
    render_pc = c.pc
    c.emit("6e6a")                          # PUSHM R6-R10
    c.emit("6040")                          # SUB #4, R0 (Point {u16 x, u16 y})

    # In-game UI uses Light sprites; Main MENU icon adapts to Light/Dark.
    c.emit(mov(10, SPRITE_BASE))

    # 1) Fill 320x280 canvas using 14 strips of 320x20 (y = 0, 20, ..., 260)
    c.emit("6606")                          # R6 = y = 0
    c.label("rd_bg_loop")
    c.emit("6601 d301 900e")                # x=0, y=R6 (MOV.W R6, 2[R0])
    c.emit("754114 fb2a4001 ef03")          # h=20, w=320 (0x0140), R3=R0
    c.emit(mov(4, TH_CANVAS), "4ba4")       # R4 = theme_base + TH_CANVAS
    c.call(p.fn_11023d)
    c.emit("716614 fb1a1801 4716")          # R6 += 20 ; CMP #280 (0x0118), R6
    c.jump(0x23, "rd_bg_loop")

    # 2) Left sidebar static cards (Title, SCORE card, BEST card, MENU New pill, VFO Exit hint)
    def blit_const(x: int, y: int, w: int, h: int, rel_off: int) -> None:
        # Set Point.x and Point.y
        c.emit(mov(1, x) if x >= 16 else f"66{x:x}1", "d301")
        c.emit(mov(1, y) if y >= 16 else f"66{y:x}1", "9009")
        c.emit(mov(1, h) if h >= 256 else f"7541{h:02x}")
        c.emit(mov(2, w) if w >= 256 else f"7542{w:02x}")
        c.emit("ef03", mov(4, rel_off), "4ba4")
        c.call(p.fn_11023d)

    blit_const(6, 30, TITLE_W, TITLE_H, TH_TITLE)
    if localized:
        c.emit(mov(1, p.settings_base + 0x1AAF), "5811 6101")
        c.jump(0x20, "sidebar_ready")
        c.emit(mov(10, SPRITE_BASE + TOTAL_SPRITE_BYTES - TH_SCORE_CARD))
        c.label("sidebar_ready")
    blit_const(8, 76, CARD_W, CARD_H, TH_SCORE_CARD)
    blit_const(8, 130, CARD_W, CARD_H, TH_BEST_CARD)
    blit_const(8, 188, BTN_W, BTN_H, TH_NEW_BTN)
    blit_const(8, 224, HINT_W, HINT_H, TH_EXIT_HINT)

    if localized:
        c.emit(mov(10, SPRITE_BASE))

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
    c.call(p.fn_11023d)
    c.emit("6217 6147")
    c.jump(0x23, "rd_col_loop")
    c.emit("6216 6146")
    c.jump(0x23, "rd_row_loop")

    c.emit("6240 6f6a 02")                  # ADD #4, R0 ; POPM R6-R10 ; RTS

    # =========================================================================
    # 6. Main MENU Page 2 hooks (with Light/Dark theme auto-switching):
    # =========================================================================
    rx[p.g2048_menu_cnt : p.g2048_menu_cnt + 2] = bytes.fromhex("66bf")      # mov.l #11, r15
    rx[p.g2048_menu_rwrap : p.g2048_menu_rwrap + 2] = bytes.fromhex("61a3")  # cmp #10, r3
    rx[p.g2048_menu_lwrap : p.g2048_menu_lwrap + 2] = bytes.fromhex("66a4")  # mov.l #10, r4

    c.label("menu_id_hook")
    rx[p.g2048_menu_id_hook : p.g2048_menu_id_hook + 8] = branch(p.g2048_menu_id_hook, c.pc) + b"\x03\x03\x03\x03"
    c.emit("ec78 621e 6215 5888")           # R8 = byte[[R7]], R14++, R5++
    c.emit("61be")                          # CMP #11, R14 (was item index 10?)
    c.jump(0x21, "mih_ret")
    c.emit("66b8")                          # MOV.L #11, R8 (2048 icon ID)
    c.label("mih_ret")
    c.emit(branch(c.pc, p.g2048_menu_id_hook + 8))

    c.label("menu_icon_hook")
    c.hook(p.g2048_menu_ico_hook)           # replaces ec6f cfe7 ec02 (6 bytes)
    c.emit("61be")                          # CMP #11, R14 (icon ID == 11?)
    c.jump(0x20, "mico_draw_2048")
    c.emit("ec6f cfe7 ec02")
    c.emit(branch(c.pc, p.g2048_menu_ico_hook + 6))

    c.label("mico_draw_2048")
    # R10 = slot, [R0] = selected slot, R6 = &slot_rects, R13 = rect_table_base
    # Use R7 = theme_base (R7, R9, R14, R15 are scratch)
    c.emit("ec02 472a fcdb90")              # R9 = (R10 == [R0]) ? 1 : 0
    c.emit(mov(7, SPRITE_BASE))
    c.emit(mov(1, p.theme_ram), "5811 6101")
    c.jump(0x20, "mico_th_ok")
    c.emit(mov(1, MENU_THEME_STRIDE), "4b17")    # R7 += MENU_THEME_STRIDE (Dark menu icon)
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
    c.call(p.fn_11023d)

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
    c.call(p.fn_11023d)
    c.emit(branch(c.pc, p.fn_12e1b9))

    # =========================================================================
    # 7. Hook keypad scan loop
    # =========================================================================
    c.label("key_hook")
    c.hook(p.g2048_key_hook)
    c.emit(mov(6, ACTIVE), "586e 610e")
    c.jw("bne", "kh_playing")

    c.emit(mov(6, p.ram_screen), "5c6e 611e")
    c.jump(0x21, "kh_normal")
    c.emit(mov(6, p.ram_menu_idx), "5c6e 61ae")
    c.jump(0x21, "kh_normal")
    c.emit(mov(6, key_scan_row1), "586e 7c1e")
    c.jump(0x20, "kh_normal")
    c.emit(mov(6, key_prev_row1), "586e 7c1e")
    c.jump(0x21, "kh_normal")

    # Launch 2048!
    c.emit(mov(6, ACTIVE), "f86401")
    c.emit(mov(6, key_scan_base), mov(7, PREV_KEYS), "ec6e e37e")
    c.emit("6e15")
    c.call(init_pc)
    c.call(p.fn_89b03)
    c.call(p.ss_backlight)
    c.emit("6f15")
    c.jw("bra", "kh_swallow")

    c.label("kh_normal")
    c.emit(mov(6, p.g2048_key_ram))
    c.emit(branch(c.pc, p.g2048_key_hook + 6))

    c.label("kh_playing")
    c.emit(mov(6, RNG), "ec6e 621e e36e")
    c.emit("6e15")
    c.emit(mov(6, key_scan_base), mov(7, PREV_KEYS))

    # Any front-panel key rising edge refreshes the LCD backlight auto-off timer.
    c.emit("ec61 ec72 7e02 5321 6101")
    c.jump(0x20, "kh_no_bl_wake")
    c.call(p.ss_backlight)
    c.label("kh_no_bl_wake")

    # Row 1: LEFT (bit 1), MENU (bit 2 -> New game)
    c.emit("5861 5872 c371 7e02 5321")
    c.emit("7c21")
    c.jump(0x20, "kh_chk_left")
    c.call(init_pc)
    c.call(p.fn_89b03)
    c.jw("bra", "kh_done_keys")

    c.label("kh_chk_left")
    c.emit("7c11")
    c.jump(0x20, "kh_row2")
    c.emit("6601")
    c.call(move_pc)
    c.call(p.fn_89b03)
    c.jw("bra", "kh_done_keys")

    # Row 2: DOWN (bit 0), UP (bit 2)
    c.label("kh_row2")
    c.emit("596101 597201 c77101 7e02 5321")
    c.emit("7c01")
    c.jump(0x20, "kh_chk_up")
    c.emit("6631")
    c.call(move_pc)
    c.call(p.fn_89b03)
    c.jump(0x2E, "kh_done_keys")

    c.label("kh_chk_up")
    c.emit("7c21")
    c.jump(0x20, "kh_row3")
    c.emit("6621")
    c.call(move_pc)
    c.call(p.fn_89b03)
    c.jump(0x2E, "kh_done_keys")

    # Row 3: RIGHT (bit 1), V_MHZ / VFO (bit 2 -> Exit)
    c.label("kh_row3")
    c.emit("596102 597202 c77102 7e02 5321")
    c.emit("7c21")
    c.jump(0x20, "kh_chk_right")
    c.emit(mov(6, ACTIVE), "f86400")
    c.call(p.fn_89b03)
    c.jump(0x2E, "kh_done_keys")

    c.label("kh_chk_right")
    c.emit("7c11")
    c.jump(0x20, "kh_done_keys")
    c.emit("6611")
    c.call(move_pc)
    c.call(p.fn_89b03)

    c.label("kh_done_keys")
    for fn_pc in on_activity_fns or ():
        c.call(fn_pc)
    c.emit("6f15")

    c.label("kh_swallow")
    c.emit(mov(6, key_scan_base), mov(7, key_prev_base), "ec6e e37e")
    c.emit("6f6a 02")

    # =========================================================================
    # 8. LCD compare & render hooks (chained via generic next-handler vectors)
    # =========================================================================
    c.label("lcd_cmp_hook")
    lcd_cmp_pc = c.pc
    rx[p.ss_lcd_cmp : p.ss_lcd_cmp + 4] = branch(p.ss_lcd_cmp, lcd_cmp_pc, 5)
    c.emit(mov(14, ACTIVE), "58ef 59e503 475f")
    c.jump(0x21, "lc_changed")
    c.emit("610f")
    c.jump(0x20, "lc_chain_next")
    c.emit("59ef02 59e501 475f")
    c.jump(0x21, "lc_changed")
    c.label("lc_chain_next")
    c.emit(branch(c.pc, lcd_cmp_next))
    c.label("lc_changed")
    c.emit("6611 02")

    c.label("lcd_draw_hook")
    lcd_draw_pc = c.pc
    rx[p.ss_lcd_draw : p.ss_lcd_draw + 6] = branch(p.ss_lcd_draw, lcd_draw_pc) + b"\x03\x03"
    c.emit(mov(15, ACTIVE), "58ff 610f")
    c.jump(0x21, "ld_game")
    c.emit(mov(1, LAST_ACTIVE), "5812 6102")
    c.jump(0x20, "ld_chain_next")
    c.emit("f81400", mov(8, 0xFFFF), "ef81")
    c.call(p.fn_12d808)
    c.emit("5b7e")
    c.label("ld_chain_next")
    if lcd_draw_next is not None:
        c.emit(branch(c.pc, lcd_draw_next))
    else:
        c.emit(mov(15, p.ss_lcd_draw_imm))
        c.emit(branch(c.pc, p.ss_lcd_draw + 6))

    c.label("ld_game")
    c.emit(mov(1, LAST_ACTIVE), "5812 6102")
    c.jump(0x20, "ld_do_draw")
    c.emit(mov(2, SEQ), "5822", mov(1, DRAWN_SEQ), "5813 4723")
    c.jump(0x21, "ld_do_draw")
    c.emit(branch(c.pc, p.fn_12b91b))
    c.label("ld_do_draw")
    c.emit(mov(1, LAST_ACTIVE), "f81401")
    c.emit(mov(2, SEQ), "5822", mov(1, DRAWN_SEQ), "c312")
    c.emit(mov(1, 0xFFFF))
    c.call(p.fn_12d808)
    c.call(render_pc)
    c.emit(branch(c.pc, p.fn_12b91b))

    # =========================================================================
    # 9. Startup state clear (36 bytes = 9 words at GSTATE)
    # =========================================================================
    c.label("startup_clr")
    startup_pc = c.pc
    stores = [bytes([0xE7, 0xEF, i]) for i in range(1, GSTATE_SIZE // 4)]
    c.startup(p, startup_next, mov(14, GSTATE), "660f e3ef", *stores)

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
    }


def install_bundle(ctx: hub.BundleContext) -> None:
    """Install dual-theme 2048 via App Hub: code in comp1, RGB565 sprites in comp4 NOR."""
    p = ctx.profile
    app_id = ctx.alloc_app_id()
    code_off = ctx.alloc_code(GAME_CODE_RESERVE, "game_2048")
    ram_addr = ctx.alloc_ram_state(GSTATE_SIZE, "game_2048")
    assert ram_addr == GSTATE, f"Expected GSTATE {GSTATE:#x}, got {ram_addr:#x}"

    # Pack Light + Dark dual-theme RGB565 sprites with NorResHeader into component4.bin
    sprites = build_sprites()
    labels = ctx.app_labels.get("game_2048")
    if labels:
        translated = {k.decode("ascii"): firmware_text.decode_text(v, ctx.zh_mapping) for k, v in labels.items()}
        font_path = hub.zh_build.ROOT / "assets/fonts/NotoSansSC-Regular.otf"
        sidebar = b"".join(image_to_rgb565_be(im) for im in localized_sidebar(translated, font_path))
        assert len(sidebar) == TH_MENU_ICO_NORM - TH_SCORE_CARD
        sprites += sidebar
    nor_blob = hub.pack_nor_resource(
        app_id,
        RES_VER,
        sprites,
        theme_stride=MENU_THEME_STRIDE,
        flags=hub.NOR_FLAG_RGB565_DIRECT,
    )
    nor_va, nor_size = ctx.alloc_nor(nor_blob, "game_2048")
    sprite_va = nor_va + hub.NOR_RES_HDR_SIZE

    # Relocate Main MENU (menu[0]) item list and add 11th entry (Page 2 slot 1)
    orig_menu0 = bytes(ctx.comp1[p.menu0_items : p.menu0_items + 30])
    new_menu0 = orig_menu0 + pack(">BH", 1, 30)
    if ctx.comp1[DIR_TABLE_OFF : MENU0_ITEMS_OFF + len(new_menu0)].strip(b"\xff"):
        raise ValueError("Hub data area occupied")
    ctx.comp1[MENU0_ITEMS_OFF : MENU0_ITEMS_OFF + len(new_menu0)] = new_menu0
    pack_into(">B3xI", ctx.comp1, p.menu_tbl, 11, BASE + MENU0_ITEMS_OFF)

    # Direction table at DIR_TABLE_OFF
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
        localized=bool(labels),
        profile=p,
        startup_next=ctx.startup_next,
        lcd_cmp_next=ctx.lcd_cmp_next,
        lcd_draw_next=ctx.lcd_draw_next,
        on_activity_fns=ctx.on_activity_fns,
    )
    ctx.startup_next = info["startup_pc"]
    ctx.lcd_cmp_next = info["lcd_cmp_pc"]
    ctx.lcd_draw_next = info["lcd_draw_pc"]
    ctx.comp1[:] = dat.word_swap(rx)

    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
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
        f"2048 (App Hub): comp1 code={info['code_bytes']} B @ {BASE + code_off:#010x}, "
        f"comp4 NOR={nor_size} B @ {nor_va:#010x} (sprites @ {sprite_va:#010x}), "
        f"RAM state={GSTATE_SIZE} B @ {ram_addr:#x}"
    )


if __name__ == "__main__":
    hub.build_bundle_dat(
        OUT / "game2048.dat",
        hub.resolve_modules(["screensaver", "mem_scope", "game_2048"]),
    )
