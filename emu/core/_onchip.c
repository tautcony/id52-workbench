/*
 * Native C implementation of Renesas RX64M/RX71M on-chip peripherals.
 */

#include "_onchip.h"
#include <stddef.h>

static const uint8_t CMT_SHIFT[4]  = {3, 5, 7, 9};
static const uint32_t CMT_MASK[4]  = {7, 31, 127, 511};
static const uint8_t TPU_SHIFT[8]  = {0, 2, 4, 6, 8, 10, 8, 10};
static const uint32_t TPU_MASK[8]  = {0, 3, 15, 63, 255, 1023, 255, 1023};
static const uint8_t CMTW_SHIFT[4] = {3, 5, 7, 9};
static const uint32_t CMTW_MASK[4] = {7, 31, 127, 511};

static inline int mask_test(const uint64_t m[4], uint32_t vec) {
    return (int)((m[(vec >> 6) & 3u] >> (vec & 63u)) & 1ull);
}

static inline void mask_set(uint64_t m[4], uint32_t vec) {
    m[(vec >> 6) & 3u] |= (1ull << (vec & 63u));
}

static inline uint32_t ipr_index(uint32_t vec) {
    vec &= 0xFFu;
    if (vec >= 28u && vec <= 31u) return vec - 24u;
    return vec;
}

/* =========================================================================
 * ICU
 * ========================================================================= */

void onchip_icu_rebuild_masks(RxOnchipState *oc) {
    if (!oc->icu_enabled || !oc->icu_ier) return;
    for (int w = 0; w < 4; w++) {
        uint64_t v = 0;
        for (int b = 0; b < 8; b++) {
            v |= ((uint64_t)oc->icu_ier[w * 8 + b]) << (b * 8);
        }
        oc->icu_ier_mask[w] = v;
        oc->icu_dmrsr_mask[w] = 0;
    }
    for (int i = 0; i < 8; i++) {
        uint8_t route = oc->icu_dmrsr[i];
        if (route) mask_set(oc->icu_dmrsr_mask, route);
    }
    for (int w = 0; w < 4; w++) {
        oc->icu_active_mask[w] = oc->icu_ier_mask[w] | oc->icu_dmrsr_mask[w];
    }
    oc->icu_route_gen++;
}

void onchip_icu_raise_irq(RxOnchipState *oc, uint32_t vector, int32_t *reschedule_out) {
    uint32_t v = vector & 0xFFu;
    if (!oc->icu_enabled || !oc->icu_ir) return;
    if (mask_test(oc->icu_dmrsr_mask, v) && oc->icu_dma_cb) {
        if (oc->icu_dma_cb(v)) {
            oc->icu_ir[v] = 0u;
            return;
        }
    }
    oc->icu_ir[v] = 1u;
    if (reschedule_out && mask_test(oc->icu_ier_mask, v)) {
        *reschedule_out = 1;
    }
}

int onchip_icu_pick_pending(
    const RxOnchipState *oc,
    uint32_t cur_ipl,
    uint32_t *vec_out,
    uint32_t *prio_out
) {
    if (!oc->icu_enabled || !oc->icu_ir || !oc->icu_ipr) return 0;
    uint32_t best_vec = 256u;
    uint32_t best_prio = cur_ipl;
    for (int w = 0; w < 4; w++) {
        uint64_t bits = oc->icu_ier_mask[w];
        while (bits) {
            unsigned bit = (unsigned)__builtin_ctzll(bits);
            bits &= bits - 1ull;
            uint32_t v = (uint32_t)(w * 64) + bit;
            if (oc->icu_ir[v] & 1u) {
                uint32_t prio = (uint32_t)(oc->icu_ipr[ipr_index(v)] & 0x0Fu);
                if (prio > best_prio || (prio == best_prio && best_vec != 256u && v < best_vec)) {
                    best_prio = prio;
                    best_vec = v;
                }
            }
        }
    }
    if (best_vec == 256u) return 0;
    *vec_out = best_vec;
    *prio_out = best_prio;
    return 1;
}

/* =========================================================================
 * Timers (CMT0..3, TPU0..5, TMR0/1, CMTW0)
 * ========================================================================= */

static inline int tmr_is_running(const uint8_t *r) {
    return r && r[10] == 0x18u && r[11] == 0x0Du && (r[0] & 0x18u) == 0x08u;
}

static inline uint64_t cycles_to_steps(uint64_t cycles, uint32_t cps) {
    if (cps == 1u) return (cycles > 1ull) ? cycles : 1ull;
    uint64_t s = (cycles + (uint64_t)cps - 1ull) / (uint64_t)cps;
    return (s > 1ull) ? s : 1ull;
}

static void cmt_advance(RxCmtState *ch, uint64_t delta_cycles, RxOnchipState *oc, int32_t *resched) {
    if (!ch->running || delta_cycles == 0ull) return;
    uint32_t idx = ch->cmcr & 3u;
    uint64_t total = (uint64_t)ch->rem + delta_cycles;
    uint64_t ticks = total >> CMT_SHIFT[idx];
    ch->rem = (uint32_t)(total & CMT_MASK[idx]);
    if (ticks == 0ull) return;

    uint32_t dist = (ch->cmcnt <= ch->cmcor)
        ? ((uint32_t)(ch->cmcor - ch->cmcnt) + 1u)
        : ((65536u - (uint32_t)ch->cmcnt) + (uint32_t)ch->cmcor + 1u);

    if (ticks < (uint64_t)dist) {
        ch->cmcnt = (uint16_t)((ch->cmcnt + ticks) & 0xFFFFu);
        return;
    }
    uint64_t rem_ticks = ticks - (uint64_t)dist;
    uint32_t period = (uint32_t)ch->cmcor + 1u;
    ch->cmcnt = (uint16_t)(rem_ticks % (uint64_t)period);
    if (ch->cmcr & 0x40u) {
        onchip_icu_raise_irq(oc, ch->vector, resched);
    }
}

static void tpu_advance(RxTpuState *ch, uint64_t delta_cycles, RxOnchipState *oc, int32_t *resched) {
    if (!ch->running || delta_cycles == 0ull) return;
    uint32_t idx = ch->tcr & 7u;
    uint64_t total = (uint64_t)ch->rem + delta_cycles;
    uint64_t ticks = total >> TPU_SHIFT[idx];
    ch->rem = (uint32_t)(total & TPU_MASK[idx]);
    if (ticks == 0ull) return;

    uint32_t cclr = (ch->tcr >> 5) & 7u;
    uint32_t old_tcnt = ch->tcnt;
    int matched_a = 0;
    int matched_b = 0;

    if (cclr == 1u) {
        uint32_t period = (uint32_t)ch->tgra + 1u;
        uint32_t dist_a = (old_tcnt <= ch->tgra)
            ? ((uint32_t)(ch->tgra - old_tcnt) + 1u)
            : ((65536u - old_tcnt) + (uint32_t)ch->tgra + 1u);
        if (ticks >= (uint64_t)dist_a) {
            matched_a = 1;
            uint64_t rem_ticks = ticks - (uint64_t)dist_a;
            uint32_t new_tcnt = (uint32_t)(rem_ticks % (uint64_t)period);
            uint32_t dist_b_first = ((uint32_t)ch->tgrb - old_tcnt) & 0xFFFFu;
            if (dist_b_first == 0u) dist_b_first = 65536u;
            if (dist_b_first <= dist_a) {
                matched_b = 1;
            } else if (ch->tgrb <= ch->tgra) {
                if (rem_ticks >= (uint64_t)period || (ch->tgrb > 0u && rem_ticks >= (uint64_t)ch->tgrb)) {
                    matched_b = 1;
                }
            }
            ch->tcnt = (uint16_t)new_tcnt;
        } else {
            uint32_t dist_b = ((uint32_t)ch->tgrb - old_tcnt) & 0xFFFFu;
            if (dist_b == 0u) dist_b = 65536u;
            if ((uint64_t)dist_b <= ticks) matched_b = 1;
            ch->tcnt = (uint16_t)((old_tcnt + ticks) & 0xFFFFu);
        }
    } else if (cclr == 2u) {
        uint32_t period = (uint32_t)ch->tgrb + 1u;
        uint32_t dist_b = (old_tcnt <= ch->tgrb)
            ? ((uint32_t)(ch->tgrb - old_tcnt) + 1u)
            : ((65536u - old_tcnt) + (uint32_t)ch->tgrb + 1u);
        if (ticks >= (uint64_t)dist_b) {
            matched_b = 1;
            uint64_t rem_ticks = ticks - (uint64_t)dist_b;
            uint32_t new_tcnt = (uint32_t)(rem_ticks % (uint64_t)period);
            uint32_t dist_a_first = ((uint32_t)ch->tgra - old_tcnt) & 0xFFFFu;
            if (dist_a_first == 0u) dist_a_first = 65536u;
            if (dist_a_first <= dist_b) {
                matched_a = 1;
            } else if (ch->tgra <= ch->tgrb) {
                if (rem_ticks >= (uint64_t)period || (ch->tgra > 0u && rem_ticks >= (uint64_t)ch->tgra)) {
                    matched_a = 1;
                }
            }
            ch->tcnt = (uint16_t)new_tcnt;
        } else {
            uint32_t dist_a = ((uint32_t)ch->tgra - old_tcnt) & 0xFFFFu;
            if (dist_a == 0u) dist_a = 65536u;
            if ((uint64_t)dist_a <= ticks) matched_a = 1;
            ch->tcnt = (uint16_t)((old_tcnt + ticks) & 0xFFFFu);
        }
    } else {
        uint32_t dist_a = ((uint32_t)ch->tgra - old_tcnt) & 0xFFFFu;
        if (dist_a == 0u) dist_a = 65536u;
        uint32_t dist_b = ((uint32_t)ch->tgrb - old_tcnt) & 0xFFFFu;
        if (dist_b == 0u) dist_b = 65536u;
        if ((uint64_t)dist_a <= ticks) matched_a = 1;
        if ((uint64_t)dist_b <= ticks) matched_b = 1;
        ch->tcnt = (uint16_t)((old_tcnt + ticks) & 0xFFFFu);
    }

    if (matched_a) {
        ch->tsr |= 0x01u;
        if ((ch->tier & 0x01u) && ch->vec_a) {
            onchip_icu_raise_irq(oc, ch->vec_a, resched);
        }
    }
    if (matched_b) {
        ch->tsr |= 0x02u;
        if ((ch->tier & 0x02u) && ch->vec_b) {
            onchip_icu_raise_irq(oc, ch->vec_b, resched);
        }
    }
}

static void tmr_advance(RxOnchipState *oc, uint64_t delta_cycles, int32_t *resched) {
    if (!oc->tmr_active || !oc->tmr_regs || delta_cycles == 0ull) return;
    uint64_t total = (uint64_t)oc->tmr_rem + delta_cycles;
    oc->tmr_rem = (uint32_t)(total & 1023ull);
    uint64_t ticks = total >> 10;
    if (ticks == 0ull) return;

    uint8_t *r = oc->tmr_regs;
    uint32_t compare = ((uint32_t)r[4] << 8) | (uint32_t)r[5];
    uint32_t count = ((uint32_t)r[8] << 8) | (uint32_t)r[9];
    uint32_t dist = ((compare - count) & 0xFFFFu) + 1u;
    if (ticks >= (uint64_t)dist) {
        count = (uint32_t)((ticks - (uint64_t)dist) % ((uint64_t)compare + 1ull));
        if (r[0] & 0x40u) {
            onchip_icu_raise_irq(oc, 146u, resched);
        }
    } else {
        count = (uint32_t)((count + ticks) & 0xFFFFu);
    }
    r[8] = (uint8_t)(count >> 8);
    r[9] = (uint8_t)(count & 0xFFu);
}

void onchip_timers_sync(RxOnchipState *oc, uint64_t now_steps, int32_t *reschedule_out) {
    if (!oc->timers_enabled) return;
    if (now_steps <= oc->timers_last_steps) return;
    uint64_t delta_steps = now_steps - oc->timers_last_steps;
    oc->timers_last_steps = now_steps;
    oc->timers_dirty = 1u;
    uint64_t delta_cycles = (oc->tmr_cps == 1u) ? delta_steps : (delta_steps * (uint64_t)oc->tmr_cps);

    if (oc->tmr_active) {
        tmr_advance(oc, delta_cycles, reschedule_out);
    }
    for (int i = 0; i < 4; i++) {
        if (oc->cmt[i].running) {
            cmt_advance(&oc->cmt[i], delta_cycles, oc, reschedule_out);
        }
    }
    if (oc->tpu_tstr) {
        for (int i = 0; i < 6; i++) {
            if (oc->tpu[i].running) {
                tpu_advance(&oc->tpu[i], delta_cycles, oc, reschedule_out);
            }
        }
    }
    if (oc->cmtw.active) {
        uint32_t idx = oc->cmtw.cmwcr & 3u;
        uint64_t total = (uint64_t)oc->cmtw.rem + delta_cycles;
        oc->cmtw.rem = (uint32_t)(total & CMTW_MASK[idx]);
        uint64_t ticks = total >> CMTW_SHIFT[idx];
        if (ticks) {
            oc->cmtw.cmwcnt = (uint32_t)((uint64_t)oc->cmtw.cmwcnt + ticks);
        }
    }
    if (oc->deadline_valid && oc->has_deadline && now_steps >= oc->cached_deadline) {
        oc->deadline_valid = 0u;
    }
    if (oc->sched_deadline_valid && oc->has_sched_deadline && now_steps >= oc->cached_sched_deadline) {
        oc->sched_deadline_valid = 0u;
    }
}

void onchip_timers_sync_irqs(RxOnchipState *oc, uint64_t now_steps, int32_t *reschedule_out) {
    if (!oc->timers_enabled) return;
    if (oc->deadline_valid) {
        if (!oc->has_deadline || now_steps < oc->cached_deadline) {
            return;
        }
    }
    onchip_timers_sync(oc, now_steps, reschedule_out);
}

static uint64_t compute_deadline(RxOnchipState *oc, uint64_t now_steps, int routed_only, int *has_out) {
    int has = 0;
    uint64_t earliest = 0;
    uint32_t cps = oc->tmr_cps ? oc->tmr_cps : 1u;

    for (int i = 0; i < 4; i++) {
        const RxCmtState *ch = &oc->cmt[i];
        if (!ch->running || !(ch->cmcr & 0x40u)) continue;
        if (routed_only && !mask_test(oc->icu_active_mask, ch->vector)) continue;
        uint32_t ticks = (ch->cmcnt <= ch->cmcor)
            ? ((uint32_t)(ch->cmcor - ch->cmcnt) + 1u)
            : ((65536u - (uint32_t)ch->cmcnt) + (uint32_t)ch->cmcor + 1u);
        uint64_t cyc = ((uint64_t)ticks << CMT_SHIFT[ch->cmcr & 3u]) - (uint64_t)ch->rem;
        uint64_t cand = now_steps + cycles_to_steps(cyc, cps);
        if (!has || cand < earliest) { earliest = cand; has = 1; }
    }

    if (oc->tpu_tstr) {
        for (int i = 0; i < 6; i++) {
            const RxTpuState *ch = &oc->tpu[i];
            if (!ch->running) continue;
            uint32_t cclr = (ch->tcr >> 5) & 7u;
            uint32_t best = 0;
            int has_t = 0;
            if ((ch->tier & 0x01u) && ch->vec_a
                && (!routed_only || mask_test(oc->icu_active_mask, ch->vec_a))) {
                uint32_t d;
                if (cclr == 1u) {
                    d = (ch->tcnt <= ch->tgra)
                        ? ((uint32_t)(ch->tgra - ch->tcnt) + 1u)
                        : ((65536u - (uint32_t)ch->tcnt) + (uint32_t)ch->tgra + 1u);
                } else {
                    d = ((uint32_t)ch->tgra - (uint32_t)ch->tcnt) & 0xFFFFu;
                    if (d == 0u) d = 65536u;
                }
                best = d; has_t = 1;
            }
            if ((ch->tier & 0x02u) && ch->vec_b
                && (!routed_only || mask_test(oc->icu_active_mask, ch->vec_b))) {
                uint32_t d;
                if (cclr == 2u) {
                    d = (ch->tcnt <= ch->tgrb)
                        ? ((uint32_t)(ch->tgrb - ch->tcnt) + 1u)
                        : ((65536u - (uint32_t)ch->tcnt) + (uint32_t)ch->tgrb + 1u);
                } else {
                    d = ((uint32_t)ch->tgrb - (uint32_t)ch->tcnt) & 0xFFFFu;
                    if (d == 0u) d = 65536u;
                }
                if (!has_t || d < best) { best = d; has_t = 1; }
            }
            if (has_t) {
                uint64_t cyc = ((uint64_t)best << TPU_SHIFT[ch->tcr & 7u]) - (uint64_t)ch->rem;
                uint64_t cand = now_steps + cycles_to_steps(cyc, cps);
                if (!has || cand < earliest) { earliest = cand; has = 1; }
            }
        }
    }

    if (oc->tmr_active && oc->tmr_regs && (oc->tmr_regs[0] & 0x40u)
        && (!routed_only || mask_test(oc->icu_active_mask, 146u))) {
        const uint8_t *r = oc->tmr_regs;
        uint32_t compare = ((uint32_t)r[4] << 8) | (uint32_t)r[5];
        uint32_t count = ((uint32_t)r[8] << 8) | (uint32_t)r[9];
        uint32_t dist = ((compare - count) & 0xFFFFu) + 1u;
        uint64_t cyc = ((uint64_t)dist << 10) - (uint64_t)oc->tmr_rem;
        uint64_t cand = now_steps + ((cps == 1u) ? cyc : ((cyc + (uint64_t)cps - 1ull) / (uint64_t)cps));
        if (!has || cand < earliest) { earliest = cand; has = 1; }
    }

    *has_out = has;
    return earliest;
}

uint64_t onchip_timers_next_event_steps(RxOnchipState *oc, uint64_t now_steps, int *has_out) {
    if (!oc->timers_enabled) { *has_out = 0; return 0; }
    if (oc->deadline_valid && (!oc->has_deadline || now_steps < oc->cached_deadline)) {
        *has_out = oc->has_deadline;
        return oc->cached_deadline;
    }
    int has = 0;
    uint64_t dl = compute_deadline(oc, now_steps, 0, &has);
    if (now_steps == oc->timers_last_steps) {
        oc->cached_deadline = dl;
        oc->has_deadline = (uint8_t)has;
        oc->deadline_valid = 1u;
    }
    *has_out = has;
    return dl;
}

uint64_t onchip_timers_next_interrupt_steps(RxOnchipState *oc, uint64_t now_steps, int *has_out) {
    if (!oc->timers_enabled) { *has_out = 0; return 0; }
    if (oc->sched_deadline_valid && oc->sched_route_gen == oc->icu_route_gen
        && (!oc->has_sched_deadline || now_steps < oc->cached_sched_deadline)) {
        *has_out = oc->has_sched_deadline;
        return oc->cached_sched_deadline;
    }
    int has = 0;
    uint64_t dl = compute_deadline(oc, now_steps, 1, &has);
    if (now_steps == oc->timers_last_steps) {
        oc->cached_sched_deadline = dl;
        oc->has_sched_deadline = (uint8_t)has;
        oc->sched_route_gen = oc->icu_route_gen;
        oc->sched_deadline_valid = 1u;
    }
    *has_out = has;
    return dl;
}

static void notify_deadline_maybe(RxOnchipState *oc, uint64_t now_steps, int32_t *resched) {
    oc->deadline_valid = 0u;
    oc->sched_deadline_valid = 0u;
    if (!resched) return;
    if (oc->slice_limit > 0ull) {
        int has = 0;
        uint64_t next_irq = onchip_timers_next_interrupt_steps(oc, now_steps, &has);
        if (!has || next_irq >= oc->slice_limit) return;
    }
    *resched = 1;
}

/* =========================================================================
 * SYSTEM / CGC MMIO (0x00080006..0x000803FE & 0x0008C280..0x0008C295)
 * ========================================================================= */

static inline uint8_t sys_read_oscovfsr(const RxOnchipState *oc) {
    return (uint8_t)(
        (((oc->sys_mosccr & 1u) == 0u) ? 0x01u : 0u) |
        (((oc->sys_sosccr & 1u) == 0u) ? 0x02u : 0u) |
        (((oc->sys_pllcr2 & 1u) == 0u) ? 0x04u : 0u) |
        (((oc->sys_hococr & 1u) == 0u) ? 0x08u : 0u) |
        (((oc->sys_ilococr & 1u) == 0u) ? 0x10u : 0u)
    );
}

static int sys_reg_read(const RxOnchipState *oc, uint32_t addr, uint32_t *val_out, uint32_t *width_out) {
    switch (addr) {
        case 0x00080006u: *val_out = oc->sys_syscr0;   *width_out = 2; return 1;
        case 0x00080008u: *val_out = oc->sys_syscr1;   *width_out = 2; return 1;
        case 0x0008000Cu: *val_out = oc->sys_sbycr;    *width_out = 2; return 1;
        case 0x00080010u: *val_out = oc->sys_mstpcra;  *width_out = 4; return 1;
        case 0x00080014u: *val_out = oc->sys_mstpcrb;  *width_out = 4; return 1;
        case 0x00080018u: *val_out = oc->sys_mstpcrc;  *width_out = 4; return 1;
        case 0x0008001Cu: *val_out = oc->sys_mstpcrd;  *width_out = 4; return 1;
        case 0x00080020u: *val_out = oc->sys_sckcr;    *width_out = 4; return 1;
        case 0x00080024u: *val_out = oc->sys_sckcr2;   *width_out = 2; return 1;
        case 0x00080026u: *val_out = oc->sys_sckcr3;   *width_out = 2; return 1;
        case 0x00080028u: *val_out = oc->sys_pllcr;    *width_out = 2; return 1;
        case 0x0008002Au: *val_out = oc->sys_pllcr2;   *width_out = 1; return 1;
        case 0x00080032u: *val_out = oc->sys_mosccr;   *width_out = 1; return 1;
        case 0x00080033u: *val_out = oc->sys_sosccr;   *width_out = 1; return 1;
        case 0x00080034u: *val_out = oc->sys_lococr;   *width_out = 1; return 1;
        case 0x00080035u: *val_out = oc->sys_ilococr;  *width_out = 1; return 1;
        case 0x00080036u: *val_out = oc->sys_hococr;   *width_out = 1; return 1;
        case 0x0008003Cu: *val_out = sys_read_oscovfsr(oc); *width_out = 1; return 1;
        case 0x000800A2u: *val_out = oc->sys_moscwtcr; *width_out = 1; return 1;
        case 0x000800B0u: *val_out = oc->sys_rstsr2;   *width_out = 1; return 1;
        case 0x000800C0u: *val_out = oc->sys_rstsr0;   *width_out = 1; return 1;
        case 0x000800C1u: *val_out = oc->sys_rstsr1;   *width_out = 1; return 1;
        case 0x000800C2u: *val_out = 0u;               *width_out = 2; return 1;
        case 0x000803FEu: *val_out = oc->sys_prcr;     *width_out = 2; return 1;
        default: break;
    }
    if (addr >= 0x0008C280u && addr <= 0x0008C295u) {
        *width_out = 1;
        if (addr == 0x0008C280u) { *val_out = oc->sys_dpsbycr; return 1; }
        if (addr == 0x0008C281u || addr == 0x0008C28Eu || addr == 0x0008C28Fu || addr == 0x0008C292u) {
            *val_out = 0u; return 1;
        }
        if (addr >= 0x0008C282u && addr <= 0x0008C285u) { *val_out = oc->sys_dpsier[addr - 0x0008C282u]; return 1; }
        if (addr >= 0x0008C286u && addr <= 0x0008C289u) { *val_out = oc->sys_dpsifr[addr - 0x0008C286u]; return 1; }
        if (addr >= 0x0008C28Au && addr <= 0x0008C28Du) { *val_out = oc->sys_dpsiegr[addr - 0x0008C28Au]; return 1; }
        if (addr == 0x0008C290u) { *val_out = oc->sys_rstsr0_lp; return 1; }
        if (addr == 0x0008C291u) { *val_out = oc->sys_rstsr1_lp; return 1; }
        if (addr == 0x0008C293u) { *val_out = oc->sys_mofcr; return 1; }
        if (addr == 0x0008C294u) { *val_out = oc->sys_hocopcr; return 1; }
        if (addr == 0x0008C295u) { *val_out = oc->sys_volsr; return 1; }
    }
    return 0;
}

static int sys_reg_write(RxOnchipState *oc, uint32_t addr, uint32_t val, int32_t *resched) {
    uint32_t prc0 = oc->sys_prcr & 0x01u;
    uint32_t prc1 = oc->sys_prcr & 0x02u;
    switch (addr) {
        case 0x00080006u:
            if (prc1 && ((val >> 8) & 0xFFu) == 0x5Au) oc->sys_syscr0 = (uint16_t)(val & 3u);
            oc->sys_dirty = 1u; return 1;
        case 0x00080008u: if (prc1) oc->sys_syscr1 = (uint16_t)val; oc->sys_dirty = 1u; return 1;
        case 0x0008000Cu: if (prc1) oc->sys_sbycr  = (uint16_t)val; oc->sys_dirty = 1u; return 1;
        case 0x00080010u: if (prc1) oc->sys_mstpcra = val; oc->sys_dirty = 1u; return 1;
        case 0x00080014u: if (prc1) oc->sys_mstpcrb = val; oc->sys_dirty = 1u; return 1;
        case 0x00080018u: if (prc1) oc->sys_mstpcrc = val; oc->sys_dirty = 1u; return 1;
        case 0x0008001Cu: if (prc1) oc->sys_mstpcrd = val; oc->sys_dirty = 1u; return 1;
        case 0x00080020u: if (prc0) oc->sys_sckcr  = val; oc->sys_dirty = 1u; return 1;
        case 0x00080024u: if (prc0) oc->sys_sckcr2 = (uint16_t)val; oc->sys_dirty = 1u; return 1;
        case 0x00080026u: if (prc0) oc->sys_sckcr3 = (uint16_t)val; oc->sys_dirty = 1u; return 1;
        case 0x00080028u: if (prc0) oc->sys_pllcr  = (uint16_t)val; oc->sys_dirty = 1u; return 1;
        case 0x0008002Au: if (prc0) oc->sys_pllcr2 = (uint8_t)val;  oc->sys_dirty = 1u; return 1;
        case 0x00080032u: if (prc0) oc->sys_mosccr = (uint8_t)val;  oc->sys_dirty = 1u; return 1;
        case 0x00080033u: if (prc0) oc->sys_sosccr = (uint8_t)val;  oc->sys_dirty = 1u; return 1;
        case 0x00080034u: if (prc0) oc->sys_lococr = (uint8_t)val;  oc->sys_dirty = 1u; return 1;
        case 0x00080035u: if (prc0) oc->sys_ilococr = (uint8_t)val; oc->sys_dirty = 1u; return 1;
        case 0x00080036u: if (prc0) oc->sys_hococr = (uint8_t)val;  oc->sys_dirty = 1u; return 1;
        case 0x0008003Cu: return 1; /* read-only */
        case 0x000800A2u: if (prc0) oc->sys_moscwtcr = (uint8_t)val; oc->sys_dirty = 1u; return 1;
        case 0x000800B0u: oc->sys_rstsr2 = (uint8_t)val; oc->sys_dirty = 1u; return 1;
        case 0x000800C0u: oc->sys_rstsr0 = (uint8_t)val; oc->sys_dirty = 1u; return 1;
        case 0x000800C1u: oc->sys_rstsr1 = (uint8_t)val; oc->sys_dirty = 1u; return 1;
        case 0x000800C2u:
            if (prc1 && (val & 0xFFFFu) == 0xA501u) {
                oc->sys_software_resets++;
                oc->sw_reset_pending = 1u;
                oc->sys_dirty = 1u;
                if (oc->sw_reset_cb) oc->sw_reset_cb();
                if (resched) *resched = 1;
            }
            return 1;
        case 0x000803FEu:
            if (((val >> 8) & 0xFFu) == 0xA5u) {
                oc->sys_prcr = (uint16_t)(val & 0x000Fu);
                oc->sys_dirty = 1u;
            }
            return 1;
        default: break;
    }
    if (addr >= 0x0008C280u && addr <= 0x0008C295u) {
        uint8_t b = (uint8_t)(val & 0xFFu);
        if (addr == 0x0008C280u) { if (prc1) { oc->sys_dpsbycr = b; oc->sys_dirty = 1u; } return 1; }
        if (addr == 0x0008C281u || addr == 0x0008C28Eu || addr == 0x0008C28Fu || addr == 0x0008C292u) return 1;
        if (addr >= 0x0008C282u && addr <= 0x0008C285u) { if (prc1) oc->sys_dpsier[addr - 0x0008C282u] = b; return 1; }
        if (addr >= 0x0008C286u && addr <= 0x0008C289u) { if (prc1) oc->sys_dpsifr[addr - 0x0008C286u] &= b; return 1; }
        if (addr >= 0x0008C28Au && addr <= 0x0008C28Du) { if (prc1) oc->sys_dpsiegr[addr - 0x0008C28Au] = b; return 1; }
        if (addr == 0x0008C290u) { oc->sys_rstsr0_lp &= b; oc->sys_dirty = 1u; return 1; }
        if (addr == 0x0008C291u) { oc->sys_rstsr1_lp &= b; oc->sys_dirty = 1u; return 1; }
        if (addr == 0x0008C293u) { if (prc0) { oc->sys_mofcr = b; oc->sys_dirty = 1u; } return 1; }
        if (addr == 0x0008C294u) { if (prc0) { oc->sys_hocopcr = b; oc->sys_dirty = 1u; } return 1; }
        if (addr == 0x0008C295u) { if (prc1) { oc->sys_volsr = b; oc->sys_dirty = 1u; } return 1; }
    }
    return 0;
}

static int sys_mmio_read(const RxOnchipState *oc, uint32_t addr, uint32_t size, uint32_t *val_out) {
    uint32_t v = 0, w = 0;
    if (sys_reg_read(oc, addr, &v, &w) && w == size) {
        *val_out = v;
        return 1;
    }
    /* Sub-byte or spanning access within 0x0008C280..0x0008C295 */
    if (addr >= 0x0008C280u && addr + size <= 0x0008C296u) {
        uint32_t acc = 0;
        for (uint32_t i = 0; i < size; i++) {
            uint32_t bv = 0, bw = 0;
            if (!sys_reg_read(oc, addr + i, &bv, &bw)) return 0;
            acc = (acc << 8) | (bv & 0xFFu);
        }
        *val_out = acc;
        return 1;
    }
    /* Check if accessing sub-bytes of a 2B/4B register at 0x00080006..0x000803FE */
    for (uint32_t back = 1u; back <= 3u; back++) {
        uint32_t base = addr - back;
        if (sys_reg_read(oc, base, &v, &w) && addr + size <= base + w) {
            uint32_t shift = (base + w - (addr + size)) * 8u;
            uint32_t mask = (size == 4u) ? 0xFFFFFFFFu : ((1u << (size * 8u)) - 1u);
            *val_out = (v >> shift) & mask;
            return 1;
        }
    }
    return 0;
}

static int sys_mmio_write(RxOnchipState *oc, uint32_t addr, uint32_t size, uint32_t val, int32_t *resched) {
    uint32_t cur = 0, w = 0;
    if (sys_reg_read(oc, addr, &cur, &w) && w == size) {
        return sys_reg_write(oc, addr, val, resched);
    }
    if (addr >= 0x0008C280u && addr + size <= 0x0008C296u) {
        for (uint32_t i = 0; i < size; i++) {
            uint8_t b = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
            sys_reg_write(oc, addr + i, b, resched);
        }
        return 1;
    }
    /* Sub-byte write into 2B/4B register */
    for (uint32_t back = 0u; back <= 3u; back++) {
        uint32_t base = addr - back;
        if (sys_reg_read(oc, base, &cur, &w) && w > size && addr + size <= base + w) {
            uint32_t shift = (base + w - (addr + size)) * 8u;
            uint32_t mask = ((1u << (size * 8u)) - 1u) << shift;
            uint32_t merged = (cur & ~mask) | ((val << shift) & mask);
            return sys_reg_write(oc, base, merged, resched);
        }
    }
    return 0;
}

/* =========================================================================
 * GPIO + Sub-CPU bit-bang fast path (0x0008C000..0x0008C0FF)
 * ========================================================================= */

static inline uint8_t gpio_read_port_u8(const RxOnchipState *oc, uint32_t port) {
    uint32_t pdr = (uint32_t)oc->gpio_pdr[port];
    uint32_t podr = (uint32_t)oc->gpio_podr[port];
    uint32_t driving = pdr & ~((uint32_t)oc->gpio_od_mask[port] & podr);
    uint32_t ext = (~driving) & (uint32_t)oc->gpio_ext_mask[port];
    uint32_t pull = (~driving) & (~ext);
    return (uint8_t)(((driving & podr)
            | (ext & (uint32_t)oc->gpio_ext_drive[port])
            | (pull & ((uint32_t)oc->gpio_pcr[port] | (uint32_t)oc->gpio_default_pull[port]))) & 0xFFu);
}

static inline uint32_t gpio_read_u8(const RxOnchipState *oc, uint32_t off) {
    if (off < 0x20u) return (uint32_t)oc->gpio_pdr[off];
    if (off < 0x40u) return (uint32_t)oc->gpio_podr[off - 0x20u];
    if (off < 0x60u) return (uint32_t)gpio_read_port_u8(oc, off - 0x40u);
    if (off < 0x80u) return (uint32_t)oc->gpio_pmr[off - 0x60u];
    if (off < 0xC0u) return (uint32_t)oc->gpio_odr[off - 0x80u];
    if (off < 0xE0u) return (uint32_t)oc->gpio_pcr[off - 0xC0u];
    return (uint32_t)oc->gpio_dscr[off - 0xE0u];
}

static inline void gpio_write_u8(RxOnchipState *oc, uint32_t off, uint32_t val, uint32_t cur_pc) {
    uint8_t b = (uint8_t)(val & 0xFFu);
    if (oc->subcpu_enabled && (off == 0x06u || off == 0x26u)) {
        uint8_t *reg = (off == 0x06u) ? &oc->gpio_pdr[6] : &oc->gpio_podr[6];
        uint8_t old_r = *reg;
        if (old_r == b) return;
        uint8_t old_val = gpio_read_port_u8(oc, 6u);
        *reg = b;
        uint8_t new_val = gpio_read_port_u8(oc, 6u);
        uint8_t changed = old_val ^ new_val;
        uint8_t cw = changed & oc->gpio_watched_mask[6];
        if (cw == 0u) return;
        if ((cw & (uint8_t)~0x50u) == 0u
            && !((changed & 0x40u) && ((new_val & 0x80u) || oc->subcpu_rx_active))
            && (oc->gpio_watched_mask[16] & 0x40u) == 0u
            && oc->subcpu_tx_len < 256u) {
            if (changed & 0x10u) {
                if (!(old_val & 0x10u) && (new_val & 0x10u)) {
                    if (oc->subcpu_tx_active && oc->subcpu_ack_level == 0u && !(new_val & 0x80u)) {
                        uint8_t mosi = (new_val >> 6) & 1u;
                        oc->subcpu_tx_cur_byte |= (uint8_t)(mosi << oc->subcpu_tx_bit_idx);
                        oc->subcpu_tx_bit_idx++;
                        if (oc->subcpu_tx_bit_idx == 8u) {
                            oc->subcpu_tx_buf[oc->subcpu_tx_len++] = oc->subcpu_tx_cur_byte;
                            oc->subcpu_tx_bit_idx = 0u;
                            oc->subcpu_tx_cur_byte = 0u;
                        }
                        oc->subcpu_dirty = 1u;
                    }
                } else if ((old_val & 0x10u) && !(new_val & 0x10u)) {
                    if (oc->subcpu_rx_active) {
                        uint8_t bit;
                        if (oc->subcpu_rx_byte_idx < oc->subcpu_rx_len) {
                            bit = (oc->subcpu_rx_buf[oc->subcpu_rx_byte_idx] >> oc->subcpu_rx_bit_idx) & 1u;
                            oc->subcpu_rx_bit_idx++;
                            if (oc->subcpu_rx_bit_idx == 8u) {
                                oc->subcpu_rx_bit_idx = 0u;
                                oc->subcpu_rx_byte_idx++;
                            }
                        } else {
                            bit = 1u;
                        }
                        oc->subcpu_miso_level = bit;
                        oc->gpio_ext_mask[16] |= 0x40u;
                        if (bit) oc->gpio_ext_drive[16] |= 0x40u;
                        else     oc->gpio_ext_drive[16] &= (uint8_t)~0x40u;
                        oc->subcpu_dirty = 1u;
                    }
                }
            }
            return;
        }
        *reg = old_r;
        oc->gpio_write_cb(off, b, cur_pc);
        return;
    }
    if (off < 0x20u) {
        uint8_t old_r = oc->gpio_pdr[off];
        if (old_r == b) return;
        if (((old_r ^ b) & oc->gpio_watched_mask[off]) == 0u) { oc->gpio_pdr[off] = b; return; }
    } else if (off < 0x40u) {
        uint32_t port = off - 0x20u;
        uint8_t old_r = oc->gpio_podr[port];
        if (old_r == b) return;
        if (((old_r ^ b) & oc->gpio_watched_mask[port]) == 0u) { oc->gpio_podr[port] = b; return; }
    } else if (off < 0x60u) {
        return;
    } else if (off < 0x80u) {
        oc->gpio_pmr[off - 0x60u] = b;
        return;
    } else if (off < 0xC0u) {
        uint32_t idx = off - 0x80u;
        uint32_t port = idx >> 1;
        uint8_t old_r = oc->gpio_odr[idx];
        if (old_r == b) return;
        uint8_t old_val = gpio_read_port_u8(oc, port);
        oc->gpio_odr[idx] = b;
        uint8_t odr0 = oc->gpio_odr[port * 2u];
        uint8_t odr1 = oc->gpio_odr[port * 2u + 1u];
        uint8_t od = 0u;
        for (uint32_t pin = 0u; pin < 4u; pin++) {
            if ((odr0 >> (pin * 2u)) & 1u) od |= (uint8_t)(1u << pin);
            if ((odr1 >> (pin * 2u)) & 1u) od |= (uint8_t)(1u << (pin + 4u));
        }
        uint8_t old_od = oc->gpio_od_mask[port];
        oc->gpio_od_mask[port] = od;
        uint8_t new_val = gpio_read_port_u8(oc, port);
        if (((old_val ^ new_val) & oc->gpio_watched_mask[port]) == 0u) return;
        oc->gpio_odr[idx] = old_r;
        oc->gpio_od_mask[port] = old_od;
    } else if (off < 0xE0u) {
        uint32_t port = off - 0xC0u;
        uint8_t old_r = oc->gpio_pcr[port];
        if (old_r == b) return;
        if (((old_r ^ b) & oc->gpio_watched_mask[port]) == 0u) { oc->gpio_pcr[port] = b; return; }
    } else {
        oc->gpio_dscr[off - 0xE0u] = b;
        return;
    }
    oc->gpio_write_cb(off, b, cur_pc);
}

/* =========================================================================
 * Timers MMIO (CMT, TPU, TMR0/1, CMTW0)
 * ========================================================================= */

static int tpu_reg_read(RxOnchipState *oc, uint32_t addr, uint32_t size, uint64_t now_steps, uint32_t *val_out, int32_t *resched) {
    if (addr == 0x00088100u && size == 1u) {
        onchip_timers_sync(oc, now_steps, resched);
        *val_out = oc->tpu_tstr;
        return 1;
    }
    if (addr == 0x00088101u && size == 1u) {
        onchip_timers_sync(oc, now_steps, resched);
        *val_out = oc->tpu_tsyr;
        return 1;
    }
    if (addr >= 0x00088110u && addr < 0x00088170u) {
        uint32_t rel = addr - 0x00088110u;
        uint32_t idx = rel >> 4;
        uint32_t off = rel & 0x0Fu;
        RxTpuState *ch = &oc->tpu[idx];
        if (ch->running) onchip_timers_sync(oc, now_steps, resched);
        if (size == 1u) {
            switch (off) {
                case 0x0: *val_out = ch->tcr;   return 1;
                case 0x1: *val_out = ch->tmdr;  return 1;
                case 0x2: *val_out = ch->tior;  return 1;
                case 0x3: if (ch->has_cd) { *val_out = ch->tiorl; return 1; } return 0;
                case 0x4: *val_out = ch->tier;  return 1;
                case 0x5: *val_out = ch->tsr;   return 1;
                case 0x6: *val_out = (ch->tcnt >> 8) & 0xFFu; return 1;
                case 0x7: *val_out = ch->tcnt & 0xFFu; return 1;
                case 0x8: *val_out = (ch->tgra >> 8) & 0xFFu; return 1;
                case 0x9: *val_out = ch->tgra & 0xFFu; return 1;
                case 0xA: *val_out = (ch->tgrb >> 8) & 0xFFu; return 1;
                case 0xB: *val_out = ch->tgrb & 0xFFu; return 1;
                case 0xC: if (ch->has_cd) { *val_out = (ch->tgrc >> 8) & 0xFFu; return 1; } return 0;
                case 0xD: if (ch->has_cd) { *val_out = ch->tgrc & 0xFFu; return 1; } return 0;
                case 0xE: if (ch->has_cd) { *val_out = (ch->tgrd >> 8) & 0xFFu; return 1; } return 0;
                case 0xF: if (ch->has_cd) { *val_out = ch->tgrd & 0xFFu; return 1; } return 0;
            }
        } else if (size == 2u) {
            switch (off) {
                case 0x6: *val_out = ch->tcnt; return 1;
                case 0x8: *val_out = ch->tgra; return 1;
                case 0xA: *val_out = ch->tgrb; return 1;
                case 0xC: if (ch->has_cd) { *val_out = ch->tgrc; return 1; } return 0;
                case 0xE: if (ch->has_cd) { *val_out = ch->tgrd; return 1; } return 0;
                default: break;
            }
        }
    }
    return 0;
}

static int tpu_reg_write(RxOnchipState *oc, uint32_t addr, uint32_t size, uint32_t val, uint64_t now_steps, int32_t *resched) {
    if (addr == 0x00088100u && size == 1u) {
        onchip_timers_sync(oc, now_steps, resched);
        uint8_t new_tstr = (uint8_t)(val & 0x3Fu);
        if (new_tstr != oc->tpu_tstr) {
            uint8_t newly = (uint8_t)(new_tstr & ~oc->tpu_tstr);
            oc->tpu_tstr = new_tstr;
            for (int i = 0; i < 6; i++) {
                oc->tpu[i].running = (uint8_t)((new_tstr >> i) & 1u);
            }
            oc->timers_dirty = 1u;
            if (newly) notify_deadline_maybe(oc, now_steps, resched);
            else { oc->deadline_valid = 0u; oc->sched_deadline_valid = 0u; }
        }
        return 1;
    }
    if (addr == 0x00088101u && size == 1u) {
        onchip_timers_sync(oc, now_steps, resched);
        oc->tpu_tsyr = (uint8_t)(val & 0xFFu);
        oc->timers_dirty = 1u;
        return 1;
    }
    if (addr >= 0x00088110u && addr < 0x00088170u) {
        uint32_t rel = addr - 0x00088110u;
        uint32_t idx = rel >> 4;
        uint32_t off = rel & 0x0Fu;
        RxTpuState *ch = &oc->tpu[idx];
        if (ch->running) onchip_timers_sync(oc, now_steps, resched);
        if (size == 1u) {
            switch (off) {
                case 0x0:
                    ch->tcr = (uint8_t)val; oc->timers_dirty = 1u;
                    if (ch->running) notify_deadline_maybe(oc, now_steps, resched);
                    return 1;
                case 0x1: ch->tmdr = (uint8_t)val; oc->timers_dirty = 1u; return 1;
                case 0x2: ch->tior = (uint8_t)val; oc->timers_dirty = 1u; return 1;
                case 0x3: if (ch->has_cd) { ch->tiorl = (uint8_t)val; oc->timers_dirty = 1u; return 1; } return 0;
                case 0x4:
                    ch->tier = (uint8_t)val; oc->timers_dirty = 1u;
                    if (ch->running) notify_deadline_maybe(oc, now_steps, resched);
                    return 1;
                case 0x5:
                    /* W0C: writing 0 clears bits, writing 1 leaves unchanged */
                    ch->tsr &= (uint8_t)val; oc->timers_dirty = 1u;
                    return 1;
                default: return 0;
            }
        } else if (size == 2u) {
            uint16_t v16 = (uint16_t)(val & 0xFFFFu);
            switch (off) {
                case 0x6:
                    ch->tcnt = v16; oc->timers_dirty = 1u;
                    if (ch->running) notify_deadline_maybe(oc, now_steps, resched);
                    return 1;
                case 0x8:
                    if (ch->running && ((ch->tcr >> 5) & 7u) == 0u) {
                        uint32_t ahead = ((uint32_t)v16 - (uint32_t)ch->tcnt) & 0xFFFFu;
                        uint32_t behind = ((uint32_t)ch->tcnt - (uint32_t)v16) & 0xFFFFu;
                        if (ahead <= 1u || behind <= 64u) {
                            if (ahead != 1u) v16 = (uint16_t)((ch->tcnt + 1u) & 0xFFFFu);
                            ch->rem = 0u;
                        }
                    }
                    ch->tgra = v16; oc->timers_dirty = 1u;
                    if (ch->running) notify_deadline_maybe(oc, now_steps, resched);
                    return 1;
                case 0xA:
                    ch->tgrb = v16; oc->timers_dirty = 1u;
                    if (ch->running) notify_deadline_maybe(oc, now_steps, resched);
                    return 1;
                case 0xC: if (ch->has_cd) { ch->tgrc = v16; oc->timers_dirty = 1u; return 1; } return 0;
                case 0xE: if (ch->has_cd) { ch->tgrd = v16; oc->timers_dirty = 1u; return 1; } return 0;
                default: return 0;
            }
        }
    }
    return 0;
}

static int cmt_reg_read(RxOnchipState *oc, uint32_t addr, uint32_t size, uint64_t now_steps, uint32_t *val_out, int32_t *resched) {
    if (size != 2u && size != 1u) return 0;
    uint32_t aligned = addr & ~1u;
    uint32_t v16 = 0;
    onchip_timers_sync(oc, now_steps, resched);
    if (aligned == 0x00088000u) {
        v16 = (oc->cmt[0].running ? 1u : 0u) | (oc->cmt[1].running ? 2u : 0u);
    } else if (aligned == 0x00088010u) {
        v16 = (oc->cmt[2].running ? 1u : 0u) | (oc->cmt[3].running ? 2u : 0u);
    } else {
        int ch_idx = -1;
        uint32_t base = 0;
        if (aligned >= 0x00088002u && aligned <= 0x00088006u)      { ch_idx = 0; base = 0x00088002u; }
        else if (aligned >= 0x00088008u && aligned <= 0x0008800Cu) { ch_idx = 1; base = 0x00088008u; }
        else if (aligned >= 0x00088012u && aligned <= 0x00088016u) { ch_idx = 2; base = 0x00088012u; }
        else if (aligned >= 0x00088018u && aligned <= 0x0008801Cu) { ch_idx = 3; base = 0x00088018u; }
        else return 0;
        uint32_t off = aligned - base;
        if (off == 0u) v16 = oc->cmt[ch_idx].cmcr;
        else if (off == 2u) v16 = oc->cmt[ch_idx].cmcnt;
        else if (off == 4u) v16 = oc->cmt[ch_idx].cmcor;
        else return 0;
    }
    if (size == 2u) { *val_out = v16; return 1; }
    *val_out = (addr & 1u) ? (v16 & 0xFFu) : ((v16 >> 8) & 0xFFu);
    return 1;
}

static int cmt_reg_write(RxOnchipState *oc, uint32_t addr, uint32_t size, uint32_t val, uint64_t now_steps, int32_t *resched) {
    if (size != 2u && size != 1u) return 0;
    uint32_t aligned = addr & ~1u;
    uint32_t cur = 0;
    if (!cmt_reg_read(oc, aligned, 2u, now_steps, &cur, resched)) return 0;
    uint16_t v16;
    if (size == 2u) v16 = (uint16_t)(val & 0xFFFFu);
    else if (addr & 1u) v16 = (uint16_t)((cur & 0xFF00u) | (val & 0xFFu));
    else v16 = (uint16_t)(((val & 0xFFu) << 8) | (cur & 0xFFu));

    if (aligned == 0x00088000u || aligned == 0x00088010u) {
        uint32_t base_ch = (aligned == 0x00088000u) ? 0u : 2u;
        for (uint32_t o = 0u; o < 2u; o++) {
            uint32_t idx = base_ch + o;
            uint8_t new_run = (uint8_t)((v16 >> o) & 1u);
            uint8_t old_run = oc->cmt[idx].running;
            oc->cmt[idx].running = new_run;
            if (new_run != old_run) {
                oc->timers_dirty = 1u;
                if (oc->cmt_start_cb) oc->cmt_start_cb(idx, new_run);
            }
        }
        notify_deadline_maybe(oc, now_steps, resched);
        return 1;
    }
    int ch_idx = -1;
    uint32_t base = 0;
    if (aligned >= 0x00088002u && aligned <= 0x00088006u)      { ch_idx = 0; base = 0x00088002u; }
    else if (aligned >= 0x00088008u && aligned <= 0x0008800Cu) { ch_idx = 1; base = 0x00088008u; }
    else if (aligned >= 0x00088012u && aligned <= 0x00088016u) { ch_idx = 2; base = 0x00088012u; }
    else if (aligned >= 0x00088018u && aligned <= 0x0008801Cu) { ch_idx = 3; base = 0x00088018u; }
    else return 0;
    uint32_t off = aligned - base;
    if (off == 0u) oc->cmt[ch_idx].cmcr = v16;
    else if (off == 2u) oc->cmt[ch_idx].cmcnt = v16;
    else if (off == 4u) oc->cmt[ch_idx].cmcor = v16;
    else return 0;
    oc->timers_dirty = 1u;
    notify_deadline_maybe(oc, now_steps, resched);
    return 1;
}

static int cmtw_reg_read(RxOnchipState *oc, uint32_t addr, uint32_t size, uint64_t now_steps, uint32_t *val_out, int32_t *resched) {
    onchip_timers_sync(oc, now_steps, resched);
    uint32_t off = addr - 0x00094280u;
    if (size == 2u) {
        if (off == 0x00u) { *val_out = oc->cmtw.cmwstr; return 1; }
        if (off == 0x04u) { *val_out = oc->cmtw.cmwcr;  return 1; }
        if (off == 0x08u) { *val_out = oc->cmtw.cmwior; return 1; }
    } else if (size == 4u) {
        if (off == 0x10u) { *val_out = oc->cmtw.cmwcnt;  return 1; }
        if (off == 0x14u) { *val_out = oc->cmtw.cmwcor;  return 1; }
        if (off == 0x18u) { *val_out = oc->cmtw.cmwicr0; return 1; }
        if (off == 0x1Cu) { *val_out = oc->cmtw.cmwicr1; return 1; }
        if (off == 0x20u) { *val_out = oc->cmtw.cmwocr0; return 1; }
        if (off == 0x24u) { *val_out = oc->cmtw.cmwocr1; return 1; }
    }
    return 0;
}

static int cmtw_reg_write(RxOnchipState *oc, uint32_t addr, uint32_t size, uint32_t val, uint64_t now_steps, int32_t *resched) {
    onchip_timers_sync(oc, now_steps, resched);
    uint32_t off = addr - 0x00094280u;
    if (size == 2u) {
        if (off == 0x00u) {
            oc->cmtw.cmwstr = (uint16_t)val;
            oc->cmtw.active = (uint8_t)(val & 1u);
            oc->timers_dirty = 1u;
            notify_deadline_maybe(oc, now_steps, resched);
            return 1;
        }
        if (off == 0x04u) {
            oc->cmtw.cmwcr = (uint16_t)val;
            oc->timers_dirty = 1u;
            notify_deadline_maybe(oc, now_steps, resched);
            return 1;
        }
        if (off == 0x08u) { oc->cmtw.cmwior = (uint16_t)val; oc->timers_dirty = 1u; return 1; }
    } else if (size == 4u) {
        if (off == 0x10u) {
            oc->cmtw.cmwcnt = val; oc->timers_dirty = 1u;
            notify_deadline_maybe(oc, now_steps, resched);
            return 1;
        }
        if (off == 0x14u) { oc->cmtw.cmwcor  = val; oc->timers_dirty = 1u; return 1; }
        if (off == 0x18u) { oc->cmtw.cmwicr0 = val; oc->timers_dirty = 1u; return 1; }
        if (off == 0x1Cu) { oc->cmtw.cmwicr1 = val; oc->timers_dirty = 1u; return 1; }
        if (off == 0x20u) { oc->cmtw.cmwocr0 = val; oc->timers_dirty = 1u; return 1; }
        if (off == 0x24u) { oc->cmtw.cmwocr1 = val; oc->timers_dirty = 1u; return 1; }
    }
    return 0;
}

/* =========================================================================
 * S12AD0 / S12AD1 (0x00089000..0x0008917F)
 * ========================================================================= */

static inline uint8_t adc_read_byte(const RxOnchipState *oc, uint32_t unit, uint32_t off) {
    if (off >= 0x80u) return 0u;
    if (off >= 0x20u && off < 0x4Au) {
        uint32_t rel = off - 0x20u;
        uint16_t val = oc->adc_channels[unit][rel >> 1];
        return (rel & 1u) ? (uint8_t)(val & 0xFFu) : (uint8_t)((val >> 8) & 0xFFu);
    }
    return oc->adc_regs[unit][off];
}

static inline void adc_write_byte(RxOnchipState *oc, uint32_t unit, uint32_t off, uint8_t b) {
    if (off >= 0x80u) return;
    if (off >= 0x20u && off < 0x4Au) return; /* ADDR0..20 read-only */
    if (off == 0x00u && (b & 0x80u)) {
        oc->adc_conversions++;
        oc->adc_unit_conversions[unit]++;
        oc->adc_dirty = 1u;
        b &= (uint8_t)~0x80u;
    }
    oc->adc_regs[unit][off] = b;
}

/* =========================================================================
 * Unified MMIO Read / Write Dispatch
 * ========================================================================= */

int onchip_mmio_read(
    RxOnchipState *oc,
    uint32_t addr,
    uint32_t size,
    uint64_t now_steps,
    uint32_t *val_out,
    int32_t *reschedule_out
) {
    /* 1. GPIO: 0x0008C000..0x0008C0FF */
    if (oc->gpio_enabled && (addr & 0xFFFFFF00u) == 0x0008C000u) {
        uint32_t off = addr & 0xFFu;
        if (off + size <= 0x100u) {
            if (size == 1u) { *val_out = gpio_read_u8(oc, off); return 1; }
            uint32_t acc = 0;
            for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | gpio_read_u8(oc, off + i);
            *val_out = acc;
            return 1;
        }
    }

    /* 2. ICU: 0x00087000..0x0008752F */
    if (oc->icu_enabled && addr >= 0x00087000u && addr < 0x00087530u) {
        if (addr < 0x00087100u) {
            onchip_timers_sync_irqs(oc, now_steps, reschedule_out);
            uint32_t off = addr - 0x00087000u;
            if (size == 1u) { *val_out = oc->icu_ir[off]; return 1; }
            if (off + size <= 256u) {
                uint32_t acc = 0;
                for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->icu_ir[off + i];
                *val_out = acc;
                return 1;
            }
        } else if (addr >= 0x00087200u && addr < 0x00087220u) {
            uint32_t off = addr - 0x00087200u;
            if (size == 1u) { *val_out = oc->icu_ier[off]; return 1; }
            if (off + size <= 32u) {
                uint32_t acc = 0;
                for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->icu_ier[off + i];
                *val_out = acc;
                return 1;
            }
        } else if (addr >= 0x00087300u && addr < 0x00087400u) {
            uint32_t off = addr - 0x00087300u;
            if (size == 1u) { *val_out = oc->icu_ipr[off]; return 1; }
            if (off + size <= 256u) {
                uint32_t acc = 0;
                for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->icu_ipr[off + i];
                *val_out = acc;
                return 1;
            }
        } else if (addr >= 0x00087400u && addr < 0x00087420u) {
            uint32_t off = addr - 0x00087400u;
            if (off + size <= 32u) {
                uint32_t acc = 0;
                for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->icu_dmrsr_raw[off + i];
                *val_out = acc;
                return 1;
            }
        } else if (addr >= 0x00087500u && addr < 0x00087510u) {
            uint32_t off = addr - 0x00087500u;
            if (off + size <= 16u) {
                uint32_t acc = 0;
                for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->icu_irqcr[off + i];
                *val_out = acc;
                return 1;
            }
        } else if (addr >= 0x00087520u && addr < 0x00087522u && addr + size <= 0x00087522u) {
            uint32_t off = addr - 0x00087520u;
            uint32_t acc = 0;
            for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->icu_irqflte[off + i];
            *val_out = acc;
            return 1;
        } else if (addr >= 0x00087528u && addr < 0x0008752Cu && addr + size <= 0x0008752Cu) {
            uint32_t off = addr - 0x00087528u;
            uint32_t acc = 0;
            for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->icu_irqfltc[off + i];
            *val_out = acc;
            return 1;
        }
    }

    /* 3. Timers: TPU, CMT, TMR0/1, CMTW0 */
    if (oc->timers_enabled) {
        if (addr >= 0x00088100u && addr < 0x00088170u) {
            if (tpu_reg_read(oc, addr, size, now_steps, val_out, reschedule_out)) return 1;
        } else if (addr >= 0x00088000u && addr < 0x00088020u) {
            if (cmt_reg_read(oc, addr, size, now_steps, val_out, reschedule_out)) return 1;
        } else if (addr >= 0x00088200u && addr + size <= 0x0008820Cu && oc->tmr_regs) {
            onchip_timers_sync(oc, now_steps, reschedule_out);
            uint32_t off = addr - 0x00088200u;
            uint32_t acc = 0;
            for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | oc->tmr_regs[off + i];
            *val_out = acc;
            return 1;
        } else if (addr >= 0x00094280u && addr < 0x000942A8u) {
            if (cmtw_reg_read(oc, addr, size, now_steps, val_out, reschedule_out)) return 1;
        }
    }

    /* 4. S12AD0 / S12AD1: 0x00089000..0x0008917F */
    if (oc->adc_enabled) {
        if (addr >= 0x00089000u && addr + size <= 0x00089080u) {
            uint32_t off = addr - 0x00089000u;
            uint32_t acc = 0;
            for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | adc_read_byte(oc, 0u, off + i);
            *val_out = acc;
            return 1;
        }
        if (addr >= 0x00089100u && addr + size <= 0x00089180u) {
            uint32_t off = addr - 0x00089100u;
            uint32_t acc = 0;
            for (uint32_t i = 0; i < size; i++) acc = (acc << 8) | adc_read_byte(oc, 1u, off + i);
            *val_out = acc;
            return 1;
        }
    }

    /* 5. SYSTEM / CGC: 0x00080006..0x000803FF and 0x0008C280..0x0008C295 */
    if (oc->sys_enabled && ((addr >= 0x00080006u && addr < 0x00080400u) || (addr >= 0x0008C280u && addr <= 0x0008C295u))) {
        if (sys_mmio_read(oc, addr, size, val_out)) return 1;
    }

    /* 6. SDHI hot polling reads: 0x0008AC00..0x0008ADFF */
    if (oc->sdhi_enabled && size == 4u && addr >= 0x0008AC00u && addr < 0x0008AE00u) {
        uint32_t off = addr - 0x0008AC00u;
        if (off == 0x00u) { *val_out = 0u; return 1; }
        if (off == 0x08u) { *val_out = oc->sdhi_argument; return 1; }
        if (off == 0x18u) { *val_out = oc->sdhi_rsp[0]; return 1; }
        if (off == 0x20u) { *val_out = oc->sdhi_rsp[1]; return 1; }
        if (off == 0x28u) { *val_out = oc->sdhi_rsp[2]; return 1; }
        if (off == 0x30u) { *val_out = oc->sdhi_rsp[3]; return 1; }
        if (off == 0x38u) { *val_out = oc->sdhi_info1 | (oc->sdhi_card_present ? 0xA0u : 0u); return 1; }
        if (off == 0x3Cu) { *val_out = oc->sdhi_info2 | 0x2000u; return 1; }
    }

    /* 7. USBa hot status/config reads: 0x000D0400..0x000D050F */
    if (oc->usb_enabled && size == 2u && addr >= 0x000D0400u && addr < 0x000D0510u && (addr & 1u) == 0u) {
        uint32_t off = addr - 0x000D0400u;
        switch (off) {
            case 0x00u: *val_out = oc->usb_syscfg; return 1;
            case 0x02u: *val_out = oc->usb_buswait; return 1;
            case 0x04u: *val_out = (oc->usb_vbus_connected && (oc->usb_syscfg & 0x0010u)) ? 1u : 0u; return 1;
            case 0x06u: *val_out = 1u; return 1; /* PLLSTA.PLLLOCK */
            case 0x08u: *val_out = oc->usb_dvstctr0; return 1;
            case 0x0Cu: *val_out = oc->usb_testmode; return 1;
            case 0x30u: *val_out = oc->usb_intenb0; return 1;
            case 0x36u: *val_out = oc->usb_brdyenb; return 1;
            case 0x38u: *val_out = oc->usb_nrdyenb; return 1;
            case 0x3Au: *val_out = oc->usb_bempenb; return 1;
            case 0x3Cu: *val_out = oc->usb_sofcfg; return 1;
            case 0x3Eu: *val_out = oc->usb_physet; return 1;
            case 0x40u: {
                uint32_t v = oc->usb_intsts0_latched & 0xF808u;
                if (oc->usb_bempsts & oc->usb_bempenb) v |= (1u << 10);
                if (oc->usb_nrdysts & oc->usb_nrdyenb) v |= (1u << 9);
                if (oc->usb_brdysts & oc->usb_brdyenb) v |= (1u << 8);
                if (oc->usb_vbus_connected) v |= (1u << 7);
                v |= ((uint32_t)(oc->usb_dvsq & 7u) << 4) | (uint32_t)(oc->usb_ctsq & 7u);
                *val_out = v;
                return 1;
            }
            case 0x46u: *val_out = oc->usb_brdysts; return 1;
            case 0x48u: *val_out = oc->usb_nrdysts; return 1;
            case 0x4Au: *val_out = oc->usb_bempsts; return 1;
            case 0x4Cu: *val_out = oc->usb_frmnum; return 1;
            case 0x4Eu: *val_out = oc->usb_ufrmnum; return 1;
            case 0x50u: *val_out = oc->usb_usbaddr; return 1;
            case 0x54u: *val_out = oc->usb_usbreq; return 1;
            case 0x56u: *val_out = oc->usb_usbval; return 1;
            case 0x58u: *val_out = oc->usb_usbindx; return 1;
            case 0x5Au: *val_out = oc->usb_usbleng; return 1;
            case 0x102u: *val_out = oc->usb_suspmode; return 1;
            default: break;
        }
    }

    return 0;
}

int onchip_mmio_write(
    RxOnchipState *oc,
    uint32_t addr,
    uint32_t size,
    uint32_t val,
    uint64_t now_steps,
    uint32_t cur_pc,
    int32_t *reschedule_out
) {
    /* 1. GPIO: 0x0008C000..0x0008C0FF */
    if (oc->gpio_enabled && (addr & 0xFFFFFF00u) == 0x0008C000u) {
        uint32_t off = addr & 0xFFu;
        if (off + size <= 0x100u) {
            if (size == 1u) {
                gpio_write_u8(oc, off, val, cur_pc);
                return 1;
            }
            for (uint32_t i = 0; i < size; i++) {
                uint8_t b = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
                gpio_write_u8(oc, off + i, b, cur_pc);
            }
            return 1;
        }
    }

    /* 2. ICU: 0x00087000..0x0008752F */
    if (oc->icu_enabled && addr >= 0x00087000u && addr < 0x00087530u) {
        if (addr < 0x00087100u) {
            uint32_t off = addr - 0x00087000u;
            if (off + size <= 256u) {
                for (uint32_t i = 0; i < size; i++) {
                    uint8_t b = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
                    if ((b & 1u) == 0u) oc->icu_ir[off + i] = 0u;
                }
                return 1;
            }
        } else if (addr >= 0x00087200u && addr < 0x00087220u) {
            uint32_t off = addr - 0x00087200u;
            if (off + size <= 32u) {
                int any_newly = 0;
                int any_pending = 0;
                for (uint32_t i = 0; i < size; i++) {
                    uint32_t idx = off + i;
                    uint8_t b = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
                    uint8_t old = oc->icu_ier[idx];
                    if (b != old) {
                        oc->icu_ier[idx] = b;
                        uint32_t w = idx >> 3;
                        uint32_t shift = (idx & 7u) << 3;
                        oc->icu_ier_mask[w] ^= ((uint64_t)(old ^ b)) << shift;
                        oc->icu_active_mask[w] = oc->icu_ier_mask[w] | oc->icu_dmrsr_mask[w];
                        oc->icu_route_gen++;
                        oc->icu_dirty = 1u;
                        uint8_t newly = (uint8_t)(b & ~old);
                        if (newly) {
                            any_newly = 1;
                            uint32_t base = idx << 3;
                            for (uint32_t bit = 0; bit < 8u; bit++) {
                                if ((newly & (1u << bit)) && (oc->icu_ir[base + bit] & 1u)) {
                                    any_pending = 1;
                                }
                            }
                        }
                    }
                }
                if (any_pending) {
                    if (reschedule_out) *reschedule_out = 1;
                } else if (any_newly) {
                    oc->sched_deadline_valid = 0u;
                    if (reschedule_out && oc->timers_enabled) {
                        onchip_timers_sync(oc, now_steps, reschedule_out);
                        if (oc->slice_limit > 0ull) {
                            int has = 0;
                            uint64_t next_irq = onchip_timers_next_interrupt_steps(oc, now_steps, &has);
                            if (has && next_irq < oc->slice_limit) *reschedule_out = 1;
                        } else {
                            *reschedule_out = 1;
                        }
                    }
                }
                return 1;
            }
        } else if (addr >= 0x00087300u && addr < 0x00087400u) {
            uint32_t off = addr - 0x00087300u;
            if (off + size <= 256u) {
                for (uint32_t i = 0; i < size; i++) {
                    uint8_t b = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0x0Fu);
                    oc->icu_ipr[off + i] = b;
                }
                return 1;
            }
        } else if (addr >= 0x00087400u && addr < 0x00087420u) {
            uint32_t off = addr - 0x00087400u;
            if (off + size <= 32u) {
                int changed = 0;
                for (uint32_t i = 0; i < size; i++) {
                    uint32_t idx = off + i;
                    uint8_t b = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
                    oc->icu_dmrsr_raw[idx] = b;
                    if ((idx & 3u) == 0u) {
                        uint32_t ch = idx >> 2;
                        if (oc->icu_dmrsr[ch] != b) {
                            oc->icu_dmrsr[ch] = b;
                            changed = 1;
                        }
                    }
                }
                if (changed) {
                    onchip_icu_rebuild_masks(oc);
                    oc->icu_dirty = 1u;
                    if (reschedule_out) *reschedule_out = 1;
                }
                return 1;
            }
        } else if (addr >= 0x00087500u && addr < 0x00087510u) {
            uint32_t off = addr - 0x00087500u;
            if (off + size <= 16u) {
                for (uint32_t i = 0; i < size; i++) {
                    oc->icu_irqcr[off + i] = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
                }
                return 1;
            }
        } else if (addr >= 0x00087520u && addr < 0x00087522u && addr + size <= 0x00087522u) {
            uint32_t off = addr - 0x00087520u;
            for (uint32_t i = 0; i < size; i++) {
                oc->icu_irqflte[off + i] = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
            }
            return 1;
        } else if (addr >= 0x00087528u && addr < 0x0008752Cu && addr + size <= 0x0008752Cu) {
            uint32_t off = addr - 0x00087528u;
            for (uint32_t i = 0; i < size; i++) {
                oc->icu_irqfltc[off + i] = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
            }
            return 1;
        }
    }

    /* 3. Timers: TPU, CMT, TMR0/1, CMTW0 */
    if (oc->timers_enabled) {
        if (addr >= 0x00088100u && addr < 0x00088170u) {
            if (tpu_reg_write(oc, addr, size, val, now_steps, reschedule_out)) return 1;
        } else if (addr >= 0x00088000u && addr < 0x00088020u) {
            if (cmt_reg_write(oc, addr, size, val, now_steps, reschedule_out)) return 1;
        } else if (addr >= 0x00088200u && addr + size <= 0x0008820Cu && oc->tmr_regs) {
            onchip_timers_sync(oc, now_steps, reschedule_out);
            uint32_t off = addr - 0x00088200u;
            for (uint32_t i = 0; i < size; i++) {
                oc->tmr_regs[off + i] = (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu);
            }
            oc->tmr_active = (uint8_t)tmr_is_running(oc->tmr_regs);
            oc->timers_dirty = 1u;
            notify_deadline_maybe(oc, now_steps, reschedule_out);
            return 1;
        } else if (addr >= 0x00094280u && addr < 0x000942A8u) {
            if (cmtw_reg_write(oc, addr, size, val, now_steps, reschedule_out)) return 1;
        }
    }

    /* 4. S12AD0 / S12AD1: 0x00089000..0x0008917F */
    if (oc->adc_enabled) {
        if (addr >= 0x00089000u && addr + size <= 0x00089080u) {
            uint32_t off = addr - 0x00089000u;
            for (uint32_t i = 0; i < size; i++) {
                adc_write_byte(oc, 0u, off + i, (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu));
            }
            return 1;
        }
        if (addr >= 0x00089100u && addr + size <= 0x00089180u) {
            uint32_t off = addr - 0x00089100u;
            for (uint32_t i = 0; i < size; i++) {
                adc_write_byte(oc, 1u, off + i, (uint8_t)((val >> ((size - 1u - i) * 8u)) & 0xFFu));
            }
            return 1;
        }
    }

    /* 5. SYSTEM / CGC: 0x00080006..0x000803FF and 0x0008C280..0x0008C295 */
    if (oc->sys_enabled && ((addr >= 0x00080006u && addr < 0x00080400u) || (addr >= 0x0008C280u && addr <= 0x0008C295u))) {
        if (sys_mmio_write(oc, addr, size, val, reschedule_out)) return 1;
    }

    /* 6. SDHI hot scalar writes: ARG, INFO1(W0C), INFO2(W0C) */
    if (oc->sdhi_enabled && size == 4u && addr >= 0x0008AC00u && addr < 0x0008AE00u) {
        uint32_t off = addr - 0x0008AC00u;
        if (off == 0x08u) { oc->sdhi_argument = val; oc->sdhi_dirty = 1u; return 1; }
        if (off == 0x38u) { oc->sdhi_info1 &= val; oc->sdhi_dirty = 1u; return 1; }
        if (off == 0x3Cu) { oc->sdhi_info2 &= val; oc->sdhi_dirty = 1u; return 1; }
    }

    return 0;
}
