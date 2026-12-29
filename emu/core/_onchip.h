/*
 * Native C implementation of Renesas RX64M/RX71M on-chip peripherals:
 *   - SYSTEM / CGC (0x00080006..0x000803FE, 0x0008C280..0x0008C295)
 *   - ICU          (0x00087000..0x0008752F)
 *   - Timers       (CMT0..3, TPU0..5, TMR0/1, CMTW0)
 *   - GPIO         (0x0008C000..0x0008C0FF + Sub-CPU PORT6/PORTG fast path)
 *   - S12AD0/1     (0x00089000..0x0008917F)
 *   - SDHI         (0x0008AC00..0x0008ADFF fast-path status/arg/rsp)
 *   - USBa         (0x000D0400..0x000D050F fast-path status/config reads)
 */

#ifndef RX_ONCHIP_H
#define RX_ONCHIP_H

#include <stdint.h>

typedef int32_t (*RxIcuDmaFn)(uint32_t vector);
typedef void    (*RxCmtStartFn)(uint32_t ch, uint32_t running);
typedef void    (*RxSwResetFn)(void);
typedef void    (*RxGpioWriteFn)(uint32_t offset, uint32_t val, uint32_t pc);

typedef struct {
    uint16_t cmcr;
    uint16_t cmcnt;
    uint16_t cmcor;
    uint8_t  running;
    uint8_t  vector;
    uint32_t rem;
} RxCmtState;

typedef struct {
    uint8_t  tcr;
    uint8_t  tmdr;
    uint8_t  tior;
    uint8_t  tiorl;
    uint8_t  tier;
    uint8_t  tsr;
    uint8_t  running;
    uint8_t  has_cd;
    uint8_t  vec_a;
    uint8_t  vec_b;
    uint16_t tcnt;
    uint16_t tgra;
    uint16_t tgrb;
    uint16_t tgrc;
    uint16_t tgrd;
    uint32_t rem;
} RxTpuState;

typedef struct {
    uint16_t cmwstr;
    uint16_t cmwcr;
    uint16_t cmwior;
    uint8_t  active;
    uint8_t  _pad;
    uint32_t cmwcnt;
    uint32_t cmwcor;
    uint32_t cmwicr0;
    uint32_t cmwicr1;
    uint32_t cmwocr0;
    uint32_t cmwocr1;
    uint32_t rem;
} RxCmtwState;

typedef struct {
    /* Subsystem enable flags */
    uint8_t sys_enabled;
    uint8_t icu_enabled;
    uint8_t timers_enabled;
    uint8_t gpio_enabled;
    uint8_t adc_enabled;
    uint8_t sdhi_enabled;
    uint8_t usb_enabled;
    uint8_t subcpu_enabled;

    /* Dirty flags (set by C when Python mirror needs refresh) */
    uint8_t sys_dirty;
    uint8_t icu_dirty;
    uint8_t timers_dirty;
    uint8_t adc_dirty;
    uint8_t sdhi_dirty;
    uint8_t subcpu_dirty;
    uint8_t sw_reset_pending;
    uint8_t _pad0;

    /* ---- SYSTEM / CGC ---- */
    uint16_t sys_syscr0;
    uint16_t sys_syscr1;
    uint16_t sys_sbycr;
    uint16_t sys_sckcr2;
    uint16_t sys_sckcr3;
    uint16_t sys_pllcr;
    uint16_t sys_prcr;
    uint16_t _sys_pad;
    uint32_t sys_mstpcra;
    uint32_t sys_mstpcrb;
    uint32_t sys_mstpcrc;
    uint32_t sys_mstpcrd;
    uint32_t sys_sckcr;
    uint32_t sys_software_resets;
    uint8_t  sys_pllcr2;
    uint8_t  sys_mosccr;
    uint8_t  sys_sosccr;
    uint8_t  sys_lococr;
    uint8_t  sys_ilococr;
    uint8_t  sys_hococr;
    uint8_t  sys_moscwtcr;
    uint8_t  sys_mofcr;
    uint8_t  sys_hocopcr;
    uint8_t  sys_volsr;
    uint8_t  sys_rstsr2;
    uint8_t  sys_rstsr0;
    uint8_t  sys_rstsr1;
    uint8_t  sys_dpsbycr;
    uint8_t  sys_rstsr0_lp;
    uint8_t  sys_rstsr1_lp;
    uint8_t *sys_dpsier;   /* 4 bytes */
    uint8_t *sys_dpsifr;   /* 4 bytes */
    uint8_t *sys_dpsiegr;  /* 4 bytes */

    /* ---- ICU ---- */
    uint8_t *icu_ir;         /* 256 bytes */
    uint8_t *icu_ier;        /* 32 bytes */
    uint8_t *icu_ipr;        /* 256 bytes */
    uint8_t *icu_dmrsr_raw;  /* 32 bytes */
    uint8_t *icu_irqcr;      /* 16 bytes */
    uint8_t *icu_irqflte;    /* 2 bytes */
    uint8_t *icu_irqfltc;    /* 4 bytes */
    uint8_t  icu_dmrsr[8];
    uint64_t icu_ier_mask[4];
    uint64_t icu_dmrsr_mask[4];
    uint64_t icu_active_mask[4];
    uint32_t icu_route_gen;
    uint32_t _icu_pad;
    uint32_t icu_delivered[256];

    /* ---- Timers (CMT0..3, TPU0..5, TMR0/1, CMTW0) ---- */
    RxCmtState  cmt[4];
    RxTpuState  tpu[6];
    RxCmtwState cmtw;
    uint8_t    *tmr_regs;  /* 12 bytes */
    uint32_t    tmr_rem;
    uint32_t    tmr_cps;   /* CYCLES_PER_STEP */
    uint8_t     tpu_tstr;
    uint8_t     tpu_tsyr;
    uint8_t     tmr_active;
    uint8_t     deadline_valid;
    uint8_t     has_deadline;
    uint8_t     sched_deadline_valid;
    uint8_t     has_sched_deadline;
    uint8_t     _tmr_pad;
    uint32_t    sched_route_gen;
    uint32_t    _tmr_pad2;
    uint64_t    timers_last_steps;
    uint64_t    cached_deadline;
    uint64_t    cached_sched_deadline;
    uint64_t    slice_limit;

    /* ---- GPIO + Sub-CPU bit-bang fast path ---- */
    uint8_t       *gpio_pdr;
    uint8_t       *gpio_podr;
    uint8_t       *gpio_pmr;
    uint8_t       *gpio_odr;
    uint8_t       *gpio_pcr;
    uint8_t       *gpio_dscr;
    uint8_t       *gpio_ext_mask;
    uint8_t       *gpio_ext_drive;
    const uint8_t *gpio_default_pull;
    uint8_t       *gpio_od_mask;
    const uint8_t *gpio_watched_mask;

    uint8_t        subcpu_tx_active;
    uint8_t        subcpu_ack_level;
    uint8_t        subcpu_tx_bit_idx;
    uint8_t        subcpu_tx_cur_byte;
    uint8_t        subcpu_rx_active;
    uint8_t        subcpu_rx_bit_idx;
    uint8_t        subcpu_miso_level;
    uint8_t        _subcpu_pad;
    uint32_t       subcpu_rx_byte_idx;
    uint32_t       subcpu_rx_len;
    uint32_t       subcpu_tx_len;
    const uint8_t *subcpu_rx_buf;
    uint8_t        subcpu_tx_buf[256];

    /* ---- S12AD0 / S12AD1 ---- */
    uint8_t *adc_regs[2];          /* 128 bytes each */
    uint16_t adc_channels[2][21];  /* pre-merged with overrides */
    uint32_t adc_conversions;
    uint32_t adc_unit_conversions[2];

    /* ---- SDHI fast-path scalars ---- */
    uint32_t sdhi_info1;
    uint32_t sdhi_info2;
    uint32_t sdhi_argument;
    uint32_t sdhi_rsp[4];
    uint8_t  sdhi_card_present;
    uint8_t  _sdhi_pad[3];

    /* ---- USBa fast-path status/config scalars ---- */
    uint16_t usb_syscfg;
    uint16_t usb_buswait;
    uint16_t usb_dvstctr0;
    uint16_t usb_testmode;
    uint16_t usb_intenb0;
    uint16_t usb_brdyenb;
    uint16_t usb_nrdyenb;
    uint16_t usb_bempenb;
    uint16_t usb_sofcfg;
    uint16_t usb_physet;
    uint16_t usb_suspmode;
    uint16_t usb_intsts0_latched;
    uint16_t usb_brdysts;
    uint16_t usb_nrdysts;
    uint16_t usb_bempsts;
    uint16_t usb_frmnum;
    uint16_t usb_ufrmnum;
    uint16_t usb_usbaddr;
    uint16_t usb_usbreq;
    uint16_t usb_usbval;
    uint16_t usb_usbindx;
    uint16_t usb_usbleng;
    uint8_t  usb_vbus_connected;
    uint8_t  usb_dvsq;
    uint8_t  usb_ctsq;
    uint8_t  _usb_pad;

    /* ---- Callbacks to Python (rare events only) ---- */
    RxIcuDmaFn    icu_dma_cb;
    RxCmtStartFn  cmt_start_cb;
    RxSwResetFn   sw_reset_cb;
    RxGpioWriteFn gpio_write_cb;
} RxOnchipState;

/* ICU helpers */
void onchip_icu_rebuild_masks(RxOnchipState *oc);
void onchip_icu_raise_irq(RxOnchipState *oc, uint32_t vector, int32_t *reschedule_out);
int  onchip_icu_pick_pending(const RxOnchipState *oc, uint32_t cur_ipl, uint32_t *vec_out, uint32_t *prio_out);

/* Timer helpers */
void     onchip_timers_sync(RxOnchipState *oc, uint64_t now_steps, int32_t *reschedule_out);
void     onchip_timers_sync_irqs(RxOnchipState *oc, uint64_t now_steps, int32_t *reschedule_out);
uint64_t onchip_timers_next_event_steps(RxOnchipState *oc, uint64_t now_steps, int *has_out);
uint64_t onchip_timers_next_interrupt_steps(RxOnchipState *oc, uint64_t now_steps, int *has_out);

/* Unified on-chip MMIO dispatch.
 * Returns 1 if handled in C, 0 to fall back to Python io_read/io_write. */
int onchip_mmio_read(
    RxOnchipState *oc,
    uint32_t addr,
    uint32_t size,
    uint64_t now_steps,
    uint32_t *val_out,
    int32_t *reschedule_out
);

int onchip_mmio_write(
    RxOnchipState *oc,
    uint32_t addr,
    uint32_t size,
    uint32_t val,
    uint64_t now_steps,
    uint32_t cur_pc,
    int32_t *reschedule_out
);

#endif /* RX_ONCHIP_H */
