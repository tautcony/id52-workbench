"""ID-52 NROM emulator for sd_loader."""

from tools.apps.rx_asm import R0, R1, R2, R3, R4, R5, R6, R7, R8, R9, R10, R11, R12, R13, R14, R15, RxAsm, disp, ind
from tools.apps.sd_loader import format as abi

from .bus import (
    CHR,
    CTRL,
    DIRTY_BANDS,
    MASK,
    MIRROR,
    PAD,
    SCROLL_X,
    SCROLL_Y,
    STATUS,
    emit_bus,
)
from .cpu import (
    ACTIVE_SPRITES,
    BANK,
    FAULT,
    HIGH,
    NT2,
    OAM,
    PATTERNS,
    PRG,
    PRG_CONTIG,
    SPLIT_STATE,
    TABLE_SIZE,
    VECTORS,
    emit_cpu,
)
from .video import LAST_X, PALETTE, emit_init_tables, emit_video

ROM_PATH = r"C:\ID-52\Apps\GAME.NES"
BSS_SIZE = PRG + 16384
KEYS, PENDING, BATCH, STOP = 236, 240, 244, 248
# Keyed by HostApiTable.fn_eeprom_read (unique across 1.22..1.27; invariant under ZH / App Hub patches).
# Tuple: (keys, sub_base, bce6, e82, ba64, be2a, fn_row, fn_sr, fn_req)
MATRIX_PROFILES = {
    0xFFF011DD: (0x4BE54, 0x4B250, 0x4BD1B, 0x44EBA, 0x4BA99, 0x4BE5F, 0xFFEBADCA, 0xFFF06EA0, 0xFFE9749F),  # 1.22
    0xFFF0143A: (0x4BE54, 0x4B250, 0x4BD1B, 0x44EBA, 0x4BA99, 0x4BE5F, 0xFFEBAF2E, 0xFFF070FD, 0xFFE975FA),  # 1.23
    0xFFF0197C: (0x4BE1A, 0x4B216, 0x4BCE1, 0x44E7E, 0x4BA5F, 0x4BE25, 0xFFEBB3BD, 0xFFF07606, 0xFFE979C0),  # 1.25
    0xFFF01A88: (0x4BE1F, 0x4B21A, 0x4BCE6, 0x44E82, 0x4BA64, 0x4BE2A, 0xFFEBB425, 0xFFF07712, 0xFFE979F3),  # 1.26
    0xFFF01A80: (0x4BE1F, 0x4B21A, 0x4BCE6, 0x44E82, 0x4BA64, 0x4BE2A, 0xFFEBB425, 0xFFF0770A, 0xFFE979F3),  # 1.27
}
BATCH_SIZE = 48
DRAW_EVERY = 2
assert BATCH_SIZE % (2 * DRAW_EVERY) == 0
TPU2_TCNT = 0x00088136
FRAME_TICKS = 14000  # ~15 ms/frame + batch return ≈ 60 Hz logic / 30+ fps display
FRAME_T0 = ACTIVE_SPRITES + 68
SCAN_STATE = FRAME_T0 + 4  # +0: prof_ptr, +4: cur_row (1..4), +8: issued (0/1), +12: &PENDING
assert SCAN_STATE + 16 <= 0x01000000
FD, OUT, OPEN = 4, 8, 12
REGS = 68
HEADER = 104
FRAMES = 112
APP_TITLE = "NES NROM"


def assemble(ro, b):
    buf = bytearray(abi.APP_ARENA_SIZE)
    c = RxAsm(buf, 0)
    data = bytearray(TABLE_SIZE)

    def string(s):
        ptr = ro + len(data)
        data.extend(s.encode() + b"\0")
        return ptr

    def profile_table():
        data.extend(bytes(-len(data) % 4))
        ptr = ro + len(data)
        for fn_eep, vals in MATRIX_PROFILES.items():
            for word in (fn_eep, *vals):
                data.extend(word.to_bytes(4, "big"))
        return ptr, len(MATRIX_PROFILES)

    def api(slot):
        c.mov_l(disp(R6, 0), R5)
        c.mov_l(disp(R5, slot), R5)
        c.jsr(R5)

    def begin(name):
        c.label(name)
        c.pushm(R6, R13)
        c.mov_l(b, R6)

    def end():
        c.popm(R6, R13)
        c.rts()

    def check(dest):
        c.cmp(0, R1)
        c.bne(dest, wide=True)

    def read(where, size, dest):
        c.mov_l(where, R2)
        c.mov_l(size, R3)
        c.call("read_rom")
        check(dest)

    begin("enter")
    c.mov_l(R1, disp(R6, 0))
    c.mov_l(string(ROM_PATH), R1)
    c.mov_l(0, R2)
    c.mov_l(b + FD, R3)
    c.mov_l(0, R4)
    api(abi.API_FN_FS_OPEN)
    check("missing")
    c.mov_l(1, R1)
    c.mov_l(R1, disp(R6, OPEN))
    read(b + HEADER, 16, "invalid")
    for off, mask, val in ((0, 0xFFFFFFFF, 0x4E45531A), (4, 0x00FFFCFF, 0x00010000)):
        c.mov_l(disp(R6, HEADER + off), R1)
        c.and_(mask, R1)
        c.cmp(val, R1)
        c.bne("invalid", wide=True)
    c.movu_b(disp(R6, HEADER + 6), R1)
    c.and_(1, R1)
    c.mov_l(R1, disp(R6, MIRROR))
    c.movu_b(disp(R6, HEADER + 4), R7)
    c.cmp(1, R7)
    c.beq("banks")
    c.cmp(2, R7)
    c.bne("invalid", wide=True)
    c.label("banks")
    c.mov_l(disp(R6, 0), R1)
    c.mov_l(disp(R1, abi.API_LCD_BUF_ADDR), R2)
    c.cmp(HIGH + 16384, R2)
    c.bne("invalid", wide=True)
    c.mov_l(NT2, R1)
    c.mov_l(0, R2)
    c.mov_l(320, R3)
    c.sstr_l()
    c.mov_l(0, disp(R6, SCROLL_Y))
    c.mov_l(0, disp(R6, FRAMES))
    c.mov_l(-1, disp(R6, DIRTY_BANDS))
    read(b + PRG, 16384, "invalid")
    c.cmp(2, R7)
    c.beq("upper")
    c.mov_l(b + PRG, R7)
    c.bra("vectors")
    c.label("upper")
    read(HIGH, 16384, "invalid")
    c.mov_l(HIGH, R7)
    c.label("vectors")
    c.mov_l(PRG_CONTIG, R1)
    c.mov_l(b + PRG, R2)
    c.mov_l(16384, R3)
    c.smovf()
    c.mov_l(R7, R2)
    c.mov_l(16384, R3)
    c.smovf()
    c.add(-0xC000, R7, R1)
    c.mov_l(R1, disp(R6, BANK))
    for off in (0, 2, 4):
        c.movu_w(disp(R7, 16378 + off), R1)
        c.mov_w(R1, disp(R6, VECTORS + off))
    read(PATTERNS, 8192, "short_chr")
    c.mov_l(PATTERNS, R1)
    c.mov_l(R1, disp(R6, CHR))
    emit_init_tables(c)
    c.mov_l(disp(R6, FD), R1)
    api(abi.API_FN_FS_CLOSE)
    check("invalid")
    c.mov_l(0, disp(R6, OPEN))
    c.mov_l(SCAN_STATE, R3)
    c.mov_l(0, disp(R3, 0))
    c.mov_l(1, disp(R3, 4))
    c.mov_l(0, disp(R3, 8))
    c.mov_l(b + PENDING, disp(R3, 12))
    c.mov_l(disp(R6, 0), R1)
    c.mov_l(disp(R1, abi.API_SIZE), R2)
    c.cmp(abi.API_FN_EEPROM_READ + 4, R2)
    c.bltu("prof_done")
    c.mov_l(disp(R1, abi.API_FN_EEPROM_READ), R1)
    prof_va, prof_cnt = profile_table()
    c.mov_l(prof_va, R2)
    c.mov_l(prof_cnt, R4)
    c.label("prof_loop")
    c.mov_l(ind(R2), R5)
    c.cmp(R5, R1)
    c.beq("prof_hit")
    c.add(40, R2)
    c.sub(1, R4)
    c.bne("prof_loop")
    c.bra("prof_done")
    c.label("prof_hit")
    c.add(4, R2)
    c.mov_l(disp(R2, 0), R4)
    c.mov_l(R4, disp(R6, KEYS))
    # Enable live 4-row matrix scan only when Sub-CPU status buffer is initialized (skips unbooted unit-test mocks).
    c.mov_l(disp(R2, 4), R4)
    c.movu_b(ind(R4), R4)
    c.cmp(0, R4)
    c.beq("prof_done")
    c.mov_l(R2, disp(R3, 0))
    c.call("poll_matrix")
    c.label("prof_done")
    c.mov_l(b + VECTORS + 2, R3)
    c.movu_b(disp(R3, 0), R1)
    c.movu_b(disp(R3, 1), R2)
    c.shll(8, R2)
    c.or_(R2, R1)
    c.mov_l(R1, disp(R6, REGS))
    for i, val in ((4, 253), (5, 36)):
        c.mov_l(val, R1)
        c.mov_l(R1, disp(R6, REGS + i * 4))
    c.bra("ok")
    for name, code in (("invalid", 2), ("missing", 3), ("short_chr", 4)):
        c.label(name)
        c.mov_l(code, R1)
        c.mov_l(R1, disp(R6, FAULT))
        c.bra("ok")
    c.label("ok")
    c.mov_l(0, R1)
    end()
    c.label("read_rom")
    c.push_l(R3)
    c.mov_l(disp(R6, FD), R1)
    c.mov_l(b + OUT, R4)
    api(abi.API_FN_FS_READ)
    c.pop(R3)
    c.cmp(0, R1)
    c.bne("read_rom_err")
    c.mov_l(disp(R6, OUT), R2)
    c.sub(R3, R2, R1)
    c.label("read_rom_err")
    c.rts()
    begin("exit")
    c.mov_l(SCAN_STATE, R7)
    c.mov_l(disp(R7, 0), R8)
    c.cmp(0, R8)
    c.beq("exit_matrix_done")
    c.mov_l(0, disp(R7, 0))
    c.mov_l(0, R1)
    c.mov_l(disp(R8, 24), R5)
    c.jsr(R5)
    c.mov_l(disp(R8, 28), R5)
    c.jsr(R5)
    c.clrpsw("I")
    c.mov_l(disp(R8, 0), R1)
    c.mov_l(0, ind(R1))
    c.mov_l(disp(R8, 16), R1)
    c.mov_b(0, ind(R1))
    c.mov_l(disp(R8, 20), R1)
    c.mov_b(0x40, disp(R1, 0))
    c.mov_b(0, disp(R1, 1))
    c.mov_b(0, disp(R1, 2))
    c.mov_b(2, disp(R1, 3))
    c.mov_l(disp(R8, 4), R1)
    c.movu_b(disp(R1, 50), R2)
    c.bclr(7, R2)
    c.mov_b(R2, disp(R1, 50))
    c.mov_l(disp(R8, 32), R5)
    c.jsr(R5)
    c.setpsw("I")
    c.label("exit_matrix_done")
    c.mov_l(disp(R6, OPEN), R1)
    c.cmp(0, R1)
    c.beq("closed")
    c.mov_l(disp(R6, FD), R1)
    api(abi.API_FN_FS_CLOSE)
    c.mov_l(0, R1)
    c.mov_l(R1, disp(R6, OPEN))
    c.label("closed")
    end()
    begin("key")
    c.btst(2, R3)
    c.beq("buttons")
    c.mov_l(1, disp(R6, STOP))
    c.mov_l(2, R1)
    end()
    c.label("buttons")
    c.mov_l(disp(R6, PENDING), R4)
    c.mov_l(0, R5)
    c.mov_l(disp(R6, KEYS), R7)
    c.cmp(0, R7)
    c.beq("key_map")
    c.movu_b(disp(R7, 3), R5)
    c.label("key_map")
    c.call("map_buttons")
    c.mov_l(R4, disp(R6, PENDING))
    c.mov_l(1, R1)
    end()
    c.label("map_buttons")
    for n, (row, bit) in enumerate(((R5, 2), (R1, 0), (R3, 0), (R1, 2), (R2, 2), (R2, 0), (R1, 1), (R3, 1))):
        c.btst(bit, row)
        c.beq(f"k{n}")
        c.bset(n, R4)
        c.label(f"k{n}")
    c.rts()

    # Non-blocking 4-row (KS0..KS3) x 3-col matrix scanner driven cooperatively via Task 11's 1 ms Sub-CPU poll.
    # Preserves R6..R13; uses R1..R5, R14..R15.
    c.label("poll_matrix")
    c.mov_l(SCAN_STATE, R1)
    c.mov_l(disp(R1, 0), R2)
    c.cmp(0, R2)
    c.beq("pm_ret", wide=True)
    c.mov_l(disp(R2, 16), R3)
    c.mov_b(0, ind(R3))
    c.mov_l(disp(R2, 20), R3)
    c.mov_b(0, disp(R3, 0))
    c.mov_b(0, disp(R3, 1))
    c.mov_b(0, disp(R3, 2))
    c.mov_b(2, disp(R3, 3))
    c.mov_l(disp(R1, 8), R3)
    c.cmp(0, R3)
    c.beq("pm_issue", wide=True)
    c.mov_l(disp(R2, 4), R3)
    c.movu_b(disp(R3, 50), R4)
    c.btst(7, R4)
    c.beq("pm_harvest")
    c.mov_l(disp(R2, 8), R3)
    c.movu_b(ind(R3), R3)
    c.cmp(0, R3)
    c.bne("pm_ret", wide=True)
    c.mov_l(disp(R2, 12), R3)
    c.movu_b(disp(R3, 1), R3)
    c.btst(0, R3)
    c.bne("pm_ret", wide=True)
    c.mov_l(0, disp(R1, 8))
    c.bra("pm_issue")

    c.label("pm_harvest")
    c.not_(R4)
    c.shlr(2, R4)
    c.mov_l(disp(R1, 4), R3)
    c.cmp(4, R3)
    c.beq("pm_row4")
    c.and_(7, R4)
    c.bra("pm_write")
    c.label("pm_row4")
    c.and_(5, R4)
    c.label("pm_write")
    c.mov_l(disp(R2, 0), R5)
    c.add(R3, R5)
    c.sub(1, R5)
    c.movu_b(ind(R5), R14)
    c.mov_b(R4, ind(R5))
    c.not_(R14)
    c.and_(R14, R4)
    c.beq("pm_next_row")
    c.push_l(R2)
    c.push_l(R3)
    c.mov_l(R4, R14)
    c.mov_l(disp(R1, 12), R15)
    c.mov_l(ind(R15), R4)
    c.mov_l(0, R1)
    c.mov_l(0, R2)
    c.mov_l(0, R5)
    c.cmp(1, R3)
    c.bne("pm_e2")
    c.mov_l(R14, R1)
    c.mov_l(0, R3)
    c.bra("pm_emap")
    c.label("pm_e2")
    c.cmp(2, R3)
    c.bne("pm_e3")
    c.mov_l(R14, R2)
    c.mov_l(0, R3)
    c.bra("pm_emap")
    c.label("pm_e3")
    c.cmp(3, R3)
    c.bne("pm_e4")
    c.mov_l(R14, R3)
    c.bra("pm_emap")
    c.label("pm_e4")
    c.mov_l(0, R3)
    c.mov_l(R14, R5)
    c.label("pm_emap")
    c.call("map_buttons")
    c.mov_l(R4, ind(R15))
    c.pop(R3)
    c.pop(R2)
    c.mov_l(SCAN_STATE, R1)

    c.label("pm_next_row")
    c.and_(3, R3)
    c.add(1, R3)
    c.mov_l(R3, disp(R1, 4))
    c.mov_l(0, disp(R1, 8))

    c.label("pm_issue")
    c.mov_l(disp(R2, 8), R4)
    c.movu_b(ind(R4), R4)
    c.cmp(0, R4)
    c.bne("pm_ret")
    c.mov_l(disp(R2, 12), R4)
    c.movu_w(ind(R4), R4)
    c.cmp(0, R4)
    c.bne("pm_ret")
    c.push_l(R1)
    c.push_l(R2)
    c.mov_l(disp(R1, 4), R1)
    c.mov_l(disp(R2, 24), R5)
    c.jsr(R5)
    c.mov_l(ind(R0), R2)
    c.mov_l(disp(R2, 28), R5)
    c.jsr(R5)
    c.pop(R2)
    c.pop(R1)
    c.clrpsw("I")
    c.mov_l(disp(R2, 8), R4)
    c.movu_b(ind(R4), R4)
    c.cmp(0, R4)
    c.bne("pm_unlock")
    c.mov_l(disp(R2, 12), R4)
    c.movu_w(ind(R4), R4)
    c.cmp(0, R4)
    c.bne("pm_unlock")
    c.mov_l(disp(R2, 4), R4)
    c.movu_b(disp(R4, 50), R5)
    c.bset(7, R5)
    c.mov_b(R5, disp(R4, 50))
    c.mov_l(disp(R2, 32), R5)
    c.jsr(R5)
    c.mov_l(1, disp(R1, 8))
    c.label("pm_unlock")
    c.setpsw("I")
    c.label("pm_ret")
    c.rts()
    begin("render")
    # Clear loader remnants and draw the control legend once.
    c.mov_l(disp(R6, FRAMES), R1)
    c.cmp(0, R1)
    c.bne("resume", wide=True)
    c.mov_l(0, R1)
    api(abi.API_FN_FILL_STRIP)
    c.mov_l(0, R7)
    c.label("clear_screen")
    c.mov_l(R7, R1)
    api(abi.API_FN_BLIT_STRIP)
    c.add(16, R7)
    c.cmp(272, R7)
    c.bltu("clear_screen")
    for y, text, fg in (
        (0, "NES   /   NROM                     GAME.NES", 0x5FFF),
        (264, "MAIN A  MODE B   MENU START   M SEL   VFO EXIT", 0xDEFB),
    ):
        c.mov_l(string(text), R1)
        c.mov_l(y, R2)
        c.mov_l(fg, R3)
        c.mov_l(0x1083, R4)
        api(abi.API_FN_DRAW_TEXT)
    c.label("resume")
    c.mov_l(disp(R6, FAULT), R1)
    c.cmp(0, R1)
    c.bne("error", wide=True)
    c.mov_l(BATCH_SIZE, disp(R6, BATCH))
    c.label("frame")
    c.mov_l(TPU2_TCNT, R1)
    c.movu_w(ind(R1), R1)
    c.mov_l(FRAME_T0, R2)
    c.mov_l(R1, disp(R2, 0))
    c.call("poll_matrix")
    c.mov_l(disp(R6, PENDING), R4)
    c.mov_l(0, disp(R6, PENDING))
    c.mov_l(disp(R6, KEYS), R7)
    c.cmp(0, R7)
    c.beq("latched")
    for i, r in enumerate((R1, R2, R3, R5)):
        c.movu_b(disp(R7, i), r)
    c.call("map_buttons")
    c.label("latched")
    c.mov_l(R4, disp(R6, PAD))
    for i, r in ((0, R7), (1, R8), (2, R9), (3, R10), (5, R12)):
        c.mov_l(disp(R6, REGS + 4 * i), r)
    c.mov_l(128, R1)
    c.mov_l(R1, disp(R6, STATUS))
    c.mov_l(disp(R6, CTRL), R1)
    c.btst(7, R1)
    c.beq("run")
    c.call("nmi")
    c.label("run")
    c.mov_l(800, R13)
    c.call("step")
    c.call("poll_matrix")
    c.mov_l(0, R1)
    c.mov_l(R1, disp(R6, STATUS))
    c.mov_l(disp(R6, FAULT), R1)
    c.cmp(0, R1)
    c.bne("error", wide=True)
    # Approximate the sprite-zero split after the top rows.
    c.mov_l(1800, R13)
    c.call("step")
    c.call("poll_matrix")
    c.mov_l(disp(R6, FAULT), R1)
    c.cmp(0, R1)
    c.bne("error", wide=True)
    c.mov_l(SPLIT_STATE, R2)
    c.mov_l(disp(R6, CTRL), R1)
    c.mov_l(R1, disp(R2, 0))
    c.mov_l(disp(R6, SCROLL_X), R1)
    c.mov_l(R1, disp(R2, 4))
    c.mov_l(disp(R6, SCROLL_Y), R1)
    c.mov_l(R1, disp(R2, 8))
    c.mov_l(0, disp(R2, 12))
    c.mov_l(disp(R6, MASK), R1)
    c.and_(24, R1)
    c.cmp(24, R1)
    c.bne("late_frame")
    c.mov_l(64, R1)
    c.mov_l(R1, disp(R6, STATUS))
    c.mov_l(OAM, R3)
    c.movu_b(disp(R3, 0), R1)
    c.cmp(232, R1)
    c.bgeu("late_frame")
    c.add(8, R1)
    c.and_(0xF0, R1)
    c.mov_l(R1, disp(R2, 12))
    c.label("late_frame")
    c.mov_l(6400, R13)
    c.call("step")
    for i, r in ((0, R7), (1, R8), (2, R9), (3, R10), (5, R12)):
        c.mov_l(r, disp(R6, REGS + 4 * i))
    c.call("poll_matrix")
    c.mov_l(disp(R6, FAULT), R1)
    c.cmp(0, R1)
    c.bne("error", wide=True)
    c.mov_l(disp(R6, STOP), R1)
    c.cmp(0, R1)
    c.bne("stopped", wide=True)
    c.mov_l(disp(R6, BATCH), R1)
    c.sub(1, R1)
    c.mov_l(R1, disp(R6, BATCH))
    c.and_(DRAW_EVERY - 1, R1)
    c.cmp(0, R1)
    c.bne("count_frame")
    c.call("video")
    c.label("count_frame")
    c.mov_l(disp(R6, FRAMES), R1)
    c.add(1, R1)
    c.mov_l(R1, disp(R6, FRAMES))
    c.mov_l(disp(R6, BATCH), R1)
    c.cmp(0, R1)
    c.beq("batch_done", wide=True)
    # Pace each NES frame to ~60 Hz using hardware TPU2.TCNT (skipped if stopped in unit tests).
    c.mov_l(TPU2_TCNT, R7)
    c.mov_l(FRAME_T0, R8)
    c.mov_l(disp(R8, 0), R8)
    c.movu_w(ind(R7), R3)
    c.cmp(R8, R3)
    c.beq("frame", wide=True)
    c.label("pace_wait")
    c.movu_w(ind(R7), R3)
    c.sub(R8, R3)
    c.and_(0xFFFF, R3)
    c.cmp(FRAME_TICKS, R3)
    c.bgeu("pace_done")
    c.emit("7f96")  # WAIT until next 1 ms timer interrupt
    c.call("poll_matrix")
    c.bra("pace_wait")
    c.label("pace_done")
    c.bra("frame", wide=True)
    c.label("batch_done")
    api(abi.API_FN_REQUEST_TICK)
    c.label("stopped")
    end()
    c.label("error")
    for n, msg in enumerate(
        (
            "Unsupported CPU opcode",
            "Need iNES mapper 0: 16/32K PRG + 8K CHR",
            "Missing " + ROM_PATH,
            "Cannot read ROM from SD",
        ),
        1,
    ):
        c.cmp(n, R1)
        c.bne(f"err{n}")
        c.mov_l(string(msg), R1)
        c.bra("show")
        c.label(f"err{n}")
    c.label("show")
    c.mov_l(112, R2)
    c.mov_l(65535, R3)
    c.mov_l(0, R4)
    api(abi.API_FN_DRAW_TEXT)
    end()
    data[:TABLE_SIZE] = emit_cpu(c, b, ro)
    emit_bus(c, b)
    data.extend(bytes(-len(data) % 4))
    emit_video(c, b, ro + len(data), api)
    data.extend(PALETTE)
    c.finish()
    return bytes(buf[: c.pc]), bytes(data), c.labels


def build_nes_app():
    base = abi.APP_LOAD_BASE
    code, data, _ = assemble(base + 512, base + 2048)
    ro = base + ((len(code) + 3) & ~3)
    b = ro + len(data)
    code, data, labels = assemble(ro, b)
    assert base + ((len(code) + 3) & ~3) + len(data) == b
    offsets = {"off_on_" + name: labels[name] for name in ("enter", "key", "render", "exit")}
    app = abi.pack_sd_app(
        title=APP_TITLE,
        rx_code=code,
        rodata=data,
        bss_size=BSS_SIZE,
        required_caps=abi.CAP_CORE_UI | abi.CAP_TICK | abi.CAP_FS_READ,
        app_ver=0x000300,
        **offsets,
    )
    return app, dict(**offsets, bss_va=b, bss_size=BSS_SIZE, code_len=len(code), total_bytes=len(app), rodata_va=ro)
