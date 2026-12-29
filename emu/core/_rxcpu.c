/*
 * Complete native C CPU core for Renesas RXv1/RXv2/RXv3 (Big-Endian MDE=0).
 *
 * Self-contained execution loop: executes every RX instruction in C directly
 * over MemoryBus backing buffers (`ram_low`, `ram_high`, `ext_ram`, `rom`,
 * `code`, `ext_flash`). Uses lightweight callbacks strictly for external bus
 * accesses (MMIO/DISPLAY_IO/FACI/NOR/unmapped), pushm_trace, hooks, and batch
 * loop accelerators — zero instruction-level Python<->C interleaving.
 */

#include <math.h>
#include <stdint.h>
#include <string.h>

#include "_onchip.h"

/* PSW bit positions */
#define PSW_C  (1u << 0)
#define PSW_Z  (1u << 1)
#define PSW_S  (1u << 2)
#define PSW_O  (1u << 3)
#define PSW_I  (1u << 16)
#define PSW_U  (1u << 17)
#define PSW_PM (1u << 20)

/* Stop reasons returned by rx_run_slice / rx_run_until */
#define STOP_MAX_STEPS    0
#define STOP_WAITING      1
#define STOP_RESCHEDULE   2
#define STOP_BREAKPOINT   3
#define STOP_TRAP         4
#define STOP_DEEP_STANDBY 5
#define STOP_SW_RESET     6

/* Trap codes stored in RxCpuState.trap_code */
#define TRAP_NONE      0
#define TRAP_BRK       1
#define TRAP_UNHANDLED 2
#define TRAP_FLOAT     3
#define TRAP_RANGE     4
#define TRAP_BUS       5

/* Fixed RX address map constants (matches emu/core/memory.py) */
#define RAM_HIGH_BASE  0x00FF0000u
#define EXT_FLASH_BASE 0x05000000u
#define EXT_RAM_BASE   0x07000000u
#define ROM_BASE       0xFFE00000u
#define NOR_PAGE_SIZE  0x00040000u

typedef uint32_t (*RxIoReadFn)(uint32_t addr, uint32_t size, uint32_t pc);
typedef void     (*RxIoWriteFn)(uint32_t addr, uint32_t size, uint32_t val, uint32_t pc);
typedef uint32_t (*RxFetchFn)(uint32_t addr, uint32_t pc);
typedef void     (*RxTraceFn)(uint32_t pc, uint32_t r0, uint32_t r1, uint32_t r2);
typedef int32_t  (*RxHookFn)(uint32_t pc);
typedef int32_t  (*RxBatchFn)(uint32_t pc, int32_t remaining);

typedef struct {
    /* Architectural state (persists across slices, zero copy) */
    uint32_t r[16];
    uint32_t pc;
    uint32_t psw;
    uint32_t isp;
    uint32_t usp;
    uint32_t intb;
    uint32_t bpsw;
    uint32_t bpc;
    uint32_t fintv;
    uint32_t fpsw;
    uint64_t acc;
    uint64_t steps;
    uint32_t last_pc;
    int32_t  remaining;
    int32_t  waiting;
    int32_t  reschedule_requested;

    /* Trap diagnostics */
    int32_t  trap_code;
    uint32_t trap_pc;
    uint32_t trap_info;

    /* Direct memory backing pointers */
    const uint8_t *code;
    uint32_t code_len;
    const uint8_t *rom;
    uint32_t rom_len;
    uint8_t *ram_low;
    uint32_t ram_low_size;
    uint8_t *ram_high;
    uint32_t ram_high_size;
    uint8_t *ext_ram;
    uint32_t ext_ram_size;
    const uint8_t *ext_flash;
    uint32_t ext_flash_len;
    uint32_t nor_page;

    /* Sorted PC tables */
    const uint32_t *batch_pcs;
    uint32_t batch_count;
    const uint32_t *trace_pcs;
    uint32_t trace_count;
    const uint32_t *hook_pcs;
    uint32_t hook_count;
    const uint32_t *bp_pcs;
    uint32_t bp_count;

    /* Direct byte-compare and unified on-chip peripheral block */
    const uint32_t *compare_pcs;
    uint32_t compare_count;
    uint8_t  poll_fast_enabled;
    uint8_t  _pad[3];
    RxOnchipState *onchip;

    /* External callbacks (invoked only for off-chip MMIO/device/trace/hook/batch) */
    RxIoReadFn    io_read;
    RxIoWriteFn   io_write;
    RxFetchFn     fetch_slow;
    RxTraceFn     trace_cb;
    RxHookFn      hook_cb;
    RxBatchFn     batch_cb;
} RxCpuState;

/* -- Bit / endian / sign helpers ------------------------------------------ */

static inline int32_t s8(uint32_t v)  { return (int32_t)(int8_t)(v & 0xFFu); }
static inline int32_t s16(uint32_t v) { return (int32_t)(int16_t)(v & 0xFFFFu); }
static inline int32_t s24(uint32_t v) {
    v &= 0xFFFFFFu;
    return (v & 0x800000u) ? (int32_t)(v - 0x1000000u) : (int32_t)v;
}

static inline uint32_t read_be16(const uint8_t *p) {
    return ((uint32_t)p[0] << 8) | (uint32_t)p[1];
}
static inline uint32_t read_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16)
         | ((uint32_t)p[2] << 8)  | (uint32_t)p[3];
}
static inline void write_be16(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)((v >> 8) & 0xFFu);
    p[1] = (uint8_t)(v & 0xFFu);
}
static inline void write_be32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)((v >> 16) & 0xFFu);
    p[2] = (uint8_t)((v >> 8) & 0xFFu);
    p[3] = (uint8_t)(v & 0xFFu);
}

static inline float u32_to_f32(uint32_t u) {
    float f;
    memcpy(&f, &u, sizeof(f));
    return f;
}
static inline uint32_t f32_to_u32(float f) {
    uint32_t u;
    memcpy(&u, &f, sizeof(u));
    return u;
}

static inline int has_pc(const uint32_t *pcs, uint32_t count, uint32_t pc) {
    uint32_t lo = 0, hi = count;
    while (lo < hi) {
        uint32_t mid = lo + ((hi - lo) >> 1);
        uint32_t v = pcs[mid];
        if (v == pc) return 1;
        if (v < pc) lo = mid + 1;
        else hi = mid;
    }
    return 0;
}

static inline int is_batch_op(uint32_t op) {
    return op == 0x47u || op == 0x58u || op == 0x5Cu || op == 0x5Fu || op == 0xF4u;
}

/* -- Memory access -------------------------------------------------------- */

static inline uint32_t fetch8(RxCpuState *s, uint32_t addr, uint32_t cur_pc) {
    uint32_t off = addr - ROM_BASE;
    if (off < s->code_len) {
        return (uint32_t)s->code[off];
    }
    if (addr < s->ram_low_size) {
        return (uint32_t)s->ram_low[addr ^ 3u];
    }
    return s->fetch_slow(addr, cur_pc);
}

static inline uint32_t fetch_le16(RxCpuState *s, uint32_t addr, uint32_t cur_pc) {
    uint32_t off = addr - ROM_BASE;
    if (off + 2u <= s->code_len && off <= s->code_len) {
        return (uint32_t)s->code[off] | ((uint32_t)s->code[off + 1u] << 8);
    }
    return fetch8(s, addr, cur_pc) | (fetch8(s, addr + 1u, cur_pc) << 8);
}

static inline uint32_t fetch_le24(RxCpuState *s, uint32_t addr, uint32_t cur_pc) {
    uint32_t off = addr - ROM_BASE;
    if (off + 3u <= s->code_len && off <= s->code_len) {
        return (uint32_t)s->code[off]
             | ((uint32_t)s->code[off + 1u] << 8)
             | ((uint32_t)s->code[off + 2u] << 16);
    }
    return fetch8(s, addr, cur_pc)
         | (fetch8(s, addr + 1u, cur_pc) << 8)
         | (fetch8(s, addr + 2u, cur_pc) << 16);
}

static inline uint32_t fetch_le32(RxCpuState *s, uint32_t addr, uint32_t cur_pc) {
    uint32_t off = addr - ROM_BASE;
    if (off + 4u <= s->code_len && off <= s->code_len) {
        return (uint32_t)s->code[off]
             | ((uint32_t)s->code[off + 1u] << 8)
             | ((uint32_t)s->code[off + 2u] << 16)
             | ((uint32_t)s->code[off + 3u] << 24);
    }
    return fetch8(s, addr, cur_pc)
         | (fetch8(s, addr + 1u, cur_pc) << 8)
         | (fetch8(s, addr + 2u, cur_pc) << 16)
         | (fetch8(s, addr + 3u, cur_pc) << 24);
}

static inline const uint8_t *resolve_read(const RxCpuState *s, uint32_t addr, uint32_t sz_bytes) {
    if (addr < s->ram_low_size && addr + sz_bytes <= s->ram_low_size) {
        return s->ram_low + addr;
    }
    if (addr >= ROM_BASE) {
        uint32_t off = addr - ROM_BASE;
        if (off < s->rom_len && off + sz_bytes <= s->rom_len) {
            return s->rom + off;
        }
    }
    if (addr >= RAM_HIGH_BASE) {
        uint32_t off = addr - RAM_HIGH_BASE;
        if (off < s->ram_high_size && off + sz_bytes <= s->ram_high_size) {
            return s->ram_high + off;
        }
    }
    if (s->ext_ram_size && addr >= EXT_RAM_BASE) {
        uint32_t off = addr - EXT_RAM_BASE;
        if (off < s->ext_ram_size && off + sz_bytes <= s->ext_ram_size) {
            return s->ext_ram + off;
        }
    }
    if (s->ext_flash_len && addr >= EXT_FLASH_BASE) {
        uint32_t base_off = addr - EXT_FLASH_BASE;
        uint32_t win_off = base_off + s->nor_page * NOR_PAGE_SIZE;
        if (base_off < s->ext_flash_len && win_off + sz_bytes <= s->ext_flash_len) {
            return s->ext_flash + win_off;
        }
    }
    return NULL;
}

static inline uint8_t *resolve_write(RxCpuState *s, uint32_t addr, uint32_t sz_bytes) {
    if (addr < s->ram_low_size && addr + sz_bytes <= s->ram_low_size) {
        return s->ram_low + addr;
    }
    if (addr >= RAM_HIGH_BASE) {
        uint32_t off = addr - RAM_HIGH_BASE;
        if (off < s->ram_high_size && off + sz_bytes <= s->ram_high_size) {
            return s->ram_high + off;
        }
    }
    if (s->ext_ram_size && addr >= EXT_RAM_BASE) {
        uint32_t off = addr - EXT_RAM_BASE;
        if (off < s->ext_ram_size && off + sz_bytes <= s->ext_ram_size) {
            return s->ext_ram + off;
        }
    }
    return NULL;
}

static inline uint32_t mem_read(RxCpuState *s, uint32_t addr, uint32_t sz_bytes, uint32_t cur_pc) {
    const uint8_t *p = resolve_read(s, addr, sz_bytes);
    if (p) {
        if (sz_bytes == 1u) return (uint32_t)p[0];
        if (sz_bytes == 2u) return read_be16(p);
        return read_be32(p);
    }
    if (s->onchip) {
        uint32_t val = 0u;
        if (onchip_mmio_read(s->onchip, addr, sz_bytes, s->steps, &val, &s->reschedule_requested)) {
            return val;
        }
    }
    return s->io_read(addr, sz_bytes, cur_pc);
}

static inline void mem_write(RxCpuState *s, uint32_t addr, uint32_t sz_bytes, uint32_t val, uint32_t cur_pc) {
    uint8_t *p = resolve_write(s, addr, sz_bytes);
    if (p) {
        if (sz_bytes == 1u) p[0] = (uint8_t)(val & 0xFFu);
        else if (sz_bytes == 2u) write_be16(p, val);
        else write_be32(p, val);
        return;
    }
    if (s->onchip) {
        if (onchip_mmio_write(s->onchip, addr, sz_bytes, val, s->steps, cur_pc, &s->reschedule_requested)) {
            return;
        }
    }
    s->io_write(addr, sz_bytes, val, cur_pc);
}

static inline uint32_t read_sz(RxCpuState *s, uint32_t addr, uint32_t sz, int is_signed, uint32_t cur_pc) {
    if (sz == 0u) {
        uint32_t v = mem_read(s, addr, 1u, cur_pc);
        return is_signed ? (uint32_t)s8(v) : (v & 0xFFu);
    }
    if (sz == 1u) {
        uint32_t v = mem_read(s, addr, 2u, cur_pc);
        return is_signed ? (uint32_t)s16(v) : (v & 0xFFFFu);
    }
    return mem_read(s, addr, 4u, cur_pc);
}

static inline void write_sz(RxCpuState *s, uint32_t addr, uint32_t sz, uint32_t val, uint32_t cur_pc) {
    mem_write(s, addr, 1u << sz, val, cur_pc);
}

static inline void push32(RxCpuState *s, uint32_t val, uint32_t cur_pc) {
    uint32_t sp = s->r[0] - 4u;
    s->r[0] = sp;
    mem_write(s, sp, 4u, val, cur_pc);
}

static inline uint32_t pop32(RxCpuState *s, uint32_t cur_pc) {
    uint32_t sp = s->r[0];
    uint32_t val = mem_read(s, sp, 4u, cur_pc);
    s->r[0] = sp + 4u;
    return val;
}

/* -- Control registers ---------------------------------------------------- */

static inline uint32_t read_cr(const RxCpuState *s, uint32_t cr) {
    switch (cr) {
        case 0:  return s->psw;
        case 2:  return (s->psw & PSW_U) ? s->r[0] : s->usp;
        case 3:  return s->fpsw;
        case 8:  return s->bpsw;
        case 9:  return s->bpc;
        case 10: return (s->psw & PSW_U) ? s->isp : s->r[0];
        case 11: return s->fintv;
        case 12: return s->intb;
        default: return 0u;
    }
}

static inline void write_cr(RxCpuState *s, uint32_t cr, uint32_t val) {
    switch (cr) {
        case 0: {
            int old_u = (s->psw & PSW_U) != 0;
            int new_u = (val & PSW_U) != 0;
            if (old_u != new_u) {
                if (old_u) { s->usp = s->r[0]; s->r[0] = s->isp; }
                else       { s->isp = s->r[0]; s->r[0] = s->usp; }
            }
            s->psw = val;
            break;
        }
        case 2:
            s->usp = val;
            if (s->psw & PSW_U) s->r[0] = val;
            break;
        case 3:  s->fpsw = val; break;
        case 8:  s->bpsw = val; break;
        case 9:  s->bpc = val; break;
        case 10:
            s->isp = val;
            if (!(s->psw & PSW_U)) s->r[0] = val;
            break;
        case 11: s->fintv = val; break;
        case 12: s->intb = val; break;
        default: break;
    }
}

/* -- Flags & ALU helpers -------------------------------------------------- */

static inline void set_zs(RxCpuState *s, uint32_t val) {
    uint32_t psw = s->psw & ~(PSW_Z | PSW_S);
    if (val == 0u) psw |= PSW_Z;
    else if (val & 0x80000000u) psw |= PSW_S;
    s->psw = psw;
}

static inline uint32_t add32(RxCpuState *s, uint32_t a, uint32_t b, uint32_t cin) {
    uint64_t res_u = (uint64_t)a + (uint64_t)b + (uint64_t)cin;
    uint32_t res = (uint32_t)res_u;
    uint32_t psw = s->psw & ~0xFu;
    if (res_u > 0xFFFFFFFFull) psw |= PSW_C;
    if (res == 0u) psw |= PSW_Z;
    if (res & 0x80000000u) psw |= PSW_S;
    if (((a ^ res) & (b ^ res)) & 0x80000000u) psw |= PSW_O;
    s->psw = psw;
    return res;
}

static inline uint32_t sub32(RxCpuState *s, uint32_t a, uint32_t b, uint32_t borrow) {
    int64_t res_s = (int64_t)(uint64_t)a - (int64_t)(uint64_t)b - (int64_t)borrow;
    uint32_t res = (uint32_t)res_s;
    uint32_t psw = s->psw & ~0xFu;
    if (res_s >= 0) psw |= PSW_C;
    if (res == 0u) psw |= PSW_Z;
    if (res & 0x80000000u) psw |= PSW_S;
    if (((a ^ b) & (a ^ res)) & 0x80000000u) psw |= PSW_O;
    s->psw = psw;
    return res;
}

static inline uint32_t shift32(RxCpuState *s, uint32_t kind, uint32_t value, uint32_t count) {
    uint32_t psw = s->psw & ~PSW_C;
    uint32_t res;
    if (kind == 2u) { /* SHLL */
        int64_t sval = (int64_t)(int32_t)value;
        int64_t wide = sval << count;
        res = (uint32_t)wide;
        int64_t sres = (int64_t)(int32_t)res;
        psw &= ~PSW_O;
        if (wide != sres) psw |= PSW_O;
        if (count && ((wide >> 32) & 1)) psw |= PSW_C;
    } else if (kind == 1u) { /* SHAR */
        int32_t sval = (int32_t)value;
        psw &= ~PSW_O;
        res = (uint32_t)(sval >> count);
        if (count && (((uint32_t)sval >> (count - 1u)) & 1u)) psw |= PSW_C;
    } else { /* SHLR */
        res = value >> count;
        if (count && ((value >> (count - 1u)) & 1u)) psw |= PSW_C;
    }
    psw &= ~(PSW_Z | PSW_S);
    if (res == 0u) psw |= PSW_Z;
    else if (res & 0x80000000u) psw |= PSW_S;
    s->psw = psw;
    return res;
}

static inline int cond_rx(uint32_t psw, uint32_t cc) {
    int c = (psw & PSW_C) != 0;
    int z = (psw & PSW_Z) != 0;
    int s = (psw & PSW_S) != 0;
    int o = (psw & PSW_O) != 0;
    switch (cc & 0xFu) {
        case 0x0: return z;
        case 0x1: return !z;
        case 0x2: return c;
        case 0x3: return !c;
        case 0x4: return c && !z;
        case 0x5: return !c || z;
        case 0x6: return !s;
        case 0x7: return s;
        case 0x8: return s == o;
        case 0x9: return s != o;
        case 0xA: return !z && (s == o);
        case 0xB: return z || (s != o);
        case 0xC: return o;
        case 0xD: return !o;
        case 0xE: return 1;
        default:  return 0;
    }
}

static inline int trap_out(RxCpuState *s, int32_t code, uint32_t pc, uint32_t info) {
    s->trap_code = code;
    s->trap_pc = pc;
    s->trap_info = info;
    return STOP_TRAP;
}

static inline uint32_t fetch_imm(RxCpuState *s, uint32_t addr, uint32_t li, uint32_t *ilen, uint32_t cur_pc) {
    if (li == 0u) { *ilen = 4u; return fetch_le32(s, addr, cur_pc); }
    if (li == 1u) { *ilen = 1u; return (uint32_t)s8(fetch8(s, addr, cur_pc)); }
    if (li == 2u) { *ilen = 2u; return (uint32_t)s16(fetch_le16(s, addr, cur_pc)); }
    *ilen = 3u;
    return (uint32_t)s24(fetch_le24(s, addr, cur_pc));
}

static inline uint32_t ea_ld(RxCpuState *s, uint32_t addr, uint32_t ld, uint32_t reg, uint32_t sz_bytes, uint32_t *elen, uint32_t cur_pc) {
    uint32_t base = s->r[reg];
    if (ld == 0u) { *elen = 0u; return base; }
    if (ld == 1u) { *elen = 1u; return base + fetch8(s, addr, cur_pc) * sz_bytes; }
    *elen = 2u;
    return base + fetch_le16(s, addr, cur_pc) * sz_bytes;
}

static inline void divu32(RxCpuState *s, uint32_t rd, uint32_t divisor) {
    if (divisor == 0u) {
        s->r[rd] = 0u;
        s->psw |= PSW_O;
    } else {
        s->r[rd] /= divisor;
        s->psw &= ~PSW_O;
    }
}

static inline void div32(RxCpuState *s, uint32_t rd, uint32_t val) {
    int32_t dividend = (int32_t)s->r[rd];
    int32_t divisor = (int32_t)val;
    if (divisor == 0 || (dividend == (int32_t)0x80000000u && divisor == -1)) {
        s->psw |= PSW_O;
    } else {
        s->r[rd] = (uint32_t)(dividend / divisor);
        s->psw &= ~PSW_O;
    }
}

static int float_op(RxCpuState *s, uint32_t op, uint32_t rd, uint32_t src, uint32_t cur_pc) {
    float result;
    if (op == 0x11u) {
        result = (float)(int32_t)src;
    } else if (op == 0x15u) {
        result = (float)src;
    } else if (op == 0x25u || op == 0x29u) {
        float b = u32_to_f32(src);
        if (!isfinite(b)) return trap_out(s, TRAP_FLOAT, cur_pc, op);
        uint32_t res = (uint32_t)(int64_t)b;
        s->r[rd] = res;
        set_zs(s, res);
        return 0;
    } else {
        float a = u32_to_f32(s->r[rd]);
        float b = u32_to_f32(src);
        if (op == 0x21u) { /* FCMP */
            s->psw &= ~(PSW_S | PSW_Z | PSW_O);
            if (isnan(a) || isnan(b)) s->psw |= PSW_O;
            else if (a == b) s->psw |= PSW_Z;
            else if (a < b) s->psw |= PSW_S;
            return 0;
        }
        if (op == 0x22u) result = a + b;
        else if (op == 0x23u) result = a * b;
        else if (op == 0x24u && b != 0.0f) result = a / b;
        else return trap_out(s, TRAP_FLOAT, cur_pc, op);
    }
    uint32_t res = f32_to_u32(result);
    s->r[rd] = res;
    set_zs(s, res);
    return 0;
}

static inline int is_ext_alu(uint32_t subop) {
    switch (subop) {
        case 0x00: case 0x02: case 0x04: case 0x05:
        case 0x06: case 0x07: case 0x08: case 0x09:
        case 0x0C: case 0x0D: case 0x10: case 0x11: case 0x15:
            return 1;
        default:
            return 0;
    }
}

static int exec_extended_alu(RxCpuState *s, uint32_t subop, uint32_t rd, uint32_t val, uint32_t rs, uint32_t ea, int has_ea, uint32_t sz, uint32_t cur_pc) {
    switch (subop) {
        case 0x00: s->r[rd] = sub32(s, s->r[rd], val, (s->psw & PSW_C) ? 0u : 1u); break;
        case 0x02: s->r[rd] = add32(s, s->r[rd], val, (s->psw & PSW_C) ? 1u : 0u); break;
        case 0x04: if ((int32_t)val > (int32_t)s->r[rd]) s->r[rd] = val; break;
        case 0x05: if ((int32_t)val < (int32_t)s->r[rd]) s->r[rd] = val; break;
        case 0x06: {
            int64_t res = (int64_t)(int32_t)s->r[rd] * (int64_t)(int32_t)val;
            s->r[rd] = (uint32_t)res;
            s->r[(rd + 1u) & 0xFu] = (uint32_t)((uint64_t)res >> 32);
            break;
        }
        case 0x07: {
            uint64_t res = (uint64_t)s->r[rd] * (uint64_t)val;
            s->r[rd] = (uint32_t)res;
            s->r[(rd + 1u) & 0xFu] = (uint32_t)(res >> 32);
            break;
        }
        case 0x08: div32(s, rd, val); break;
        case 0x09: divu32(s, rd, val); break;
        case 0x0C: set_zs(s, s->r[rd] & val); break;
        case 0x0D: { uint32_t res = s->r[rd] ^ val; s->r[rd] = res; set_zs(s, res); break; }
        case 0x10: {
            uint32_t tmp = s->r[rd];
            if (!has_ea) s->r[rs] = tmp;
            else write_sz(s, ea, sz, tmp, cur_pc);
            s->r[rd] = val;
            break;
        }
        case 0x11:
        case 0x15:
            return float_op(s, subop, rd, val, cur_pc);
        default:
            return trap_out(s, TRAP_UNHANDLED, cur_pc, subop);
    }
    return 0;
}

static inline int alu_2op(RxCpuState *s, uint32_t subop, uint32_t rd, uint32_t val, uint32_t cur_pc) {
    switch (subop) {
        case 0x0: s->r[rd] = sub32(s, s->r[rd], val, 0u); break;
        case 0x1: sub32(s, s->r[rd], val, 0u); break;
        case 0x2: s->r[rd] = add32(s, s->r[rd], val, 0u); break;
        case 0x3: s->r[rd] = s->r[rd] * val; break;
        case 0x4: { uint32_t res = s->r[rd] & val; s->r[rd] = res; set_zs(s, res); break; }
        case 0x5: { uint32_t res = s->r[rd] | val; s->r[rd] = res; set_zs(s, res); break; }
        case 0x7: s->r[rd] = sub32(s, s->r[rd], val, (s->psw & PSW_C) ? 0u : 1u); break;
        case 0x8: set_zs(s, s->r[rd] & val); break;
        default:  return trap_out(s, TRAP_UNHANDLED, cur_pc, subop);
    }
    return 0;
}

/* -- Main execution loop -------------------------------------------------- */

int rx_run_slice(RxCpuState *s) {
    s->reschedule_requested = 0;
    s->trap_code = TRAP_NONE;

    if (s->waiting) {
        return STOP_WAITING;
    }

    const uint32_t code_len = s->code_len;
    const uint32_t ram_sz = s->ram_low_size;
    const uint32_t ram_u32_limit = (ram_sz >= 4u) ? (ram_sz - 4u) : 0u;
    const uint32_t batch_count = s->batch_count;
    const uint32_t trace_count = s->trace_count;
    const uint32_t hook_count = s->hook_count;
    const uint32_t bp_count = s->bp_count;

    while (s->remaining > 0) {
        uint32_t cur_pc = s->pc;

        if (bp_count && has_pc(s->bp_pcs, bp_count, cur_pc)) {
            s->last_pc = cur_pc;
            return STOP_BREAKPOINT;
        }

        uint32_t off = cur_pc - ROM_BASE;
        uint32_t op;
        int is_rom_fast = (off + 7u <= code_len && off <= code_len);
        if (is_rom_fast) {
            op = (uint32_t)s->code[off];
        } else {
            op = fetch8(s, cur_pc, cur_pc);
            if (s->reschedule_requested) { s->reschedule_requested = 0; return STOP_RESCHEDULE; }
            if (s->trap_code) return STOP_TRAP;
        }

        if (batch_count && is_batch_op(op) && has_pc(s->batch_pcs, batch_count, cur_pc)) {
            if (op == 0xF4u && s->onchip && s->onchip->icu_enabled && s->onchip->timers_enabled
                && s->poll_fast_enabled && is_rom_fast && !bp_count && !hook_count
                && s->remaining >= 2 && s->code[off + 2u] == 0x20u && s->code[off + 3u] == 0xFEu) {
                uint32_t b1 = s->code[off + 1u];
                uint32_t poll_addr = s->r[b1 >> 4];
                if (!(b1 & 8u) && (b1 & 7u) == 0u && (poll_addr & 0xFFFFFF00u) == 0x00087000u) {
                    RxOnchipState *oc = s->onchip;
                    uint32_t vec = poll_addr & 0xFFu;
                    while (s->remaining >= 2) {
                        s->steps += 1u;
                        onchip_timers_sync_irqs(oc, s->steps, &s->reschedule_requested);
                        uint32_t ready = oc->icu_ir[vec] & 1u;
                        s->psw = (s->psw & ~(PSW_C | PSW_Z)) | (ready ? PSW_C : PSW_Z);
                        s->steps += 1u;
                        s->remaining -= 2;
                        s->last_pc = cur_pc + 2u;
                        if (ready) {
                            s->pc = cur_pc + 4u;
                            break;
                        }
                        s->pc = cur_pc;
                        if (s->reschedule_requested) { s->reschedule_requested = 0; return STOP_RESCHEDULE; }
                        if (s->remaining < 2) break;
                        int has_ev = 0;
                        uint64_t next_ev = onchip_timers_next_event_steps(oc, s->steps, &has_ev);
                        if (!has_ev) {
                            int32_t skip_steps = s->remaining & ~1;
                            if (skip_steps > 0) {
                                s->steps += (uint64_t)skip_steps;
                                s->remaining -= skip_steps;
                            }
                            break;
                        }
                        if (next_ev > s->steps + 1u) {
                            uint64_t skip_iters = (next_ev - s->steps) / 2u;
                            uint64_t max_iters = (uint64_t)(s->remaining / 2);
                            if (skip_iters > max_iters) skip_iters = max_iters;
                            if (skip_iters > 0u) {
                                uint64_t skip_steps = skip_iters * 2u;
                                s->steps += skip_steps;
                                s->remaining -= (int32_t)skip_steps;
                            }
                        }
                    }
                    if (s->reschedule_requested) { s->reschedule_requested = 0; return STOP_RESCHEDULE; }
                    continue;
                }
            }
            if (op == 0x47u && s->compare_count && !bp_count && !hook_count && s->remaining >= 7
                && has_pc(s->compare_pcs, s->compare_count, cur_pc)) {
                uint32_t r14 = s->r[14], r3 = s->r[3];
                if (r14 < r3) {
                    uint32_t total = r3 - r14;
                    uint32_t limit = (uint32_t)(s->remaining / 7);
                    uint32_t cmp_len = (total < limit) ? total : limit;
                    uint32_t r1 = s->r[1], r2 = s->r[2];
                    const uint8_t *p1 = resolve_read(s, r2, cmp_len);
                    const uint8_t *p2 = resolve_read(s, r1, cmp_len);
                    if (p1 && p2) {
                        uint32_t mismatch = cmp_len;
                        for (uint32_t i = 0u; i < cmp_len; i++) {
                            if (p1[i] != p2[i]) { mismatch = i; break; }
                        }
                        if (mismatch < cmp_len) {
                            uint32_t consumed = mismatch + 1u;
                            s->r[1] = r1 + consumed;
                            s->r[2] = r2 + consumed;
                            s->r[14] = r14 + consumed;
                            s->r[15] = p1[mismatch];
                            s->r[5] = p2[mismatch];
                            sub32(s, s->r[5], s->r[15], 0u);
                            s->pc = cur_pc + 16u;
                            s->last_pc = cur_pc + 14u;
                            uint32_t skipped = consumed * 7u;
                            s->steps += skipped;
                            s->remaining -= (int32_t)skipped;
                            continue;
                        } else if (cmp_len == total && (uint32_t)s->remaining >= total * 7u + 2u) {
                            s->r[1] = r1 + total;
                            s->r[2] = r2 + total;
                            s->r[14] = r14 + total;
                            s->r[15] = p1[total - 1u];
                            s->r[5] = p2[total - 1u];
                            sub32(s, s->r[14], r3, 0u);
                            s->pc = cur_pc + 16u;
                            s->last_pc = cur_pc + 2u;
                            uint32_t skipped = total * 7u + 2u;
                            s->steps += skipped;
                            s->remaining -= (int32_t)skipped;
                            continue;
                        } else {
                            s->r[1] = r1 + cmp_len;
                            s->r[2] = r2 + cmp_len;
                            s->r[14] = r14 + cmp_len;
                            s->r[15] = p1[cmp_len - 1u];
                            s->r[5] = p2[cmp_len - 1u];
                            sub32(s, 0u, 0u, 0u);
                            s->pc = cur_pc;
                            s->last_pc = cur_pc + 14u;
                            uint32_t skipped = cmp_len * 7u;
                            s->steps += skipped;
                            s->remaining -= (int32_t)skipped;
                            continue;
                        }
                    }
                }
            }
            s->last_pc = cur_pc;
            int32_t skipped = s->batch_cb(cur_pc, s->remaining);
            if (s->reschedule_requested) { s->reschedule_requested = 0; return STOP_RESCHEDULE; }
            if (s->trap_code) return STOP_TRAP;
            if (skipped > 0) {
                s->remaining -= skipped;
                continue;
            }
        }

        if (hook_count && has_pc(s->hook_pcs, hook_count, cur_pc)) {
            s->last_pc = cur_pc;
            int32_t handled = s->hook_cb(cur_pc);
            if (handled) {
                s->remaining -= 1;
                s->steps += 1;
                if (s->reschedule_requested) { s->reschedule_requested = 0; return STOP_RESCHEDULE; }
                if (s->waiting) return STOP_WAITING;
                if (s->trap_code) return STOP_TRAP;
                continue;
            }
        }

        s->last_pc = cur_pc;
        s->remaining -= 1;
        s->steps += 1;

        /* Fast-path inline fetch for ROM */
#define RF8(i)  (is_rom_fast ? (uint32_t)s->code[off + (i)] : fetch8(s, cur_pc + (i), cur_pc))
#define RF16(i) (is_rom_fast ? ((uint32_t)s->code[off + (i)] | ((uint32_t)s->code[off + (i) + 1u] << 8)) : fetch_le16(s, cur_pc + (i), cur_pc))
#define RF24(i) (is_rom_fast ? ((uint32_t)s->code[off + (i)] | ((uint32_t)s->code[off + (i) + 1u] << 8) | ((uint32_t)s->code[off + (i) + 2u] << 16)) : fetch_le24(s, cur_pc + (i), cur_pc))
#define RF32(i) (is_rom_fast ? ((uint32_t)s->code[off + (i)] | ((uint32_t)s->code[off + (i) + 1u] << 8) | ((uint32_t)s->code[off + (i) + 2u] << 16) | ((uint32_t)s->code[off + (i) + 3u] << 24)) : fetch_le32(s, cur_pc + (i), cur_pc))

        if (op == 0xFB) { /* MOV.L #imm, Rd */
            uint32_t b1 = RF8(1);
            if ((b1 & 3u) != 2u) return trap_out(s, TRAP_UNHANDLED, cur_pc, op);
            uint32_t li = (b1 >> 2) & 3u;
            uint32_t ilen;
            s->r[b1 >> 4] = fetch_imm(s, cur_pc + 2u, li, &ilen, cur_pc);
            s->pc = cur_pc + 2u + ilen;
        } else if (op == 0xEF) { /* MOV.L Rs, Rd */
            uint32_t b1 = RF8(1);
            s->r[b1 & 0xFu] = s->r[b1 >> 4];
            s->pc = cur_pc + 2u;
        } else if (op == 0x61) { /* CMP #uimm4, Rd */
            uint32_t b1 = RF8(1);
            sub32(s, s->r[b1 & 0xFu], b1 >> 4, 0u);
            s->pc = cur_pc + 2u;
        } else if (op >= 0xC0 && op <= 0xEE) { /* MOV.B/W/L mem<->reg */
            uint32_t sz = (op >> 4) - 0xCu;
            uint32_t scale = 1u << sz;
            uint32_t ldd = (op >> 2) & 3u;
            uint32_t lds = op & 3u;
            uint32_t b1 = RF8(1);
            uint32_t rs, rd;
            if (lds == 3u && ldd != 3u) { rd = b1 >> 4; rs = b1 & 0xFu; }
            else                         { rs = b1 >> 4; rd = b1 & 0xFu; }
            uint32_t pos = 2u;
            uint32_t val;
            if (lds == 3u) {
                val = s->r[rs];
                if (sz == 0u) val = (uint32_t)s8(val);
                else if (sz == 1u) val = (uint32_t)s16(val);
            } else {
                uint32_t ea_s = s->r[rs];
                if (lds == 1u) { ea_s += RF8(pos) * scale; pos += 1u; }
                else if (lds == 2u) { ea_s += RF16(pos) * scale; pos += 2u; }
                val = read_sz(s, ea_s, sz, 1, cur_pc);
            }
            if (ldd == 3u) {
                s->r[rd] = val;
            } else {
                uint32_t ea_d = s->r[rd];
                if (ldd == 1u) { ea_d += RF8(pos) * scale; pos += 1u; }
                else if (ldd == 2u) { ea_d += RF16(pos) * scale; pos += 2u; }
                write_sz(s, ea_d, sz, val, cur_pc);
            }
            s->pc = cur_pc + pos;
        } else if (op >= 0x80 && op <= 0xAF) { /* MOV.B/W/L dsp5 */
            uint32_t sz = (op >> 4) - 8u;
            uint32_t b1 = RF8(1);
            uint32_t dsp = (((op & 7u) << 2) | ((b1 >> 6) & 2u) | ((b1 >> 3) & 1u)) << sz;
            uint32_t r_hi = (b1 >> 4) & 7u;
            uint32_t r_lo = b1 & 7u;
            uint32_t ea = s->r[r_hi] + dsp;
            if (op & 8u) s->r[r_lo] = read_sz(s, ea, sz, 1, cur_pc);
            else         write_sz(s, ea, sz, s->r[r_lo], cur_pc);
            s->pc = cur_pc + 2u;
        } else if (op >= 0xB0 && op <= 0xBF) { /* MOVU.B/W dsp5 */
            uint32_t sz = (op & 8u) ? 1u : 0u;
            uint32_t b1 = RF8(1);
            uint32_t dsp = (((op & 7u) << 2) | ((b1 >> 6) & 2u) | ((b1 >> 3) & 1u)) << sz;
            s->r[b1 & 7u] = read_sz(s, s->r[(b1 >> 4) & 7u] + dsp, sz, 0, cur_pc);
            s->pc = cur_pc + 2u;
        } else if (op >= 0x40 && op <= 0x5F) {
            uint32_t subop = (op >> 2) & 7u;
            uint32_t ld = op & 3u;
            uint32_t b1 = RF8(1);
            uint32_t rs = b1 >> 4;
            uint32_t rd = b1 & 0xFu;
            if (subop == 6u) { /* MOVU.B */
                if (ld == 3u) { s->r[rd] = s->r[rs] & 0xFFu; s->pc = cur_pc + 2u; }
                else { uint32_t elen; uint32_t ea = ea_ld(s, cur_pc + 2u, ld, rs, 1u, &elen, cur_pc); s->r[rd] = mem_read(s, ea, 1u, cur_pc); s->pc = cur_pc + 2u + elen; }
            } else if (subop == 7u) { /* MOVU.W */
                if (ld == 3u) { s->r[rd] = s->r[rs] & 0xFFFFu; s->pc = cur_pc + 2u; }
                else { uint32_t elen; uint32_t ea = ea_ld(s, cur_pc + 2u, ld, rs, 2u, &elen, cur_pc); s->r[rd] = mem_read(s, ea, 2u, cur_pc); s->pc = cur_pc + 2u + elen; }
            } else {
                uint32_t val, ilen = 2u;
                if (ld == 3u) val = s->r[rs];
                else { uint32_t elen; uint32_t ea = ea_ld(s, cur_pc + 2u, ld, rs, 1u, &elen, cur_pc); val = mem_read(s, ea, 1u, cur_pc); ilen = 2u + elen; }
                if (alu_2op(s, subop, rd, val, cur_pc)) return STOP_TRAP;
                s->pc = cur_pc + ilen;
            }
        } else if (op >= 0x60 && op <= 0x6F) {
            uint32_t b1 = RF8(1);
            uint32_t hi = b1 >> 4;
            uint32_t lo = b1 & 0xFu;
            if (op == 0x60)      { s->r[lo] = sub32(s, s->r[lo], hi, 0u); s->pc = cur_pc + 2u; }
            else if (op == 0x62) { s->r[lo] = add32(s, s->r[lo], hi, 0u); s->pc = cur_pc + 2u; }
            else if (op == 0x63) { s->r[lo] = s->r[lo] * hi; s->pc = cur_pc + 2u; }
            else if (op == 0x64) { uint32_t res = s->r[lo] & hi; s->r[lo] = res; set_zs(s, res); s->pc = cur_pc + 2u; }
            else if (op == 0x65) { uint32_t res = s->r[lo] | hi; s->r[lo] = res; set_zs(s, res); s->pc = cur_pc + 2u; }
            else if (op == 0x66) { s->r[lo] = hi; s->pc = cur_pc + 2u; }
            else if (op == 0x67) { s->r[0] += b1 * 4u; s->pc = pop32(s, cur_pc); }
            else if (op >= 0x68 && op <= 0x6D) { s->r[lo] = shift32(s, (op - 0x68u) >> 1, s->r[lo], ((op & 1u) << 4) | hi); s->pc = cur_pc + 2u; }
            else if (op == 0x6E) { /* PUSHM */
                if (trace_count && has_pc(s->trace_pcs, trace_count, cur_pc)) {
                    s->trace_cb(cur_pc, s->r[0], s->r[1], s->r[2]);
                }
                int32_t count = (int32_t)lo - (int32_t)hi + 1;
                uint32_t nbytes = (count > 0) ? ((uint32_t)count * 4u) : 0u;
                uint32_t sp = s->r[0];
                if (count > 0 && sp >= nbytes && sp <= ram_sz) {
                    for (int32_t reg = (int32_t)lo; reg >= (int32_t)hi; reg--) {
                        sp -= 4u;
                        write_be32(s->ram_low + sp, s->r[reg]);
                    }
                    s->r[0] = sp;
                } else {
                    for (int32_t reg = (int32_t)lo; reg >= (int32_t)hi; reg--) {
                        push32(s, s->r[reg], cur_pc);
                    }
                }
                s->pc = cur_pc + 2u;
            } else { /* 0x6F POPM */
                int32_t count = (int32_t)lo - (int32_t)hi + 1;
                uint32_t nbytes = (count > 0) ? ((uint32_t)count * 4u) : 0u;
                uint32_t sp = s->r[0];
                if (count > 0 && sp <= ram_sz && ram_sz - sp >= nbytes) {
                    for (int32_t reg = (int32_t)hi; reg <= (int32_t)lo; reg++) {
                        s->r[reg] = read_be32(s->ram_low + sp);
                        sp += 4u;
                    }
                    s->r[0] = sp;
                } else {
                    for (int32_t reg = (int32_t)hi; reg <= (int32_t)lo; reg++) {
                        s->r[reg] = pop32(s, cur_pc);
                    }
                }
                s->pc = cur_pc + 2u;
            }
        } else if (op >= 0x20 && op <= 0x2E) { /* BCnd.B / BRA.B */
            s->pc = cur_pc + (cond_rx(s->psw, op & 0xFu) ? (uint32_t)s8(RF8(1)) : 2u);
        } else if (op >= 0x10 && op <= 0x1F) { /* BEQ.S / BNE.S */
            uint32_t disp = op & 7u; if (disp < 3u) disp += 8u;
            s->pc = cur_pc + (cond_rx(s->psw, (op >> 3) & 1u) ? disp : 1u);
        } else if (op >= 0x08 && op <= 0x0F) { /* BRA.S */
            uint32_t disp = op & 7u; if (disp < 3u) disp += 8u;
            s->pc = cur_pc + disp;
        } else if (op == 0x02) { /* RTS */
            uint32_t sp = s->r[0];
            if (sp <= ram_u32_limit) { s->pc = read_be32(s->ram_low + sp); s->r[0] = sp + 4u; }
            else { s->pc = pop32(s, cur_pc); }
        } else if (op == 0x03) { /* NOP */
            uint32_t nxt = cur_pc + 1u;
            if (!bp_count && !hook_count && is_rom_fast) {
                uint32_t noff = off + 1u;
                while (noff < code_len && s->code[noff] == 0x03) noff++;
                nxt = ROM_BASE + noff;
            }
            s->pc = nxt;
        } else if (op == 0x04) { /* BRA.A */
            s->pc = cur_pc + (uint32_t)s24(RF24(1));
        } else if (op == 0x05) { /* BSR.A */
            uint32_t disp = (uint32_t)s24(RF24(1));
            push32(s, cur_pc + 4u, cur_pc);
            s->pc = cur_pc + disp;
        } else if (op == 0x06) { /* 2-op / extended ALU */
            uint32_t b1 = RF8(1);
            uint32_t mi = b1 >> 6;
            uint32_t subop = (b1 >> 2) & 0xFu;
            uint32_t ld = b1 & 3u;
            uint32_t sz = (mi == 0u) ? 0u : (mi == 2u ? 2u : 1u);
            int extended = (subop == 8u);
            if (extended) {
                subop = RF8(2);
                if (!is_ext_alu(subop) || (subop == 2u && mi != 2u)) {
                    return trap_out(s, TRAP_UNHANDLED, cur_pc, (0x06u << 8) | subop);
                }
            }
            uint32_t len = extended ? 4u : 3u;
            uint32_t regs = RF8(len - 1u);
            uint32_t rs = regs >> 4, rd = regs & 0xFu;
            uint32_t ea = 0u, val;
            int has_ea = 0;
            if (ld == 3u) {
                val = s->r[rs];
            } else {
                uint32_t elen;
                ea = ea_ld(s, cur_pc + len, ld, rs, 1u << sz, &elen, cur_pc);
                has_ea = 1;
                val = read_sz(s, ea, sz, mi < 2u, cur_pc);
                len += elen;
            }
            if (extended) {
                if (exec_extended_alu(s, subop, rd, val, rs, ea, has_ea, sz, cur_pc)) return STOP_TRAP;
            } else {
                if (alu_2op(s, subop, rd, val, cur_pc)) return STOP_TRAP;
            }
            s->pc = cur_pc + len;
        } else if (op == 0x38) { s->pc = cur_pc + (uint32_t)s16(RF16(1)); }
        else if (op == 0x39)   { uint32_t disp = (uint32_t)s16(RF16(1)); push32(s, cur_pc + 3u, cur_pc); s->pc = cur_pc + disp; }
        else if (op == 0x3A)   { s->pc = cur_pc + ((s->psw & PSW_Z) ? (uint32_t)s16(RF16(1)) : 3u); }
        else if (op == 0x3B)   { s->pc = cur_pc + (!(s->psw & PSW_Z) ? (uint32_t)s16(RF16(1)) : 3u); }
        else if (op >= 0x3C && op <= 0x3E) { /* MOV.sz #uimm8, dsp5[Rd] */
            uint32_t sz = op - 0x3Cu;
            uint32_t b1 = RF8(1);
            uint32_t disp = (((b1 & 0x80u) >> 3) | (b1 & 0xFu)) << sz;
            uint32_t rd = (b1 >> 4) & 7u;
            write_sz(s, s->r[rd] + disp, sz, RF8(2), cur_pc);
            s->pc = cur_pc + 3u;
        } else if (op == 0x3F) { /* RTSD #imm8, Rlo-Rhi */
            uint32_t b1 = RF8(1);
            uint32_t imm = RF8(2) * 4u;
            uint32_t r_lo = b1 >> 4, r_hi = b1 & 0xFu;
            int32_t nregs = (int32_t)r_hi - (int32_t)r_lo + 1;
            uint32_t sp = s->r[0] + imm - (uint32_t)nregs * 4u;
            uint32_t need = (uint32_t)(nregs + 1) * 4u;
            if (nregs >= 0 && sp <= ram_sz && ram_sz - sp >= need) {
                for (uint32_t reg = r_lo; reg <= r_hi; reg++) {
                    s->r[reg] = read_be32(s->ram_low + sp);
                    sp += 4u;
                }
                s->pc = read_be32(s->ram_low + sp);
                s->r[0] = sp + 4u;
            } else {
                s->r[0] = sp;
                for (uint32_t reg = r_lo; reg <= r_hi; reg++) s->r[reg] = pop32(s, cur_pc);
                s->pc = pop32(s, cur_pc);
            }
        } else if (op >= 0x70 && op <= 0x73) { /* ADD #imm, Rs, Rd */
            uint32_t b1 = RF8(1);
            uint32_t ilen;
            uint32_t imm = fetch_imm(s, cur_pc + 2u, op & 3u, &ilen, cur_pc);
            s->r[b1 & 0xFu] = add32(s, s->r[b1 >> 4], imm, 0u);
            s->pc = cur_pc + 2u + ilen;
        } else if (op >= 0x74 && op <= 0x77) {
            uint32_t li = op & 3u;
            uint32_t b1 = RF8(1);
            uint32_t sub = b1 >> 4, rd = b1 & 0xFu;
            uint32_t ilen;
            uint32_t imm = fetch_imm(s, cur_pc + 2u, li, &ilen, cur_pc);
            if (sub == 0u)      sub32(s, s->r[rd], imm, 0u);
            else if (sub == 1u) s->r[rd] = s->r[rd] * imm;
            else if (sub == 2u) { uint32_t res = s->r[rd] & imm; s->r[rd] = res; set_zs(s, res); }
            else if (sub == 3u) { uint32_t res = s->r[rd] | imm; s->r[rd] = res; set_zs(s, res); }
            else if (sub == 4u && li == 1u) s->r[rd] = RF8(2);
            else if (sub == 5u && li == 1u) sub32(s, s->r[rd], RF8(2), 0u);
            else return trap_out(s, TRAP_UNHANDLED, cur_pc, op);
            s->pc = cur_pc + 2u + ilen;
        } else if (op >= 0x78 && op <= 0x7D) {
            uint32_t b1 = RF8(1);
            uint32_t imm5 = ((op & 1u) << 4) | (b1 >> 4);
            uint32_t rd = b1 & 0xFu;
            uint32_t kind = (op - 0x78u) >> 1;
            if (kind == 0u)      s->r[rd] |= (1u << imm5);
            else if (kind == 1u) s->r[rd] &= ~(1u << imm5);
            else                 s->psw = (s->psw & ~(PSW_C | PSW_Z)) | (((s->r[rd] >> imm5) & 1u) ? PSW_C : PSW_Z);
            s->pc = cur_pc + 2u;
        } else if (op == 0x7E) {
            uint32_t b1 = RF8(1);
            uint32_t sub = b1 >> 4, rd = b1 & 0xFu;
            switch (sub) {
                case 0x0: { uint32_t res = ~s->r[rd]; s->r[rd] = res; set_zs(s, res); break; }
                case 0x1: s->r[rd] = sub32(s, 0u, s->r[rd], 0u); break;
                case 0x2: { int32_t v = (int32_t)s->r[rd]; uint32_t res = (uint32_t)(v < 0 ? -v : v); s->r[rd] = res; set_zs(s, res); break; }
                case 0x3:
                    if ((s->psw & PSW_O) && (s->psw & PSW_S)) s->r[rd] = 0x7FFFFFFFu;
                    else if ((s->psw & PSW_O) && !(s->psw & PSW_S)) s->r[rd] = 0x80000000u;
                    break;
                case 0x4: { uint32_t cin = (s->psw & PSW_C) ? 1u : 0u; uint32_t v = s->r[rd]; uint32_t res = (v >> 1) | (cin << 31); s->psw = (s->psw & ~PSW_C) | ((v & 1u) ? PSW_C : 0u); set_zs(s, res); s->r[rd] = res; break; }
                case 0x5: { uint32_t cin = (s->psw & PSW_C) ? 1u : 0u; uint32_t v = s->r[rd]; uint32_t res = (v << 1) | cin; s->psw = (s->psw & ~PSW_C) | ((v & 0x80000000u) ? PSW_C : 0u); set_zs(s, res); s->r[rd] = res; break; }
                case 0x8: s->r[0] -= 4u; mem_write(s, s->r[0], 1u, s->r[rd], cur_pc); break;
                case 0x9: s->r[0] -= 4u; mem_write(s, s->r[0], 2u, s->r[rd], cur_pc); break;
                case 0xA: push32(s, s->r[rd], cur_pc); break;
                case 0xB: s->r[rd] = pop32(s, cur_pc); break;
                case 0xC: push32(s, read_cr(s, rd), cur_pc); break;
                case 0xE: write_cr(s, rd, pop32(s, cur_pc)); break;
                default:  return trap_out(s, TRAP_UNHANDLED, cur_pc, (0x7Eu << 8) | b1);
            }
            s->pc = cur_pc + 2u;
        } else if (op == 0x7F) {
            uint32_t b1 = RF8(1);
            uint32_t sub = b1 >> 4, rs = b1 & 0xFu;
            if (sub == 0x0u)      { s->pc = s->r[rs]; }
            else if (sub == 0x1u) { uint32_t target = s->r[rs]; push32(s, cur_pc + 2u, cur_pc); s->pc = target; }
            else if (sub == 0x4u) { s->pc = cur_pc + s->r[rs]; }
            else if (sub == 0x5u) { uint32_t off_l = s->r[rs]; push32(s, cur_pc + 2u, cur_pc); s->pc = cur_pc + off_l; }
            else if (b1 >= 0x80u && b1 <= 0x82u) { /* SUNTIL */
                uint32_t sz = b1 - 0x80u, scale = 1u << sz;
                uint32_t cnt = s->r[3], s1 = s->r[1];
                uint32_t mask = (scale == 4u) ? 0xFFFFFFFFu : ((1u << (8u * scale)) - 1u);
                uint32_t target = s->r[2] & mask;
                int found = 0;
                while (cnt > 0u) {
                    uint32_t val = read_sz(s, s1, sz, 0, cur_pc);
                    s1 += scale; cnt--;
                    if (val == target) { found = 1; break; }
                }
                s->r[1] = s1; s->r[3] = cnt;
                s->psw = (s->psw & ~PSW_Z) | (found ? PSW_Z : 0u);
                s->pc = cur_pc + 2u;
            } else if (b1 >= 0x84u && b1 <= 0x86u) { /* SWHILE */
                uint32_t sz = b1 - 0x84u, scale = 1u << sz;
                uint32_t cnt = s->r[3], s1 = s->r[1];
                uint32_t mask = (scale == 4u) ? 0xFFFFFFFFu : ((1u << (8u * scale)) - 1u);
                uint32_t target = s->r[2] & mask;
                int mismatch = 0;
                while (cnt > 0u) {
                    uint32_t val = read_sz(s, s1, sz, 0, cur_pc);
                    s1 += scale; cnt--;
                    if (val != target) { mismatch = 1; break; }
                }
                s->r[1] = s1; s->r[3] = cnt;
                s->psw = (s->psw & ~PSW_Z) | (!mismatch ? PSW_Z : 0u);
                s->pc = cur_pc + 2u;
            } else if (b1 == 0x83u) { /* SCMPU */
                uint32_t cnt = s->r[3], s1 = s->r[1], s2 = s->r[2];
                int c_flag = 1, z_flag = 1;
                while (cnt > 0u) {
                    uint32_t ba = mem_read(s, s1, 1u, cur_pc);
                    uint32_t bb = mem_read(s, s2, 1u, cur_pc);
                    s1++; s2++; cnt--;
                    if (ba != bb) { z_flag = 0; c_flag = (ba >= bb); break; }
                    if (ba == 0u) break;
                }
                s->r[1] = s1; s->r[2] = s2; s->r[3] = cnt;
                s->psw = (s->psw & ~(PSW_C | PSW_Z)) | (c_flag ? PSW_C : 0u) | (z_flag ? PSW_Z : 0u);
                s->pc = cur_pc + 2u;
            } else if (b1 == 0x87u) { /* SMOVU */
                uint32_t cnt = s->r[3], src = s->r[2], dst = s->r[1];
                while (cnt > 0u) {
                    uint32_t ch = mem_read(s, src, 1u, cur_pc);
                    mem_write(s, dst, 1u, ch, cur_pc);
                    src++; dst++; cnt--;
                    if (ch == 0u) break;
                }
                s->r[1] = dst; s->r[2] = src; s->r[3] = cnt;
                s->pc = cur_pc + 2u;
            } else if (b1 >= 0x88u && b1 <= 0x8Au) { /* SSTR.B/W/L */
                uint32_t sz = b1 - 0x88u, scale = 1u << sz;
                uint32_t cnt = s->r[3], val = s->r[2], dst = s->r[1];
                if (cnt > 0x1000000u) return trap_out(s, TRAP_RANGE, cur_pc, cnt);
                if (cnt) {
                    uint8_t *wp = resolve_write(s, dst, cnt * scale);
                    if (wp) {
                        if (sz == 0u) {
                            memset(wp, (int)(val & 0xFFu), cnt);
                        } else if (sz == 1u) {
                            uint8_t hi = (uint8_t)((val >> 8) & 0xFFu), lo = (uint8_t)(val & 0xFFu);
                            for (uint32_t i = 0u; i < cnt; i++) { wp[i * 2u] = hi; wp[i * 2u + 1u] = lo; }
                        } else {
                            for (uint32_t i = 0u; i < cnt; i++) write_be32(wp + i * 4u, val);
                        }
                    } else if (cnt * scale <= 0x10000u) {
                        for (uint32_t i = 0u; i < cnt; i++) mem_write(s, dst + i * scale, scale, val, cur_pc);
                    }
                    dst += cnt * scale;
                }
                s->r[1] = dst; s->r[3] = 0u;
                s->pc = cur_pc + 2u;
            } else if (b1 == 0x8Fu) { /* SMOVF */
                uint32_t cnt = s->r[3], src = s->r[2], dst = s->r[1];
                if (cnt > 0x1000000u) return trap_out(s, TRAP_RANGE, cur_pc, cnt);
                if (cnt) {
                    uint32_t diff = dst - src;
                    const uint8_t *rp = resolve_read(s, src, cnt);
                    uint8_t *wp = resolve_write(s, dst, cnt);
                    if (diff > 0u && diff < cnt) {
                        for (uint32_t i = 0u; i < cnt; i++) mem_write(s, dst + i, 1u, mem_read(s, src + i, 1u, cur_pc), cur_pc);
                    } else if (rp && wp) {
                        memmove(wp, rp, cnt);
                    } else {
                        for (uint32_t i = 0u; i < cnt; i++) mem_write(s, dst + i, 1u, mem_read(s, src + i, 1u, cur_pc), cur_pc);
                    }
                    dst += cnt; src += cnt;
                }
                s->r[1] = dst; s->r[2] = src; s->r[3] = 0u;
                s->pc = cur_pc + 2u;
            } else if (b1 == 0x8Bu) { /* SMOVB */
                uint32_t cnt = s->r[3], src = s->r[2], dst = s->r[1];
                for (uint32_t i = 0u; i < cnt; i++) {
                    mem_write(s, dst, 1u, mem_read(s, src, 1u, cur_pc), cur_pc);
                    dst--; src--;
                }
                s->r[1] = dst; s->r[2] = src; s->r[3] = 0u;
                s->pc = cur_pc + 2u;
            } else if (sub == 0xAu) { /* SETPSW */
                uint32_t bit = b1 & 0xFu;
                if (bit == 0x8u) s->psw |= PSW_I;
                else if (bit == 0x9u) write_cr(s, 0u, s->psw | PSW_U);
                else if (bit <= 0x3u) s->psw |= (1u << bit);
                s->pc = cur_pc + 2u;
            } else if (sub == 0xBu) { /* CLRPSW */
                uint32_t bit = b1 & 0xFu;
                if (bit == 0x8u) s->psw &= ~PSW_I;
                else if (bit == 0x9u) write_cr(s, 0u, s->psw & ~PSW_U);
                else if (bit <= 0x3u) s->psw &= ~(1u << bit);
                s->pc = cur_pc + 2u;
            } else if (b1 == 0x95u) { /* RTE */
                uint32_t new_pc = pop32(s, cur_pc);
                uint32_t new_psw = pop32(s, cur_pc);
                s->pc = new_pc;
                write_cr(s, 0u, new_psw);
            } else if (b1 == 0x96u) { /* WAIT */
                s->psw |= PSW_I;
                s->waiting = 1;
                s->pc = cur_pc + 2u;
                return STOP_WAITING;
            } else {
                return trap_out(s, TRAP_UNHANDLED, cur_pc, (0x7Fu << 8) | b1);
            }
        } else if (op >= 0xF0 && op <= 0xF2) { /* BSET/BCLR mem */
            uint32_t ld = op & 3u, b1 = RF8(1);
            uint32_t rd = b1 >> 4, is_clr = (b1 & 8u) != 0, bit = b1 & 7u;
            uint32_t elen; uint32_t ea = ea_ld(s, cur_pc + 2u, ld, rd, 1u, &elen, cur_pc);
            uint32_t val = mem_read(s, ea, 1u, cur_pc);
            if (is_clr) val &= ~(1u << bit); else val |= (1u << bit);
            mem_write(s, ea, 1u, val, cur_pc);
            s->pc = cur_pc + 2u + elen;
        } else if (op >= 0xF4 && op <= 0xF6) { /* BTST mem */
            uint32_t ld = op & 3u, b1 = RF8(1);
            uint32_t rd = b1 >> 4, bit = b1 & 7u;
            uint32_t elen; uint32_t ea = ea_ld(s, cur_pc + 2u, ld, rd, 1u, &elen, cur_pc);
            uint32_t val = mem_read(s, ea, 1u, cur_pc);
            s->psw = (s->psw & ~(PSW_C | PSW_Z)) | (((val >> bit) & 1u) ? PSW_C : PSW_Z);
            s->pc = cur_pc + 2u + elen;
        } else if (op >= 0xF8 && op <= 0xFA) { /* MOV.sz #imm, mem */
            uint32_t ld = op & 3u, b1 = RF8(1);
            uint32_t rd = b1 >> 4, li = (b1 >> 2) & 3u, sz = b1 & 3u;
            uint32_t elen, ilen;
            uint32_t ea = ea_ld(s, cur_pc + 2u, ld, rd, 1u << sz, &elen, cur_pc);
            uint32_t imm = fetch_imm(s, cur_pc + 2u + elen, li, &ilen, cur_pc);
            write_sz(s, ea, sz, imm, cur_pc);
            s->pc = cur_pc + 2u + elen + ilen;
        } else if (op == 0xFC) {
            uint32_t b1 = RF8(1), b2 = RF8(2);
            uint32_t subop = b1 >> 2, ld = b1 & 3u;
            uint32_t rs = b2 >> 4, rd = b2 & 0xFu;
            uint32_t ilen = 3u;
            if (subop >= 0x18u && subop <= 0x1Bu) {
                uint32_t tmp = rd; rd = rs; rs = tmp;
                uint32_t bit = s->r[rs] & ((ld == 3u) ? 31u : 7u);
                uint32_t ea = 0u, val;
                if (ld == 3u) val = s->r[rd];
                else { uint32_t elen; ea = ea_ld(s, cur_pc + 3u, ld, rd, 1u, &elen, cur_pc); ilen += elen; val = mem_read(s, ea, 1u, cur_pc); }
                uint32_t mask = 1u << bit;
                if (subop == 0x1Au) { s->psw = (s->psw & ~(PSW_C | PSW_Z)) | ((val & mask) ? PSW_C : PSW_Z); }
                else {
                    if (subop == 0x18u) val |= mask;
                    else if (subop == 0x19u) val &= ~mask;
                    else val ^= mask;
                    if (ld == 3u) s->r[rd] = val; else mem_write(s, ea, 1u, val, cur_pc);
                }
                s->pc = cur_pc + ilen;
            } else if (subop >= 0x34u) {
                uint32_t dest = rs, cc = rd;
                if (subop <= 0x36u) {
                    uint32_t sz = subop - 0x34u;
                    uint32_t res = cond_rx(s->psw, cc) ? 1u : 0u;
                    if (ld == 3u) {
                        if (sz == 0u) s->r[dest] = (s->r[dest] & 0xFFFFFF00u) | res;
                        else if (sz == 1u) s->r[dest] = (s->r[dest] & 0xFFFF0000u) | res;
                        else s->r[dest] = res;
                    } else {
                        uint32_t elen; uint32_t ea = ea_ld(s, cur_pc + 3u, ld, dest, 1u << sz, &elen, cur_pc);
                        write_sz(s, ea, sz, res, cur_pc);
                        ilen += elen;
                    }
                } else if (subop >= 0x38u && subop <= 0x3Fu) {
                    uint32_t bit = subop & 7u;
                    uint32_t elen; uint32_t ea = ea_ld(s, cur_pc + 3u, ld, dest, 1u, &elen, cur_pc);
                    uint32_t cur = mem_read(s, ea, 1u, cur_pc);
                    if (cc == 0xFu) cur ^= (1u << bit);
                    else if (cond_rx(s->psw, cc)) cur |= (1u << bit);
                    else cur &= ~(1u << bit);
                    mem_write(s, ea, 1u, cur, cur_pc);
                    ilen += elen;
                } else {
                    return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFCu << 16) | (b1 << 8) | b2);
                }
                s->pc = cur_pc + ilen;
            } else {
                uint32_t sz = is_ext_alu(subop) ? 0u : 2u;
                uint32_t ea = 0u, val;
                int has_ea = 0;
                if (ld == 3u) val = s->r[rs];
                else { uint32_t elen; ea = ea_ld(s, cur_pc + 3u, ld, rs, 1u << sz, &elen, cur_pc); has_ea = 1; ilen += elen; val = read_sz(s, ea, sz, 0, cur_pc); }
                if (is_ext_alu(subop) && (ld == 3u || (subop != 0u && subop != 2u))) {
                    if (exec_extended_alu(s, subop, rd, val, rs, ea, has_ea, sz, cur_pc)) return STOP_TRAP;
                } else if (b1 == 0x07u) { s->r[rd] = sub32(s, 0u, val, 0u); }
                else if (b1 == 0x0Fu)   { int32_t sv = (int32_t)val; s->r[rd] = (uint32_t)(sv < 0 ? -sv : sv); }
                else if (subop == 0x0Eu) { s->r[rd] = ~val; set_zs(s, s->r[rd]); }
                else if (subop == 0x12u) { if (s->psw & PSW_Z) s->r[rd] = val; }
                else if (subop == 0x13u) { if (!(s->psw & PSW_Z)) s->r[rd] = val; }
                else if (b1 == 0x57u || subop == 0x21u || subop == 0x22u || subop == 0x23u || subop == 0x24u || subop == 0x25u || subop == 0x29u) {
                    if (float_op(s, subop, rd, val, cur_pc)) return STOP_TRAP;
                } else {
                    return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFCu << 16) | (b1 << 8) | b2);
                }
                s->pc = cur_pc + ilen;
            }
        } else if (op == 0xFD) {
            uint32_t b1 = RF8(1), b2 = RF8(2);
            if (b1 >= 0xE0u) {
                uint32_t mask = 1u << (b1 & 0x1Fu);
                uint32_t rd = b2 & 0xFu, cc = b2 >> 4;
                if (cc == 0xFu) s->r[rd] ^= mask;
                else if (cond_rx(s->psw, cc)) s->r[rd] |= mask;
                else s->r[rd] &= ~mask;
                s->pc = cur_pc + 3u;
            } else if (b1 >= 0x80u && b1 <= 0xDFu) {
                s->r[b2 & 0xFu] = shift32(s, (b1 - 0x80u) >> 5, s->r[b2 >> 4], b1 & 0x1Fu);
                s->pc = cur_pc + 3u;
            } else if (b1 >= 0x6Cu && b1 <= 0x6Fu) {
                uint32_t cnt = ((b1 & 1u) << 4) | (b2 >> 4);
                uint32_t rd = b2 & 0xFu, val = s->r[rd], res, c;
                if (cnt == 0u) { res = val; c = (s->psw & PSW_C) ? 1u : 0u; }
                else if (b1 < 0x6Eu) { res = (val >> cnt) | (val << (32u - cnt)); c = (res >> 31) & 1u; }
                else { res = (val << cnt) | (val >> (32u - cnt)); c = res & 1u; }
                s->r[rd] = res; set_zs(s, res);
                s->psw = (s->psw & ~PSW_C) | (c ? PSW_C : 0u);
                s->pc = cur_pc + 3u;
            } else if (b1 == 0x6Au) { s->r[b2 & 0xFu] = read_cr(s, b2 >> 4); s->pc = cur_pc + 3u; }
            else if (b1 == 0x68u)   { write_cr(s, b2 & 0xFu, s->r[b2 >> 4]); s->pc = cur_pc + 3u; }
            else if (b1 == 0x38u || b1 == 0x39u) {
                uint32_t sz = b1 - 0x38u, rs = b2 >> 4;
                s->r[b2 & 0xFu] = read_sz(s, s->r[rs], sz, 0, cur_pc);
                s->r[rs] += (1u << sz);
                s->pc = cur_pc + 3u;
            } else if (b1 == 0x3Cu || b1 == 0x3Du) {
                uint32_t sz = b1 - 0x3Cu, rs = b2 >> 4;
                s->r[rs] -= (1u << sz);
                s->r[b2 & 0xFu] = read_sz(s, s->r[rs], sz, 0, cur_pc);
                s->pc = cur_pc + 3u;
            } else if (b1 >= 0x20u && b1 <= 0x22u) {
                uint32_t sz = b1 - 0x20u, rd = b2 >> 4;
                write_sz(s, s->r[rd], sz, s->r[b2 & 0xFu], cur_pc);
                s->r[rd] += (1u << sz);
                s->pc = cur_pc + 3u;
            } else if (b1 >= 0x24u && b1 <= 0x26u) {
                uint32_t sz = b1 - 0x24u, rd = b2 >> 4;
                s->r[rd] -= (1u << sz);
                write_sz(s, s->r[rd], sz, s->r[b2 & 0xFu], cur_pc);
                s->pc = cur_pc + 3u;
            } else if (b1 >= 0x28u && b1 <= 0x2Au) {
                uint32_t sz = b1 - 0x28u, rs = b2 >> 4;
                s->r[b2 & 0xFu] = read_sz(s, s->r[rs], sz, 1, cur_pc);
                s->r[rs] += (1u << sz);
                s->pc = cur_pc + 3u;
            } else if (b1 >= 0x2Cu && b1 <= 0x2Eu) {
                uint32_t sz = b1 - 0x2Cu, rs = b2 >> 4;
                s->r[rs] -= (1u << sz);
                s->r[b2 & 0xFu] = read_sz(s, s->r[rs], sz, 1, cur_pc);
                s->pc = cur_pc + 3u;
            } else if (b1 == 0x72u && ((b2 >> 4) >= 1u && (b2 >> 4) <= 3u)) {
                if (float_op(s, 0x20u + (b2 >> 4), b2 & 0xFu, RF32(3), cur_pc)) return STOP_TRAP;
                s->pc = cur_pc + 7u;
            } else if (b1 == 0x17u) {
                uint32_t sub = b2 >> 4, rs = b2 & 0xFu;
                if (sub == 0u) s->acc = (s->acc & 0xFFFFFFFFull) | ((uint64_t)s->r[rs] << 32);
                else if (sub == 1u) s->acc = (s->acc & 0xFFFFFFFF00000000ull) | (uint64_t)s->r[rs];
                else return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFD17u << 8) | b2);
                s->pc = cur_pc + 3u;
            } else if (b1 == 0x1Fu) {
                uint32_t sub = b2 >> 4, rd = b2 & 0xFu;
                if (sub == 0u) s->r[rd] = (uint32_t)(s->acc >> 32);
                else if (sub == 1u) s->r[rd] = (uint32_t)s->acc;
                else if (sub == 2u) s->r[rd] = (uint32_t)(s->acc >> 16);
                else return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFD1Fu << 8) | b2);
                s->pc = cur_pc + 3u;
            } else if (b1 >= 0x70u && b1 <= 0x7Fu && ((b1 & 3u) == 0u || (b1 & 3u) == 3u)) {
                uint32_t li = (b1 >> 2) & 3u, ilen;
                uint32_t imm = fetch_imm(s, cur_pc + 3u, li, &ilen, cur_pc);
                if ((b1 & 3u) == 3u) {
                    if ((b2 >> 4) != 0u) return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFDu << 16) | (b1 << 8) | b2);
                    write_cr(s, b2 & 0xFu, imm);
                } else {
                    uint32_t uimm = (li == 1u) ? RF8(3) : imm;
                    uint32_t op_hi = b2 >> 4, rd = b2 & 0xFu;
                    switch (op_hi) {
                        case 0x2: s->r[rd] = add32(s, s->r[rd], imm, (s->psw & PSW_C) ? 1u : 0u); break;
                        case 0x4: if ((int32_t)imm > (int32_t)s->r[rd]) s->r[rd] = imm; break;
                        case 0x5: if ((int32_t)imm < (int32_t)s->r[rd]) s->r[rd] = imm; break;
                        case 0x6: {
                            int64_t res = (int64_t)(int32_t)s->r[rd] * (int64_t)(int32_t)imm;
                            s->r[rd] = (uint32_t)res; s->r[(rd + 1u) & 0xFu] = (uint32_t)((uint64_t)res >> 32);
                            break;
                        }
                        case 0x7: {
                            uint64_t res = (uint64_t)s->r[rd] * (uint64_t)uimm;
                            s->r[rd] = (uint32_t)res; s->r[(rd + 1u) & 0xFu] = (uint32_t)(res >> 32);
                            break;
                        }
                        case 0x8: div32(s, rd, imm); break;
                        case 0x9: divu32(s, rd, uimm); break;
                        case 0xC: set_zs(s, s->r[rd] & uimm); break;
                        case 0xD: { uint32_t res = s->r[rd] ^ uimm; s->r[rd] = res; set_zs(s, res); break; }
                        case 0xE: if (s->psw & PSW_Z) s->r[rd] = imm; break;
                        case 0xF: if (!(s->psw & PSW_Z)) s->r[rd] = imm; break;
                        default:  return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFDu << 16) | (b1 << 8) | b2);
                    }
                }
                s->pc = cur_pc + 3u + ilen;
            } else if (b1 == 0x60u || b1 == 0x61u || b1 == 0x62u || b1 == 0x64u || b1 == 0x65u || b1 == 0x66u || b1 == 0x67u) {
                uint32_t rs = b2 >> 4, rd = b2 & 0xFu;
                uint32_t cnt = s->r[rs] & 0x1Fu;
                if (b1 <= 0x62u) s->r[rd] = shift32(s, b1 - 0x60u, s->r[rd], cnt);
                else if (b1 == 0x64u || b1 == 0x66u) {
                    uint32_t v = s->r[rd];
                    uint32_t left = (b1 == 0x66u) ? cnt : ((32u - cnt) & 31u);
                    uint32_t res = left ? ((v << left) | (v >> (32u - left))) : v;
                    uint32_t carry = (b1 == 0x66u) ? (res & 1u) : (res >> 31);
                    s->psw = (s->psw & ~PSW_C) | carry;
                    set_zs(s, res);
                    s->r[rd] = res;
                } else if (b1 == 0x65u) {
                    uint32_t v = s->r[rs];
                    s->r[rd] = ((v & 0x00FF00FFu) << 8) | ((v & 0xFF00FF00u) >> 8);
                } else {
                    uint32_t v = s->r[rs];
                    s->r[rd] = ((v & 0xFFu) << 24) | ((v & 0xFF00u) << 8) | ((v & 0xFF0000u) >> 8) | ((v >> 24) & 0xFFu);
                }
                s->pc = cur_pc + 3u;
            } else {
                return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFDu << 16) | (b1 << 8) | b2);
            }
        } else if (op == 0xFE) {
            uint32_t b1 = RF8(1), b2 = RF8(2);
            uint32_t sub = b1 >> 4, ri = b1 & 0xFu, rb = b2 >> 4, rd = b2 & 0xFu;
            if (sub <= 2u) write_sz(s, (s->r[ri] << sub) + s->r[rb], sub, s->r[rd], cur_pc);
            else if (sub >= 4u && sub <= 6u) { uint32_t sz = sub - 4u; s->r[rd] = read_sz(s, (s->r[ri] << sz) + s->r[rb], sz, 1, cur_pc); }
            else if (sub == 0xCu || sub == 0xDu) { uint32_t sz = sub - 0xCu; s->r[rd] = read_sz(s, (s->r[ri] << sz) + s->r[rb], sz, 0, cur_pc); }
            else return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFEu << 16) | (b1 << 8) | b2);
            s->pc = cur_pc + 3u;
        } else if (op == 0xFF) {
            uint32_t b1 = RF8(1), b2 = RF8(2);
            uint32_t sub = b1 >> 4, rd = b1 & 0xFu, rs1 = b2 >> 4, rs2 = b2 & 0xFu;
            if (sub == 0u)      s->r[rd] = sub32(s, s->r[rs2], s->r[rs1], 0u);
            else if (sub == 2u) s->r[rd] = add32(s, s->r[rs1], s->r[rs2], 0u);
            else if (sub == 3u) s->r[rd] = s->r[rs1] * s->r[rs2];
            else if (sub == 4u) { uint32_t res = s->r[rs1] & s->r[rs2]; s->r[rd] = res; set_zs(s, res); }
            else if (sub == 5u) { uint32_t res = s->r[rs1] | s->r[rs2]; s->r[rd] = res; set_zs(s, res); }
            else return trap_out(s, TRAP_UNHANDLED, cur_pc, (0xFFu << 16) | (b1 << 8) | b2);
            s->pc = cur_pc + 3u;
        } else if (op == 0x00) {
            return trap_out(s, TRAP_BRK, cur_pc, 0u);
        } else {
            return trap_out(s, TRAP_UNHANDLED, cur_pc, op);
        }

        if (s->reschedule_requested) { s->reschedule_requested = 0; return STOP_RESCHEDULE; }
        if (s->trap_code) return STOP_TRAP;
#undef RF8
#undef RF16
#undef RF24
#undef RF32
    }

    return STOP_MAX_STEPS;
}

/* -- Native interrupt delivery & integrated timer/CPU tick runner --------- */

static int rx_deliver_pending_irq(RxCpuState *s) {
    RxOnchipState *oc = s->onchip;
    if (!oc || !oc->icu_enabled) return 0;
    if ((s->psw & PSW_I) == 0u) return 0;
    uint32_t cur_ipl = (s->psw >> 24) & 0xFu;
    uint32_t vec = 0u, prio = 0u;
    if (!onchip_icu_pick_pending(oc, cur_ipl, &vec, &prio)) return 0;

    oc->icu_ir[vec] = 0u;
    oc->icu_delivered[vec] += 1u;
    oc->icu_dirty = 1u;

    s->waiting = 0;
    uint32_t old_psw = s->psw;
    uint32_t old_pc = s->pc;
    if (old_psw & PSW_U) {
        s->usp = s->r[0];
        s->r[0] = s->isp;
    }
    s->psw = (old_psw & ~(PSW_U | PSW_I | PSW_PM | (0xFu << 24))) | ((prio & 0xFu) << 24);
    push32(s, old_psw, old_pc);
    push32(s, old_pc, old_pc);
    s->pc = mem_read(s, s->intb + vec * 4u, 4u, old_pc);
    return 1;
}

int rx_run_until(RxCpuState *s, uint64_t end_steps) {
    RxOnchipState *oc = s->onchip;
    if (!oc || !oc->timers_enabled || !oc->icu_enabled) {
        if (s->steps >= end_steps) return s->waiting ? STOP_WAITING : STOP_MAX_STEPS;
        uint64_t rem = end_steps - s->steps;
        s->remaining = (rem > 0x7FFFFFFFull) ? 0x7FFFFFFF : (int32_t)rem;
        return rx_run_slice(s);
    }

    while (s->steps < end_steps) {
        int32_t resched = 0;
        onchip_timers_sync(oc, s->steps, &resched);
        rx_deliver_pending_irq(s);

        int has_ev = 0;
        uint64_t next_ev = onchip_timers_next_interrupt_steps(oc, s->steps, &has_ev);
        uint64_t limit = end_steps;
        if (has_ev && next_ev < limit) limit = next_ev;
        if (limit <= s->steps) limit = s->steps + 1u;
        if (limit > end_steps) limit = end_steps;

        if (s->waiting) {
            if (oc->sys_enabled && (oc->sys_sbycr & 0x8000u) && (oc->sys_dpsbycr & 0x80u)) {
                return STOP_DEEP_STANDBY;
            }
            s->steps = limit;
            continue;
        }

        uint64_t slice_steps = limit - s->steps;
        if (slice_steps > 0x7FFFFFFFull) slice_steps = 0x7FFFFFFFull;
        oc->slice_limit = limit;
        s->remaining = (int32_t)slice_steps;
        int reason = rx_run_slice(s);
        oc->slice_limit = 0u;

        if (oc->sw_reset_pending) {
            oc->sw_reset_pending = 0u;
            return STOP_SW_RESET;
        }
        if (reason == STOP_WAITING && oc->sys_enabled
            && (oc->sys_sbycr & 0x8000u) && (oc->sys_dpsbycr & 0x80u)) {
            return STOP_DEEP_STANDBY;
        }
        if (reason == STOP_BREAKPOINT || reason == STOP_TRAP) {
            onchip_timers_sync(oc, s->steps, &resched);
            return reason;
        }
    }

    int32_t resched = 0;
    onchip_timers_sync(oc, s->steps, &resched);
    rx_deliver_pending_irq(s);
    return s->waiting ? STOP_WAITING : STOP_MAX_STEPS;
}
