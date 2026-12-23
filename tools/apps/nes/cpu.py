"""Emit a 2A03 interpreter. R6=state, R7..10,12=PC,A,X,Y,P, R11=PC_BASE, R13=budget, R15=OP_ENTRY.
6502 stack pointer S lives at disp(R6, SP_OFF). Bus calls take R1=address, R2=data, scratch R3..5 and R14..15.
"""

from tools.apps.rx_asm import R1, R2, R3, R4, R5, R6, R7, R8, R9, R10, R11, R12, R13, R14, R15, disp, idx
from tools.apps.sd_loader import ENTRY_STRIDE, ENTRY_TABLE, LCD_BUF, MAX_APPS
from tools.apps.sd_loader.format import APP_LOAD_BASE

PC, A, X, Y, P = R7, R8, R9, R10, R12
SP_OFF = 68 + 16
RAM = 256
NT = RAM + 2048
PRG = NT + 1024
# Exclusive foreground scratch between the directory and strip buffer.
NT2 = ENTRY_TABLE + ENTRY_STRIDE * MAX_APPS
OAM = NT2 + 1024
HIGH = LCD_BUF - 16384
assert OAM + 256 <= HIGH
# On-chip high-speed ECCRAM (docs/hardware/storage.md: 0x00FFC000..0x00FFFFFF, 16 KiB, 0 stock refs).
ECC_BASE = 0x00FFC000
PATTERNS = ECC_BASE
OP_ENTRY = PATTERNS + 8192
OP_HANDLER = OP_ENTRY + 1024
SPREAD = OP_HANDLER + 1024
NZ_TABLE = SPREAD + 512
PAIRS = NZ_TABLE + 256
TILE_SCRATCH = PAIRS + 256
SPLIT_STATE = TILE_SCRATCH + 32
CACHED_BG_PAT = SPLIT_STATE + 40
TILE_VALID = CACHED_BG_PAT + 4
TILE_EMPTY = TILE_VALID + 1024
ACTIVE_SPRITES = TILE_EMPTY + 512
assert ACTIVE_SPRITES + 68 <= 0x01000000
# External SRAM (docs/hardware/storage.md: 0x071C0000..0x071F5FFF, 216 KiB, 0 stock refs).
# Lazy pre-decoded 8x8 RGB565 BG tile cache: 4 palettes x 256 tiles x 128 B = 128 KiB.
TILE_CACHE = 0x071C0000
# Contiguous 32 KiB PRG mirror ($8000..$FFFF, NROM-128 mirrored in both halves): 32 KiB.
PRG_CONTIG = 0x071E0000
assert PRG_CONTIG + 32768 <= 0x071F6000
BANK = 92
TABLE_SIZE = 808
FAULT = 16
VECTORS = 120


def instructions():
    ops = {}

    def group(name, codes, modes):
        for op, mode in zip(codes, modes.split(), strict=True):
            if op is not None:
                ops[op] = (name, mode)

    for i, name in enumerate("ora and eor adc sta lda cmp sbc".split()):
        group(
            name,
            [i * 32 + n if (name, n) != ("sta", 9) else None for n in (1, 5, 9, 13, 17, 21, 25, 29)],
            "ix z imm abs iy zx ay ax",
        )
    for i, name in enumerate("asl rol lsr ror".split()):
        group(name, [32 * i + n for n in (6, 10, 14, 22, 30)], "z acc abs zx ax")
    for name, base in (("inc", 230), ("dec", 198)):
        group(name, [base + n for n in (0, 8, 16, 24)], "z abs zx ax")
    group("ldx", [162, 166, 174, 182, 190], "imm z abs zy ay")
    group("ldy", [160, 164, 172, 180, 188], "imm z abs zx ax")
    group("sty", [132, 140, 148], "z abs zx")
    group("stx", [134, 142, 150], "z abs zy")
    group("cpx", [224, 228, 236], "imm z abs")
    group("cpy", [192, 196, 204], "imm z abs")
    group("bit", [36, 44], "z abs")
    for op, name in zip(
        bytes.fromhex("00 08 18 20 28 38 40 48 4c 58 60 68 6c 78 88 8a 98 9a a8 aa b8 ba c8 ca d8 e8 ea f8"),
        "brk php clc jsr plp sec rti pha jmp cli rts pla ind sei dey txa tya txs tay tax clv tsx iny dex cld inx nop sed".split(),
        strict=True,
    ):
        ops[op] = (name, "")
    for i in range(8):
        ops[16 + 32 * i] = (f"branch{i}", "")
    return ops


def emit_cpu(c, b, table):
    def push(reg):
        c.mov_l(disp(R6, SP_OFF), R4)
        c.mov_l(b + RAM + 256, R5)
        c.mov_b(reg, idx(R4, R5))
        c.sub(1, R4)
        c.movu_b(R4, R4)
        c.mov_l(R4, disp(R6, SP_OFF))

    def pull(reg):
        c.mov_l(disp(R6, SP_OFF), R4)
        c.add(1, R4)
        c.movu_b(R4, R4)
        c.mov_l(R4, disp(R6, SP_OFF))
        c.mov_l(b + RAM + 256, R5)
        c.movu_b(idx(R4, R5), reg)

    def inline_nz8(reg):
        c.and_(0x7D, P)
        c.mov_l(NZ_TABLE, R3)
        c.movu_b(idx(reg, R3), R3)
        c.or_(R3, P)

    def next_op():
        c.bra("next_op", wide=True)

    fast_id = [0]

    def fast_next_op():
        n = fast_id[0]
        fast_id[0] = n + 1
        go = f"fno_{n}"
        c.sub(1, R13)
        c.bgt(go)
        c.bra("step_done", wide=True)
        c.label(go)
        c.movu_b(idx(PC, R11), R2)
        c.add(1, PC)
        c.mov_l(idx(R2, R15), R4)
        c.jmp(R4)

    c.label("nmi")
    c.movu_w(PC, PC)
    c.mov_l(32, R1)
    c.mov_l(b + VECTORS, R14)
    c.label("irq_common")
    c.shlr(8, PC, R3)
    push(R3)
    push(PC)
    c.mov_l(P, R3)
    c.or_(R1, R3)
    push(R3)
    c.or_(4, P)
    c.movu_b(disp(R14, 0), PC)
    c.movu_b(disp(R14, 1), R3)
    c.shll(8, R3)
    c.or_(R3, PC)
    c.rts()
    c.label("nz")
    c.movu_b(R2, R2)
    c.label("nz8")
    inline_nz8(R2)
    c.rts()
    c.label("write_next")
    c.call("write")
    next_op()
    c.label("step")
    # R11=PC fetch base (PRG_CONTIG-0x8000 for ROM, RAM mirror for <0x8000), R15=OP_ENTRY.
    c.mov_l(OP_ENTRY, R15)
    c.btst(15, PC)
    c.beq("step_ram")
    c.mov_l(PRG_CONTIG - 0x8000, R11)
    c.bra("dispatch")
    c.label("step_ram")
    c.mov_l(PC, R3)
    c.and_(0x1800, R3)
    c.mov_l(b + RAM, R11)
    c.sub(R3, R11)
    c.bra("dispatch")
    c.label("sync_pc")
    c.btst(15, PC)
    c.beq("sync_pc_ram")
    c.mov_l(PRG_CONTIG - 0x8000, R11)
    c.bra("next_op")
    c.label("sync_pc_ram")
    c.mov_l(PC, R3)
    c.and_(0x1800, R3)
    c.mov_l(b + RAM, R11)
    c.sub(R3, R11)
    c.label("next_op")
    c.sub(1, R13)
    c.ble("step_done")
    c.label("dispatch")
    c.movu_b(idx(PC, R11), R2)
    c.add(1, PC)
    c.label("decode")
    c.mov_l(idx(R2, R15), R4)
    c.jmp(R4)
    c.label("step_done")
    c.movu_w(PC, PC)
    c.rts()

    ops = instructions()
    origin = c.pc

    def load_handler():
        c.mov_l(OP_HANDLER, R14)
        c.mov_l(idx(R2, R14), R14)

    c.label("acc")
    load_handler()
    c.mov_l(A, R2)
    c.jmp(R14)
    c.label("imm")
    load_handler()
    c.movu_b(idx(PC, R11), R2)
    c.add(1, PC)
    c.jmp(R14)
    for mode in ("z", "zx", "zy"):
        c.label("read" + mode)
        load_handler()
        c.movu_b(idx(PC, R11), R1)
        c.add(1, PC)
        if mode != "z":
            c.add(X if mode == "zx" else Y, R1)
            c.movu_b(R1, R1)
        c.mov_l(b + RAM, R3)
        c.movu_b(idx(R1, R3), R2)
        c.jmp(R14)
    for mode in ("ix", "iy", "abs", "ax", "ay"):
        c.label("read" + mode)
        load_handler()
        c.call("calc_" + mode)
        c.call("read")
        c.jmp(R14)
    for mode in ("z", "zx", "zy"):
        c.label("mode" + mode)
        load_handler()
        c.movu_b(idx(PC, R11), R1)
        c.add(1, PC)
        if mode != "z":
            c.add(X if mode == "zx" else Y, R1)
            c.movu_b(R1, R1)
        c.jmp(R14)
    for mode in ("ix", "iy", "abs", "ax", "ay"):
        c.label("mode" + mode)
        load_handler()
        c.call("calc_" + mode)
        c.jmp(R14)
    c.label("illegal")
    c.mov_l(1, R3)
    c.mov_l(R3, disp(R6, FAULT))
    c.mov_l(0, R13)
    c.bra("step_done", wide=True)
    for mode in ("ix", "iy", "abs", "ax", "ay"):
        c.label("calc_" + mode)
        if mode.startswith("a"):
            c.add(PC, R11, R3)
            c.movu_b(disp(R3, 0), R1)
            c.movu_b(disp(R3, 1), R2)
            c.shll(8, R2)
            c.or_(R2, R1)
            c.add(2, PC)
            if mode != "abs":
                c.add(Y if mode == "ay" else X, R1)
                c.movu_w(R1, R1)
        else:
            c.movu_b(idx(PC, R11), R1)
            c.add(1, PC)
            if mode == "ix":
                c.add(X, R1)
                c.movu_b(R1, R1)
            c.mov_l(b + RAM, R3)
            c.movu_b(idx(R1, R3), R2)
            c.add(1, R1)
            c.movu_b(R1, R1)
            c.movu_b(idx(R1, R3), R1)
            c.shll(8, R1)
            c.or_(R2, R1)
            if mode == "iy":
                c.add(Y, R1)
                c.movu_w(R1, R1)
        c.rts()
    # All taken branches share sign-extended offset addition and wraparound.
    # Emit branch6 (BNE, hottest) last so it falls straight into taken.
    for i in (0, 1, 2, 3, 4, 5, 7, 6):
        c.label(f"branch{i}")
        c.mov_b(idx(PC, R11), R2)
        c.add(1, PC)
        c.btst([7, 6, 0, 1][i // 2], P)
        (c.beq if i % 2 else c.bne)("next_op", wide=True)
        if i != 6:
            c.bra("taken")
    c.label("taken")
    c.add(R2, PC)
    c.movu_w(PC, PC)
    # LDA $2002 / AND #mask / BEQ or BNE back to LDA. Only fast-forward
    # polling of sprite-zero (bit 6), which is stable within this phase.
    c.cmp(-7, R2)
    c.bne("nop")
    c.cmp(0x8000, PC)
    c.bltu("nop")
    c.cmp(0xBFF9, PC)
    c.bgtu("nop")
    c.add(PRG_CONTIG - 0x8000, PC, R3)
    for off, value in enumerate((0xAD, 2, 32, 0x29, 64, 0xD0)):
        c.movu_b(disp(R3, off), R4)
        if off == 5:
            c.and_(0xDF, R4)
        c.cmp(value, R4)
        c.bne("nop")
    c.mov_l(0, R13)
    c.label("nop")
    fast_next_op()
    c.label("brk")
    c.add(1, PC)
    c.movu_w(PC, PC)
    c.mov_l(48, R1)
    c.mov_l(b + VECTORS + 4, R14)
    c.call("irq_common")
    c.bra("sync_pc", wide=True)
    c.label("jsr")
    c.add(PC, R11, R3)
    c.movu_b(disp(R3, 0), R1)
    c.movu_b(disp(R3, 1), R2)
    c.shll(8, R2)
    c.or_(R2, R1)
    c.add(1, PC)
    c.movu_w(PC, PC)
    c.mov_l(disp(R6, SP_OFF), R4)
    c.mov_l(b + RAM + 256, R5)
    c.shlr(8, PC, R3)
    c.mov_b(R3, idx(R4, R5))
    c.sub(1, R4)
    c.movu_b(R4, R4)
    c.mov_b(PC, idx(R4, R5))
    c.sub(1, R4)
    c.movu_b(R4, R4)
    c.mov_l(R4, disp(R6, SP_OFF))
    c.mov_l(R1, PC)
    c.bra("sync_pc", wide=True)
    c.label("jmp")
    c.add(PC, R11, R3)
    c.movu_b(disp(R3, 0), R1)
    c.movu_b(disp(R3, 1), R2)
    c.shll(8, R2)
    c.or_(R2, R1)
    # A JMP to itself waits for the next interrupt.
    c.add(-1, PC, R3)
    c.movu_w(R3, R3)
    c.cmp(R3, R1)
    c.bne("jump_target")
    c.mov_l(0, R13)
    c.label("jump_target")
    c.mov_l(R1, PC)
    c.bra("sync_pc", wide=True)
    c.label("ind")
    c.add(PC, R11, R3)
    c.movu_b(disp(R3, 0), R1)
    c.movu_b(disp(R3, 1), R2)
    c.shll(8, R2)
    c.or_(R2, R1)
    c.call("read")
    c.push_l(R2)
    c.mov_l(R1, R3)
    c.add(1, R3)
    c.movu_b(R3, R3)
    c.and_(0xFF00, R1)
    c.or_(R3, R1)
    c.call("read")
    c.pop(PC)
    c.shll(8, R2)
    c.or_(R2, PC)
    c.bra("sync_pc", wide=True)
    c.label("rts")
    c.mov_l(disp(R6, SP_OFF), R4)
    c.mov_l(b + RAM + 256, R5)
    c.add(1, R4)
    c.movu_b(R4, R4)
    c.movu_b(idx(R4, R5), PC)
    c.add(1, R4)
    c.movu_b(R4, R4)
    c.movu_b(idx(R4, R5), R2)
    c.mov_l(R4, disp(R6, SP_OFF))
    c.shll(8, R2)
    c.or_(R2, PC)
    c.add(1, PC)
    c.movu_w(PC, PC)
    c.bra("sync_pc", wide=True)
    for name in ("rti", "plp", "pla"):
        c.label(name)
        if name in ("rti", "plp"):
            pull(P)
            c.and_(0xEF, P)
            c.or_(32, P)
        if name == "pla":
            pull(A)
            inline_nz8(A)
            next_op()
            continue
        if name == "rti":
            pull(PC)
            pull(R2)
            c.shll(8, R2)
            c.or_(R2, PC)
            c.bra("sync_pc", wide=True)
            continue
        next_op()
    c.label("php")
    c.mov_l(P, R2)
    c.or_(48, R2)
    push(R2)
    next_op()
    c.label("pha")
    push(A)
    next_op()
    for name, bit in zip("clc sec cli sei cld sed clv".split(), (0, 0, 2, 2, 3, 3, 6)):
        c.label(name)
        (c.bclr if name[0] == "c" else c.bset)(bit, P)
        next_op()
    c.label("txs")
    c.mov_l(X, disp(R6, SP_OFF))
    next_op()
    c.label("tsx")
    c.mov_l(disp(R6, SP_OFF), X)
    inline_nz8(X)
    next_op()
    regs = dict(a=A, x=X, y=Y)
    for name in "txa tax tya tay inx iny dex dey".split():
        c.label(name)
        dst = regs[name[-1]]
        if name.startswith("t"):
            c.mov_l(regs[name[1]], dst)
        else:
            c.add(1 if name.startswith("i") else -1, dst)
            c.movu_b(dst, dst)
        inline_nz8(dst)
        if name in ("iny", "dex", "dey", "inx"):
            fast_next_op()
        else:
            next_op()
    for name, reg in (("a", A), ("x", X), ("y", Y)):
        c.label("ld" + name)
        c.mov_l(R2, reg)
        inline_nz8(reg)
        next_op()
        c.label("st" + name)
        c.mov_l(reg, R2)
        c.bra("write_next", wide=True)
        c.label("cmp" if reg == A else "cp" + name)
        c.cmp(R2, reg)
        c.scc_l("geu", R3)
        c.bclr(0, P)
        c.or_(R3, P)
        c.sub(R2, reg, R2)
        c.movu_b(R2, R2)
        inline_nz8(R2)
        next_op()
    c.label("bit")
    c.and_(0x3D, P)
    c.mov_l(R2, R3)
    c.and_(0xC0, R3)
    c.or_(R3, P)
    c.and_(A, R2)
    c.sceq_l(R3)
    c.shll(1, R3)
    c.or_(R3, P)
    next_op()
    for name, fn in (("ora", c.or_), ("and", c.and_), ("eor", c.xor)):
        c.label(name)
        fn(R2, A)
        inline_nz8(A)
        next_op()
    c.label("sbc")
    c.xor(255, R2)
    c.label("adc")
    c.mov_l(P, R3)
    c.and_(1, R3)
    c.add(A, R3)
    c.add(R2, R3)
    c.xor(R3, R2)
    c.xor(R3, A)
    c.and_(A, R2)
    c.and_(128, R2)
    c.shlr(1, R2)
    c.and_(0xBE, P)
    c.or_(R2, P)
    c.shlr(8, R3, R4)
    c.or_(R4, P)
    c.movu_b(R3, A)
    inline_nz8(A)
    next_op()
    for name in ("asl", "rol", "lsr", "ror"):
        c.label(name + "A")
        c.call("do_" + name)
        c.mov_l(R2, A)
        next_op()
        c.label(name)
        c.call("do_" + name)
        c.bra("write_next", wide=True)
        c.label("do_" + name)
        c.mov_l(P, R3)
        c.and_(1, R3)
        c.bclr(0, P)
        if name.endswith("l"):
            c.shlr(7, R2, R4)
            c.shll(1, R2)
        else:
            c.mov_l(R2, R4)
            c.and_(1, R4)
            c.shlr(1, R2)
            c.shll(7, R3)
        c.or_(R4, P)
        if name.startswith("ro"):
            c.or_(R3, R2)
        c.bra_a("nz")
    for name in ("inc", "dec"):
        c.label(name)
        c.add(1 if name == "inc" else -1, R2)
        c.call("nz")
        c.bra("write_next", wide=True)

    # Fused direct-dispatch handlers for the hottest opcodes.
    fused = {}
    for op, reg in ((0xA9, A), (0xA2, X), (0xA0, Y)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.movu_b(idx(PC, R11), reg)
        c.add(1, PC)
        inline_nz8(reg)
        fast_next_op() if op == 0xA9 else next_op()
    for op, fn in ((0x29, c.and_), (0x09, c.or_), (0x49, c.xor)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.movu_b(idx(PC, R11), R2)
        c.add(1, PC)
        fn(R2, A)
        inline_nz8(A)
        fast_next_op() if op == 0x29 else next_op()
    for op, reg in ((0xC9, A), (0xE0, X), (0xC0, Y)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.movu_b(idx(PC, R11), R2)
        c.add(1, PC)
        c.cmp(R2, reg)
        c.scc_l("geu", R3)
        c.bclr(0, P)
        c.or_(R3, P)
        c.sub(R2, reg, R2)
        c.movu_b(R2, R2)
        inline_nz8(R2)
        fast_next_op() if op == 0xC9 else next_op()
    for op, reg, indexed in ((0xA5, A, False), (0xA6, X, False), (0xA4, Y, False), (0xB5, A, True)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.movu_b(idx(PC, R11), R1)
        c.add(1, PC)
        if indexed:
            c.add(X, R1)
            c.movu_b(R1, R1)
        c.mov_l(b + RAM, R3)
        c.movu_b(idx(R1, R3), reg)
        inline_nz8(reg)
        fast_next_op() if op in (0xA5, 0xB5) else next_op()
    for op, reg, indexed in ((0x85, A, False), (0x86, X, False), (0x84, Y, False), (0x95, A, True)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.movu_b(idx(PC, R11), R1)
        c.add(1, PC)
        if indexed:
            c.add(X, R1)
            c.movu_b(R1, R1)
        c.mov_l(b + RAM, R3)
        c.mov_b(reg, idx(R1, R3))
        fast_next_op() if op == 0x85 else next_op()
    for op, delta in ((0xE6, 1), (0xC6, -1)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.movu_b(idx(PC, R11), R1)
        c.add(1, PC)
        c.mov_l(b + RAM, R3)
        c.movu_b(idx(R1, R3), R2)
        c.add(delta, R2)
        c.movu_b(R2, R2)
        c.mov_b(R2, idx(R1, R3))
        inline_nz8(R2)
        next_op()
    fused[0xC5] = "f_c5"
    c.label("f_c5")
    c.movu_b(idx(PC, R11), R1)
    c.add(1, PC)
    c.mov_l(b + RAM, R3)
    c.movu_b(idx(R1, R3), R2)
    c.cmp(R2, A)
    c.scc_l("geu", R3)
    c.bclr(0, P)
    c.or_(R3, P)
    c.sub(R2, A, R2)
    c.movu_b(R2, R2)
    inline_nz8(R2)
    next_op()

    # Fused LSR A / ASL A / ADC imm / ADC zp.
    fused[0x4A] = "f_4a"
    c.label("f_4a")
    c.bclr(0, P)
    c.mov_l(A, R4)
    c.and_(1, R4)
    c.or_(R4, P)
    c.shlr(1, A)
    inline_nz8(A)
    fast_next_op()
    fused[0x0A] = "f_0a"
    c.label("f_0a")
    c.bclr(0, P)
    c.shlr(7, A, R4)
    c.or_(R4, P)
    c.shll(1, A)
    c.movu_b(A, A)
    inline_nz8(A)
    next_op()
    fused[0x69] = "f_69"
    c.label("f_69")
    c.movu_b(idx(PC, R11), R2)
    c.add(1, PC)
    c.bra("adc", wide=True)
    fused[0x65] = "f_65"
    c.label("f_65")
    c.movu_b(idx(PC, R11), R1)
    c.add(1, PC)
    c.mov_l(b + RAM, R3)
    c.movu_b(idx(R1, R3), R2)
    c.bra("adc", wide=True)

    # Fused LDA abs / abs,X / abs,Y / (zp),Y with inline RAM & contiguous ROM fast paths.
    c.label("f_lda_finish")
    c.cmp(0x2000, R1)
    c.bgeu("f_lda_hi")
    c.and_(2047, R1)
    c.mov_l(b + RAM, R3)
    c.movu_b(idx(R1, R3), A)
    inline_nz8(A)
    fast_next_op()
    c.label("f_lda_hi")
    c.cmp(0x8000, R1)
    c.bltu("f_lda_io")
    c.mov_l(PRG_CONTIG - 0x8000, R3)
    c.movu_b(idx(R1, R3), A)
    inline_nz8(A)
    fast_next_op()
    c.label("f_lda_io")
    c.call("read")
    c.mov_l(R2, A)
    inline_nz8(A)
    next_op()

    for op, idx_reg in ((0xAD, None), (0xBD, X), (0xB9, Y)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.add(PC, R11, R3)
        c.movu_b(disp(R3, 0), R1)
        c.movu_b(disp(R3, 1), R2)
        c.shll(8, R2)
        c.or_(R2, R1)
        c.add(2, PC)
        if idx_reg is not None:
            c.add(idx_reg, R1)
            c.movu_w(R1, R1)
        c.bra("f_lda_finish", wide=True)

    fused[0xB1] = "f_b1"
    c.label("f_b1")
    c.movu_b(idx(PC, R11), R1)
    c.add(1, PC)
    c.mov_l(b + RAM, R3)
    c.movu_b(idx(R1, R3), R2)
    c.add(1, R1)
    c.movu_b(R1, R1)
    c.movu_b(idx(R1, R3), R1)
    c.shll(8, R1)
    c.or_(R2, R1)
    c.add(Y, R1)
    c.movu_w(R1, R1)
    c.bra("f_lda_finish", wide=True)

    # Fused STA abs / abs,X / abs,Y with inline RAM fast path.
    c.label("f_sta_finish")
    c.cmp(0x2000, R1)
    c.bgeu("f_sta_io")
    c.and_(2047, R1)
    c.mov_l(b + RAM, R3)
    c.mov_b(A, idx(R1, R3))
    fast_next_op()
    c.label("f_sta_io")
    c.mov_l(A, R2)
    c.bra("write_next", wide=True)

    for op, idx_reg in ((0x8D, None), (0x9D, X), (0x99, Y)):
        lbl = f"f_{op:02x}"
        fused[op] = lbl
        c.label(lbl)
        c.add(PC, R11, R3)
        c.movu_b(disp(R3, 0), R1)
        c.movu_b(disp(R3, 1), R2)
        c.shll(8, R2)
        c.or_(R2, R1)
        c.add(2, PC)
        if idx_reg is not None:
            c.add(idx_reg, R1)
            c.movu_w(R1, R1)
        c.bra("f_sta_finish", wide=True)

    c.label("build_cpu_tables")
    c.mov_l(0, R1)
    c.mov_l(table, R5)
    c.mov_l(OP_HANDLER, R14)
    c.mov_l(OP_ENTRY, R15)
    c.label("build_op")
    c.movu_w(idx(R1, R5), R2)
    c.add(APP_LOAD_BASE + origin, R2)
    c.mov_l(R2, idx(R1, R14))
    c.add(512, R5, R4)
    c.movu_b(idx(R1, R4), R3)
    c.cmp(0, R3)
    c.beq("op_direct")
    c.add(768, R5, R4)
    c.movu_w(idx(R3, R4), R2)
    c.add(APP_LOAD_BASE + origin, R2)
    c.label("op_direct")
    c.mov_l(R2, idx(R1, R15))
    c.add(1, R1)
    c.cmp(256, R1)
    c.bne("build_op")
    c.rts()

    data = bytearray(TABLE_SIZE)
    modes = {"": 0}
    for op in range(256):
        if op in fused:
            offset = c.labels[fused[op]] - origin
            assert 0 <= offset < 65536
            data[op * 2 : op * 2 + 2] = offset.to_bytes(2, "big")
            data[512 + op] = 0
            continue
        name, mode = ops.get(op, ("illegal", ""))
        handler = name + ("A" if mode == "acc" else "")
        offset = c.labels[handler] - origin
        assert 0 <= offset < 65536
        data[op * 2 : op * 2 + 2] = offset.to_bytes(2, "big")
        if mode:
            prefix = "" if mode in ("acc", "imm") else "mode" if name.startswith("st") else "read"
            key = prefix + mode
            mode_id = modes.setdefault(key, len(modes))
            disp_off = c.labels[key] - origin
            assert 0 <= disp_off < 65536, (key, disp_off)
            assert mode_id < 20
            data[768 + mode_id * 2 : 768 + mode_id * 2 + 2] = disp_off.to_bytes(2, "big")
            data[512 + op] = mode_id
    return data
