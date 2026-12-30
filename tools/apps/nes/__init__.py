"""ID-52 NROM emulator for sd_loader."""

from tools.apps.rx_asm import R1, R2, R3, R4, R5, R6, R7, R8, R9, R10, R12, R13, RxAsm, disp, ind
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
from .video import PALETTE, emit_init_tables, emit_video

ROM_PATH = r"C:\ID-52\Apps\GAME.NES"
BSS_SIZE = PRG + 16384
KEYS, PENDING, BATCH, STOP = 236, 240, 244, 248
# Keyed by HostApiTable.fn_eeprom_read (unique across 1.22..1.27; invariant under ZH / App Hub patches).
KEY_PROFILES = {
    0xFFF011DD: 0x4BE54,  # 1.22
    0xFFF0143A: 0x4BE54,  # 1.23
    0xFFF0197C: 0x4BE1A,  # 1.25
    0xFFF01A88: 0x4BE1F,  # 1.26
    0xFFF01A80: 0x4BE1F,  # 1.27
}
BATCH_SIZE = 8
DRAW_EVERY = 2
assert BATCH_SIZE % (2 * DRAW_EVERY) == 0
TPU2_TCNT = 0x00088136
FRAME_TICKS = 14000  # ~15 ms/frame + batch return ≈ 60 Hz logic / 30+ fps display
FRAME_T0 = ACTIVE_SPRITES + 68
assert FRAME_T0 + 4 <= 0x01000000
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
    c.mov_l(disp(R6, 0), R1)
    c.mov_l(disp(R1, abi.API_SIZE), R2)
    c.cmp(abi.API_FN_EEPROM_READ + 4, R2)
    c.bltu("prof_done")
    c.mov_l(disp(R1, abi.API_FN_EEPROM_READ), R1)
    for fn, keys in KEY_PROFILES.items():
        c.cmp(fn, R1)
        c.bne(f"skip_{fn}")
        c.mov_l(keys, disp(R6, KEYS))
        c.bra("prof_done")
        c.label(f"skip_{fn}")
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
    c.btst(1, R2)  # ENT and MAIN both drive A
    c.beq("check_main")
    c.bset(0, R4)
    c.label("check_main")
    for n, (row, bit) in enumerate(((R5, 2), (R1, 0), (R3, 0), (R1, 2), (R2, 2), (R2, 0), (R1, 1), (R3, 1))):
        c.btst(bit, row)
        c.beq(f"k{n}")
        c.bset(n, R4)
        c.label(f"k{n}")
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
        (0, "NES / NROM    QUICK >>              GAME.NES", 0x5FFF),
        (264, "SQL/ENT/MAIN A  MODE B  MENU START  M SEL  VFO EXIT", 0xDEFB),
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
    c.mov_l(disp(R6, PENDING), R4)
    c.mov_l(0, disp(R6, PENDING))
    c.mov_l(disp(R6, KEYS), R7)
    c.cmp(0, R7)
    c.beq("latched")
    # SQL is independent of the front-panel matrix (debounced side-key byte).
    c.sub(1, R7)
    c.btst(0, ind(R7))
    c.beq("sql_up")
    c.bset(0, R4)
    c.label("sql_up")
    c.add(1, R7)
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
    c.mov_l(0, R1)
    c.mov_l(R1, disp(R6, STATUS))
    c.mov_l(disp(R6, FAULT), R1)
    c.cmp(0, R1)
    c.bne("error", wide=True)
    # Approximate the sprite-zero split after the top rows.
    c.mov_l(1800, R13)
    c.call("step")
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
    c.mov_l(disp(R6, FAULT), R1)
    c.cmp(0, R1)
    c.bne("error", wide=True)
    c.mov_l(disp(R6, STOP), R1)
    c.cmp(0, R1)
    c.bne("stopped", wide=True)
    c.mov_l(disp(R6, BATCH), R1)
    c.sub(1, R1)
    c.mov_l(R1, disp(R6, BATCH))
    # QUICK advances all CPU/PPU phases, presenting the last frame of
    # each batch. Return to the loader on the same frame budget as usual.
    c.cmp(0, R1)
    c.beq("present")
    c.mov_l(disp(R6, KEYS), R2)
    c.cmp(0, R2)
    c.beq("normal_speed")
    c.btst(0, disp(R2, 3))
    c.beq("normal_speed")
    c.mov_l(disp(R6, FRAMES), R2)
    c.add(1, R2)
    c.mov_l(R2, disp(R6, FRAMES))
    c.bra("frame", wide=True)
    c.label("normal_speed")
    c.and_(DRAW_EVERY - 1, R1)
    c.cmp(0, R1)
    c.bne("count_frame")
    c.label("present")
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
        app_ver=0x000304,
        **offsets,
    )
    return app, dict(**offsets, bss_va=b, bss_size=BSS_SIZE, code_len=len(code), total_bytes=len(app), rodata_va=ro)
