/**
 * @file bootloader-decompiled.c
 * @brief Icom ID-52E (v1.27) RX71M 原版 Bootloader 反汇编还原 C 代码
 *
 * 来源：实机转储 Dump/CODE_HI.BIN (0xFFE00000..0xFFFFFFFF)，文件偏移 0x1FE000..0x1FFFFF
 *       （与原厂 52E127.dat component1.bin 末 8 KiB 逐字节一致）。
 * 版本标识：0xFFFFFAF0..0xFFFFFAFF = "DX3867 V0.10-000"
 * 复位向量：0xFFFFFFFC = 0xFFFFE281（文件中以大端字序存储为 FF FF E2 81）。
 * 反汇编工具：uv run --locked id52 disasm --rom Dump/CODE_HI.BIN 0xFFFFE000 0xFFFFFA00
 *
 * 顶部 8 KiB（0xFFFFE000..0xFFFFFFFF）完整布局：
 *   - 0xFFFFE000..0xFFFFE20B : 256 个 INTB 中断桩（除向量 16 BUSERR 调用 0xFFFFEA17 外均为 RTE）
 *   - 0xFFFFE20C..0xFFFFE280 : FACI 硬件初始化与 FCU 固件拷贝
 *   - 0xFFFFE281..0xFFFFE3BD : Reset_Handler、时钟/PLL、RAM 标志与外设初始化
 *   - 0xFFFFE3BE..0xFFFFE863 : MPC / GPIO 初始化与热启动/升级态 GPIO 预设
 *   - 0xFFFFE864..0xFFFFE901 : RTC/GPIO 辅助、升级标记检查与 RAM 自刷写器加载
 *   - 0xFFFFE902..0xFFFFEA35 : EXTB 异常处理器（特权/访问/未定义/浮点/NMI/保留）与 BUSERR ISR
 *   - 0xFFFFEA36..0xFFFFEC26 : ICU.SLIBR/SLIAR 选择中断向量初始化（119 项）
 *   - 0xFFFFEC27..0xFFFFEEB8 : PDR 回写、Renesas r_bsp 中断控制框架（回调表/单源/组中断）
 *   - 0xFFFFEEBA..0xFFFFF38B : r_bsp 组中断 ISR（GROUPBL0/BL1/AL0/AL1，未被 INTB 引用，下文略去展开）
 *   - 0xFFFFF38C..0xFFFFF3DE : RAM 清零例程
 *   - 0xFFFFF3E0..0xFFFFF793 : RAM 自刷写器与 FACI 擦写驱动（948 B，运行时重定位至 0x0007D300）
 *   - 0xFFFFF794..0xFFFFFAEF : 空白（0xFF，860 B）
 *   - 0xFFFFFAF0..0xFFFFFAFF : 版本字符串 "DX3867 V0.10-000"
 *   - 0xFFFFFB00..0xFFFFFEFF : INTB 可变中断向量表（256 × 4 B 大端）
 *   - 0xFFFFFF00..0xFFFFFFFF : EXTB 异常向量表（0xFFFFFF50..0xFFFFFF78）与复位向量（0xFFFFFFFC）
 *
 * 本文件对启动、升级续传、RAM 自刷写器、FACI、时钟、GPIO 及 r_bsp 中断控制全部路径
 * 均按 Dump/CODE_HI.BIN 逐指令核对还原，可直接通过 C 语法检查（cc -fsyntax-only）。
 */

#include <stdint.h>

/* =========================================================================
 * RX71M CPU 控制寄存器内建函数声明（用于宿主语法检查）
 *   CR0  = PSW   (Processor Status Word)
 *   CR3  = FPSW  (Floating-Point Status Word)
 *   CR10 = ISP   (Interrupt Stack Pointer)
 *   CR12 = INTB  (Interrupt Table Register)
 *   CR13 = EXTB  (Exception Table Register)
 * ========================================================================= */
extern void     __set_psw(uint32_t val);   /* MVTC val, CR0  */
extern uint32_t __get_fpsw(void);          /* MVFC CR3, reg  */
extern void     __set_fpsw(uint32_t val);  /* MVTC val, CR3  */
extern void     __set_isp(uint32_t val);   /* MVTC val, CR10 */
extern void     __set_intb(uint32_t val);  /* MVTC val, CR12 */
extern void     __set_extb(uint32_t val);  /* MVTC val, CR13 */

/* =========================================================================
 * 内存映射与硬件寄存器（RX71M，大端模式 MDE=0xFFFFFFF8）
 * ========================================================================= */
#ifndef MMIO8
#define MMIO8(addr)   (*(volatile uint8_t  *)(uintptr_t)(addr))
#define MMIO16(addr)  (*(volatile uint16_t *)(uintptr_t)(addr))
#define MMIO32(addr)  (*(volatile uint32_t *)(uintptr_t)(addr))
#endif
#ifndef RX_PTR
#define RX_PTR(type, addr) ((type)(uintptr_t)(addr))
#endif
#ifndef RX_CALL_IRQ_CB
#define RX_CALL_IRQ_CB(fn_addr, id_ptr) (((void (*)(uint32_t *))(uintptr_t)(fn_addr))(id_ptr))
#endif

/* Renesas FIT r_bsp 空指针 / 空回调哨兵值 */
#define FIT_NO_PTR            0x10000000u

/* Flash / 启动地址 */
#define CODE_FLASH_LO_BASE    0xFFC00000u  /* 低 2 MiB：升级暂存区 */
#define CODE_FLASH_HI_BASE    0xFFE00000u  /* 高 2 MiB：主固件运行区 */
#define UPDATE_MARKER_ADDR    0xFFDFFFF0u  /* 暂存区末尾 16 B 升级触发标记 */
#define UPDATE_MARKER_BLOCK   0xFFDF8000u  /* 包含升级标记的 32 KiB 块（0xFFDF8000..0xFFDFFFFF） */
#define APP_ENTRY_ADDR        0xFFE00430u  /* 主固件入口 */
#define BOOTLOADER_BASE       0xFFFFE000u  /* 顶部 8 KiB Bootloader 起始地址 */
#define ROM_FLASHER_BASE      0xFFFFF3E0u  /* ROM 中 RAM 自刷写器源地址 */

/* RAM 自刷写器重定位区与工作变量 */
#define RAM_FLASHER_BASE      0x0007D300u
#define RAM_FLASHER_SIZE      0x000003B4u  /* 948 B (ROM 0xFFFFF3E0..0xFFFFF793) */
#define RAM_WARM_FLAG         0x0007D6B4u  /* 保存 DPSBYCR.IOKEEP (0x0008C280 bit6) */
#define RAM_BSP_CB_TABLE      0x0007D6B8u  /* r_bsp 中断回调表（0x55 项 × 4 B） */
#define RAM_STATUS_STRUCT     0x00000404u  /* 6 B: +5 (0x00000409) 为主动升级使能标志 */
#define RAM_BLK_COUNTER       0x0000040Au  /* 16-bit 块进度计数器（兼驱动 PF5 绿灯闪烁） */
#define RAM_RESULT_BUF        0x0000040Cu  /* 0xE4 B: [0x40C]=u32 错误码, [0x410]=u8 状态码 */

/* 系统与时钟寄存器（SYSTEM） */
#define REG_SCKCR             0x00080020u  /* 系统时钟控制寄存器 */
#define REG_SCKCR2            0x00080024u  /* 系统时钟控制寄存器 2 */
#define REG_SCKCR3            0x00080026u  /* 系统时钟控制寄存器 3 */
#define REG_PLLCR             0x00080028u  /* PLL 控制寄存器 */
#define REG_PLLCR2            0x0008002Au  /* PLL 控制寄存器 2 */
#define REG_MOSCCR            0x00080032u  /* 主时钟振荡器控制寄存器 */
#define REG_SOSCCR            0x00080033u  /* 副时钟振荡器控制寄存器 */
#define REG_LOCOCR            0x00080034u  /* 低速片内振荡器控制寄存器 */
#define REG_HOCOCR            0x00080036u  /* 高速片内振荡器控制寄存器 */
#define REG_OSCOVFSR          0x0008003Cu  /* 振荡稳定标志寄存器 (bit0=MOOVF, bit2=PLOVF) */
#define REG_MOSCWTCR          0x000800A2u  /* 主时钟振荡器等待控制寄存器 */
#define REG_SWRR              0x000800C2u  /* 软件复位寄存器（写 0xA501 触发复位） */
#define REG_PRCR              0x000803FEu  /* 保护寄存器（0xA50B 解锁 / 0xA500 上锁 / |=0xA502 解锁复位） */
#define REG_MEMWAIT           0x00086610u  /* 存储器等待周期设置寄存器（240 MHz 需置 1） */
#define REG_DPSBYCR           0x0008C280u  /* 深度软件待机控制寄存器（bit6=IOKEEP） */
#define REG_MOFCR             0x0008C293u  /* 主时钟振荡器强制振荡控制寄存器 */
#define REG_HOCOPCR           0x0008C294u  /* 高速片内振荡器电源控制寄存器 */
#define REG_FWEPROR           0x0008C296u  /* Flash P/E 保护寄存器（1=允许编程/擦除） */

/* 总线错误 / ICU / RTC 寄存器 */
#define REG_BSC_BERCLR        0x00081300u  /* 总线错误状态清除寄存器 */
#define REG_BSC_BEREN         0x00081304u  /* 总线错误使能寄存器 (bit0=IGAEN, bit1=TOEN) */
#define REG_ICU_IR16          0x00087010u  /* BUSERR 中断请求标志 */
#define REG_ICU_IER02         0x00087202u  /* BUSERR 中断使能 (bit0=IEN0) */
#define REG_ICU_IPR000        0x00087300u  /* BUSERR 中断优先级 */
#define REG_ICU_NMISR         0x00087580u  /* NMI 状态寄存器 */
#define REG_ICU_NMIER         0x00087581u  /* NMI 使能寄存器 */
#define REG_ICU_NMICLR        0x00087582u  /* NMI 状态清除寄存器 */
#define REG_ICU_SLIBR_BASE    0x00087780u  /* 选择中断 B 源选择寄存器基址 (SLIBXR128..) */
#define REG_RTC_RCR3          0x0008C426u  /* RTC 控制寄存器 3 (bit0=RTCEN) */
#define REG_RTC_RCR4          0x0008C428u  /* RTC 控制寄存器 4 (bit0=RCKSEL) */

/* GPIO 端口寄存器 */
#define REG_PORT0_PDR         0x0008C000u
#define REG_PORT5_PDR         0x0008C005u
#define REG_PORTF_PDR         0x0008C00Fu
#define REG_PORT0_PODR        0x0008C020u
#define REG_PORT6_PODR        0x0008C026u
#define REG_PORT7_PODR        0x0008C027u
#define REG_PORTF_PODR        0x0008C02Fu  /* bit5 = 绿灯 */
#define REG_PORTG_PODR        0x0008C030u
#define REG_MPC_BASE          0x0008C100u
#define REG_MPC_PWPR          0x0008C11Fu  /* bit7=B0WI, bit6=PFSWE */

/* FACI / FCU 寄存器 */
#define FACI_CMD              0x007E0000u  /* FACI 命令写入区 (B/W) */
#define FCU_RAM_DST           0x007F8000u  /* FCU RAM 目的地址 (4 KiB) */
#define FCU_FIRMWARE_SRC      0xFEFFF000u  /* 片内 FCU 固件源地址 (4 KiB) */
#define REG_FASTAT            0x007FE010u  /* bit7=ROMAE, bit4=CMDLK, bit3=DFLAE */
#define REG_FSADDR            0x007FE030u  /* Flash 起始地址寄存器 (+32) */
#define REG_FCURAME           0x007FE054u  /* FCU RAM 使能寄存器: 0xC403=允许写, 0xC400=关闭 */
#define REG_FSTATR_B2         0x007FE082u  /* FSTATR[15:8] (大端字节2): b7=FRDY, b5=ERSERR, b4=PRGERR, b2=DBFULL */
#define REG_FENTRYR           0x007FE084u  /* P/E 模式进入寄存器: 0xAA01=Code P/E, 0xAA00=Read */
#define REG_FPROTR            0x007FE088u  /* 写保护寄存器: 0x5501=解除锁位保护 */
#define REG_FPESTAT           0x007FE0C0u  /* P/E 状态寄存器 (+176): PEERRST 错误分类 */
#define REG_FCPSR             0x007FE0E0u  /* 处理切换寄存器 (+208): 写 1 选擦除挂起优先 */
#define REG_FPCKAR            0x007FE0E4u  /* 时钟通知寄存器: 0x1E3C = 键 0x1E + 60 MHz FCLK */

/* 外部跳转目标（主固件入口） */
extern void app_entry(void);                                   /* 0xFFE00430: 主固件入口 */

/*
 * RAM 重定位入口映射（均对应第 4 节 ROM 0xFFFFF3E0..0xFFFFF793 拷贝到 0x0007D300 后的实例）：
 *   ram_flasher_resume_D348 -> 0x0007D348 = ROM 0xFFFFF428 (ram_flasher_resume)
 *   ram_rf_memcpy_u32_D3A2  -> 0x0007D3A2 = ROM 0xFFFFF482 (rf_memcpy_u32)
 *   ram_rf_faci_enter_pe    -> 0x0007D603 = ROM 0xFFFFF6E3 (rf_faci_enter_pe)
 *   ram_rf_faci_exit_pe     -> 0x0007D61C = ROM 0xFFFFF6FC (rf_faci_exit_pe)
 *   ram_rf_faci_forced_stop -> 0x0007D682 = ROM 0xFFFFF762 (rf_faci_forced_stop)
 */
extern void     ram_flasher_resume_D348(void);
extern void     ram_rf_memcpy_u32_D3A2(void *dst, const void *src, uint32_t len);
extern uint32_t ram_rf_faci_enter_pe(void);
extern uint32_t ram_rf_faci_exit_pe(void);
extern uint32_t ram_rf_faci_forced_stop(void);

/* 内部前向声明 */
static void     bl_clock_init(void);                           /* 0xFFFFE2F3 */
static void     bl_osc_pll_setup(void);                        /* 0xFFFFE31D */
static void     bl_misc_gpio_init(void);                       /* 0xFFFFE3B4 */
static void     bl_init_ports_mpc(void);                       /* 0xFFFFE3BE */
static void     bl_preset_gpio_warm_or_upd(void);              /* 0xFFFFE76F */
static void     bl_check_update_marker(void);                  /* 0xFFFFE89F */
static void     bl_copy_flasher_to_ram(void);                  /* 0xFFFFE8EE */
static uint32_t bl_faci_hw_init(void);                         /* 0xFFFFE20C */
static uint32_t bl_fcu_firmware_copy(void);                    /* 0xFFFFE234 */
static void     bl_ram_zero_init(void);                        /* 0xFFFFF39E */
static void     bl_ram_zero_7D9E0(void);                       /* 0xFFFFF38C */
static void     bsp_interrupt_open(void);                      /* 0xFFFFECAB */
static void     bsp_int_vect_init(void);                       /* 0xFFFFEA36 */
static void     bl_init_port_regs_EC27(void);                  /* 0xFFFFEC27 */
static uint32_t bsp_interrupt_control(uint32_t id, uint32_t cmd, uint32_t *arg); /* 0xFFFFECC5 */
static uint32_t bsp_interrupt_enable_disable(uint32_t id, uint8_t en);           /* 0xFFFFED1C */
static uint32_t bsp_gr_int_enable_disable(uint32_t id, uint8_t en, uint32_t prio); /* 0xFFFFED88 */

/* RAM 自刷写器内函数前向声明 */
static uint8_t  rf_memcmp_u16(const uint8_t *a, const uint8_t *b, uint16_t len); /* 0xFFFFF463 */
static uint8_t  rf_copy_and_verify_all(void);                  /* 0xFFFFF493 */
static uint32_t rf_erase_block_checked(uint32_t addr);         /* 0xFFFFF522 */
static uint32_t rf_program_block_checked(uint32_t src, uint32_t dst, uint16_t len); /* 0xFFFFF557 */
static uint32_t rf_faci_erase_cmd(uint32_t addr);              /* 0xFFFFF5B0 */
static uint32_t rf_faci_program_cmd(const uint32_t *src_p, const uint32_t *dst_p, const uint16_t *len_p); /* 0xFFFFF61D */
static uint32_t rf_faci_enter_pe(void);                        /* 0xFFFFF6E3 */
static uint32_t rf_faci_exit_pe(void);                         /* 0xFFFFF6FC */
static uint32_t rf_faci_clear_error(void);                     /* 0xFFFFF741 */
static uint32_t rf_faci_forced_stop(void);                     /* 0xFFFFF762 */

/* =========================================================================
 * 1. 复位入口（ROM 0xFFFFE281..0xFFFFE2F2）
 * ========================================================================= */
void Reset_Handler(void)
{
    /* 初始化 CPU 控制寄存器（CR10=ISP, CR12=INTB, CR13=EXTB, CR3=FPSW） */
    __set_isp(0x00000404u);                                    /* 0xFFFFE281: MVTC #0x404, CR10 */
    __set_intb(0xFFFFFB00u);                                   /* 0xFFFFE28E: MVTC R14, CR12 */
    __set_extb(0xFFFFFF00u);                                   /* 0xFFFFE297: MVTC R14, CR13 */
    __set_fpsw(0x00000100u);                                   /* 0xFFFFE29E: MVTC R14, CR3 (DN=1) */

    bl_init_ports_mpc();                                       /* 0xFFFFE3BE */

    /* 读取 DPSBYCR.IOKEEP (0x0008C280 bit6) 存至 RAM 0x0007D6B4，非零则预设热启动 GPIO */
    uint8_t iokeep = (MMIO8(REG_DPSBYCR) >> 6) & 1u;
    MMIO8(RAM_WARM_FLAG) = iokeep;                             /* 0xFFFFE3AB */
    if (MMIO8(RAM_WARM_FLAG) != 0u) {                          /* 0xFFFFE3A2 */
        bl_preset_gpio_warm_or_upd();                          /* 0xFFFFE864 -> 0xFFFFE76F */
    }

    bl_clock_init();                                           /* 0xFFFFE2F3 */
    bl_ram_zero_init();                                        /* 0xFFFFF39E */
    bsp_interrupt_open();                                      /* 0xFFFFECAB (尾调 0xFFFFEA36) */
    bl_ram_zero_7D9E0();                                       /* 0xFFFFF38C */
    bl_misc_gpio_init();                                       /* 0xFFFFE3B4 */

    __set_psw(0x00010000u);                                    /* 0xFFFFE2D8: MVTC #0x10000, CR0 (PSW.I=1) */
    (void)bsp_interrupt_control(0x0Bu, 0x02u, (uint32_t *)FIT_NO_PTR); /* 关闭 BUSERR 中断 */

    /* >>> 防刷死方案主挂载点：0xFFFFE2E9 (BSR.A 0xFFFFE89F) <<< */
    bl_check_update_marker();                                  /* 0xFFFFE89F */

    app_entry();                                               /* 0xFFE00430 */
    for (;;) {                                                 /* 0xFFFFE2F1: BRA.B 0xFFFFE2F1 */
        /* unreachable unless app_entry returns */
    }
}

/* =========================================================================
 * 2. 时钟、RAM 与基础外设初始化辅助函数
 * ========================================================================= */
/* ROM 0xFFFFE2F3 */
static void bl_clock_init(void)
{
    MMIO16(REG_PRCR)   = 0xA50Bu;                              /* 解锁时钟/低功耗寄存器 */
    bl_osc_pll_setup();                                        /* 0xFFFFE31D */
    MMIO32(REG_SCKCR)  = 0x20C32233u;
    MMIO16(REG_SCKCR2) = 0x0041u;
    MMIO16(REG_SCKCR3) = 0x0400u;                              /* 切换系统时钟至 PLL */
    MMIO8(REG_LOCOCR)  = 0x01u;                                /* 停止 LOCO */
    MMIO16(REG_PRCR)   = 0xA500u;                              /* 重新上锁 */
}

/* ROM 0xFFFFE31D */
static void bl_osc_pll_setup(void)
{
    MMIO8(REG_MOFCR)      &= (uint8_t)~(1u << 0);              /* MOFCR.MOFXIN = 0 */
    MMIO8(REG_PORT0_PODR) |= (1u << 2);                        /* P02 = 1 */
    MMIO8(REG_PORT7_PODR) |= (1u << 1);                        /* P71 = 1 */
    MMIO8(REG_DPSBYCR)    &= (uint8_t)~(1u << 6);              /* 清除 DPSBYCR.IOKEEP，释放引脚保持 */
    MMIO8(REG_MOFCR)      |= (1u << 6);                        /* MOFCR.MOSEL = 1 (外部时钟输入) */
    MMIO8(REG_HOCOCR)      = 0x01u;                            /* 停止 HOCO */
    MMIO8(REG_HOCOPCR)     = 0x01u;                            /* 关闭 HOCO 电源 */
    MMIO8(REG_MOFCR)      &= 0xCFu;                            /* 清除 MOFCR.MODRV2[1:0] */
    MMIO8(REG_MOSCWTCR)    = 0x29u;                            /* 主时钟稳定等待周期 */
    MMIO8(REG_MOSCCR)      = 0x00u;                            /* 启动主时钟振荡器 */
    (void)MMIO8(REG_MOSCCR);                                   /* 读回确保写完成 */
    while ((MMIO8(REG_OSCOVFSR) & 0x01u) == 0u) { }            /* 等待 MOOVF 置位 */

    MMIO8(REG_SOSCCR)      = 0x01u;                            /* 停止副时钟振荡器 */
    (void)MMIO8(REG_SOSCCR);                                   /* 读回确保写完成 */

    /* 配置 PLLCR (0x00080028): PLIDIV=0 (/1), PLLSRCSEL=0 (主时钟), STC=0x13 (×10) */
    uint16_t pllcr = MMIO16(REG_PLLCR);
    pllcr &= 0xFFFCu;
    MMIO16(REG_PLLCR) = pllcr;
    pllcr = MMIO16(REG_PLLCR);
    pllcr &= 0xFFEFu;
    MMIO16(REG_PLLCR) = pllcr;
    pllcr = MMIO16(REG_PLLCR);
    pllcr = (uint16_t)((pllcr | 0x1300u) & 0xD3FFu);
    MMIO16(REG_PLLCR) = pllcr;

    MMIO8(REG_PLLCR2) = 0x00u;                                 /* 启动 PLL */
    while ((MMIO8(REG_OSCOVFSR) & 0x04u) == 0u) { }            /* 等待 PLOVF 锁定 */

    MMIO32(REG_MEMWAIT) = 1u;                                  /* 启用 1 周期存储器等待（240 MHz） */
    (void)MMIO32(REG_MEMWAIT);                                 /* 读回确保生效 */
}

/* ROM 0xFFFFF39E（实际由 4 条 SSTR.B 实现） */
static void bl_ram_zero_init(void)
{
    for (uint32_t i = 0; i < 0x06u; i++)  MMIO8(0x00000404u + i) = 0u;
    for (uint32_t i = 0; i < 0xE4u; i++)  MMIO8(0x0000040Cu + i) = 0u;
    for (uint32_t i = 0; i < 0x328u; i++) MMIO8(0x0007D6B8u + i) = 0u;
    for (uint32_t i = 0; i < 0x08u; i++)  MMIO8(0x0007D9E0u + i) = 0u;
}

/* ROM 0xFFFFECAB -> 尾调 0xFFFFEA36（Renesas r_bsp bsp_interrupt_open） */
static void bsp_interrupt_open(void)
{
    for (uint32_t i = 0; i < 0x55u; i++) {
        MMIO32(RAM_BSP_CB_TABLE + i * 4u) = FIT_NO_PTR;        /* 0x10000000 */
    }
    bsp_int_vect_init();                                       /* 0xFFFFECC1: BRA.A 0xFFFFEA36 */
}

/* ROM 0xFFFFF38C */
static void bl_ram_zero_7D9E0(void)
{
    for (uint32_t i = 0; i < 4u; i++) {
        MMIO16(0x0007D9E0u + i * 2u) = 0u;
    }
}

/* ROM 0xFFFFE3B4 -> E867 (空返回) + E868 + 尾调 EC27 */
static void bl_misc_gpio_init(void)
{
    MMIO8(REG_RTC_RCR4) &= (uint8_t)~1u;                       /* RCKSEL = 0 */
    MMIO8(REG_RTC_RCR3) &= (uint8_t)~1u;                       /* RTCEN = 0 */
    bl_init_port_regs_EC27();
}

/* =========================================================================
 * 3. 升级标记检查、FACI 初始化与 RAM 自刷写器加载（ROM 0xFFFFE20C..0xFFFFE280, 0xFFFFE873..0xFFFFE901）
 * ========================================================================= */
/* ROM 0xFFFFE873（逐字节比对，相同返回 0，不同返回 1） */
static uint8_t bl_memcmp(const uint8_t *a, const uint8_t *b, uint32_t len)
{
    for (uint32_t i = 0; i < len; i++) {
        if (a[i] != b[i]) {
            return 1u;
        }
    }
    return 0u;
}

/* ROM 0xFFFFE88E */
static void bl_memcpy(uint8_t *dst, const uint8_t *src, uint32_t len)
{
    for (uint32_t i = 0; i < len; i++) {
        dst[i] = src[i];
    }
}

/* ROM 0xFFFFE8EE */
static void bl_copy_flasher_to_ram(void)
{
    bl_memcpy(RX_PTR(uint8_t *, RAM_FLASHER_BASE),
              RX_PTR(const uint8_t *, ROM_FLASHER_BASE),
              RAM_FLASHER_SIZE);                               /* 0x3B4 = 948 B */
}

/* ROM 0xFFFFE234（拷贝 4 KiB 片内 FCU 固件至 FCU RAM） */
static uint32_t bl_fcu_firmware_copy(void)
{
    if (MMIO16(REG_FENTRYR) != 0u) {
        MMIO16(REG_FENTRYR) = 0xAA00u;                         /* 退出 P/E 模式 */
        for (int tries = 4; MMIO16(REG_FENTRYR) != 0u; tries--) {
            if (tries <= 0) {
                return 0x0Fu;                                  /* 超时 */
            }
        }
    }
    MMIO16(REG_FCURAME) = 0xC403u;                             /* FCRME=1, FRAMTRAN=1 */
    ram_rf_memcpy_u32_D3A2(RX_PTR(void *, FCU_RAM_DST),
                           RX_PTR(const void *, FCU_FIRMWARE_SRC),
                           0x1000u);
    MMIO16(REG_FCURAME) = 0xC400u;                             /* 禁止写入 FCU RAM */
    return 0u;
}

/* ROM 0xFFFFE20C（初始化 FACI 硬件与 FCU 序列器） */
static uint32_t bl_faci_hw_init(void)
{
    MMIO8(REG_FWEPROR) = 1u;                                   /* 允许 Flash P/E */
    MMIO16(REG_FPCKAR) = 0x1E3Cu;                              /* 通知 FCLK = 60 MHz */
    (void)bl_fcu_firmware_copy();
    uint32_t rc = ram_rf_faci_enter_pe();                      /* 0x0007D603 = ROM 0xFFFFF6E3 */
    if (rc != 0u) {
        return rc;
    }
    rc = ram_rf_faci_forced_stop();                            /* 0x0007D682 = ROM 0xFFFFF762 */
    if (rc != 0u) {
        return rc;
    }
    return ram_rf_faci_exit_pe();                              /* 0x0007D61C = ROM 0xFFFFF6FC (BRA.A) */
}

/* ROM 0xFFFFE89F */
static void bl_check_update_marker(void)
{
    uint8_t all_ff[16];
    for (int i = 0; i < 16; i++) {
        all_ff[i] = 0xFFu;
    }

    if (bl_memcmp(RX_PTR(const uint8_t *, UPDATE_MARKER_ADDR), all_ff, 16u) == 0u) {
        /* 0xFFDFFFF0..0xFFDFFFFF 全为 0xFF -> 无待续传升级，正常启动主固件 */
        return;
    }

    /* 存在未完成升级 -> 配置引脚并点亮指示灯，加载 RAM 刷写器，初始化 FACI 后执行续传 */
    bl_preset_gpio_warm_or_upd();                              /* 0xFFFFE864 -> 0xFFFFE76F */
    MMIO8(REG_PORT6_PODR) |= (1u << 0);
    MMIO8(REG_PORTG_PODR) |= (1u << 3);
    MMIO8(REG_PORTF_PDR)  |= (1u << 5);
    MMIO8(REG_PORTG_PODR) |= (1u << 7);

    bl_copy_flasher_to_ram();                                  /* ROM FFFFF3E0 -> RAM 7D300 */
    (void)bl_faci_hw_init();                                   /* 0xFFFFE20C */
    ram_flasher_resume_D348();                                 /* RAM 0x7D348 = ROM 0xFFFFF428 */
}

/* =========================================================================
 * 4. RAM 自刷写器（ROM 0xFFFFF3E0..0xFFFFF793，运行时位于 RAM 0x0007D300..0x0007D6B3）
 * ========================================================================= */
/* ROM 0xFFFFF3E0 -> RAM 0x0007D300（主固件主动发起升级的入口） */
void ram_flasher_start(void)
{
    if (MMIO8(RAM_STATUS_STRUCT + 5u) != 0u) {                 /* [0x00000409] != 0 */
        uint8_t rc = rf_copy_and_verify_all();                 /* 0xFFFFF493 */
        MMIO8(RAM_RESULT_BUF + 4u) = rc;                       /* [0x00000410] = rc */
        if (rc != 1u) {
            MMIO32(RAM_RESULT_BUF) = 0x0Bu;                    /* [0x0000040C] = 0xB */
        }
    }
    MMIO8(REG_PORTF_PODR) &= (uint8_t)~(1u << 5);              /* 灭绿灯 */
    MMIO8(REG_PORT0_PODR) &= (uint8_t)~(1u << 7);              /* P07 = 0 */
    MMIO8(REG_PORT0_PDR)  |= (1u << 7);                        /* P07 设为输出 */
    /* 软件复位：PRCR |= 0xA502; SWRR = 0xA501 */
    MMIO16(REG_PRCR) |= 0xA502u;
    MMIO16(REG_SWRR)  = 0xA501u;
    for (;;) { }
}

/* ROM 0xFFFFF428 -> RAM 0x0007D348（Bootloader 掉电续传入口） */
void ram_flasher_resume(void)
{
    MMIO16(RAM_BLK_COUNTER) = 0u;                              /* [0x0000040A] = 0 */
    MMIO8(REG_PORTF_PODR)  &= (uint8_t)~(1u << 5);             /* 灭绿灯 */

    uint8_t rc = rf_copy_and_verify_all();                     /* 0xFFFFF493 */
    MMIO8(RAM_RESULT_BUF + 4u) = rc;                           /* [0x00000410] = rc */
    if (rc != 1u) {
        MMIO32(RAM_RESULT_BUF) = 0x0Bu;                        /* [0x0000040C] = 0xB */
    }
    /* 软件复位 */
    MMIO16(REG_PRCR) |= 0xA502u;
    MMIO16(REG_SWRR)  = 0xA501u;
    for (;;) { }
}

/* ROM 0xFFFFF463（逐字节比对，相同返回 0，不同返回 1） */
static uint8_t rf_memcmp_u16(const uint8_t *a, const uint8_t *b, uint16_t len)
{
    for (uint16_t i = 0; i < len; i++) {
        if (a[i] != b[i]) {
            return 1u;
        }
    }
    return 0u;
}

/* ROM 0xFFFFF482 -> RAM 0x0007D3A2（按字节拷贝） */
void rf_memcpy_u32(uint8_t *dst, const uint8_t *src, uint32_t len)
{
    for (uint32_t i = 0; i < len; i++) {
        dst[i] = src[i];
    }
}

/* ROM 0xFFFFF493（核心搬运与擦写循环）
 * 返回值：1=全部成功，0xFB=擦除失败，0xFA=编程失败
 */
static uint8_t rf_copy_and_verify_all(void)
{
    uint16_t blk_size = 0x8000u;                               /* 默认 32 KiB */
    uint32_t src = CODE_FLASH_LO_BASE;                         /* R7 = 0xFFC00000 */
    uint32_t dst = CODE_FLASH_HI_BASE;                         /* R8 = 0xFFE00000 */
    uint8_t  status = 1u;

    do {
        /* 块计数递增，并把 bit0 映射到 PF5（绿灯闪烁） */
        uint16_t cnt = (uint16_t)(MMIO16(RAM_BLK_COUNTER) + 1u);
        MMIO16(RAM_BLK_COUNTER) = cnt;
        MMIO8(REG_PORTF_PODR) = (uint8_t)((MMIO8(REG_PORTF_PODR) & 0xDFu) | ((cnt << 5) & 0x20u));

        /* 到达顶部 64 KiB (0xFFFF0000) 后切换为 8 KiB 块（0xFFFFF4C7: CMP #0xFFFF0000, R8; STZ #0x2000, R6） */
        if (dst == 0xFFFF0000u) {
            blk_size = 0x2000u;
        }

        /* 仅在内容存在差异时执行擦除与写入 */
        if (rf_memcmp_u16(RX_PTR(const uint8_t *, dst),
                          RX_PTR(const uint8_t *, src),
                          blk_size) != 0u) {
            if (rf_erase_block_checked(dst) != 0u) {
                status = 0xFBu;                                /* 擦除失败 */
                break;
            }
            if (rf_program_block_checked(src, dst, blk_size) != 0u) {
                status = 0xFAu;                                /* 编程失败，跳过清除标记 */
                goto out;
            }
        }

        src += blk_size;
        dst += blk_size;
        /* >>> 注意：原版 0xFFFFF4F8 为 CMP #0xFFE00000, R8; BGEU.B 0xFFFFF4B2 <<<
         * 当 dst 从 0xFFFFE000 + 0x2000 回绕为 0x00000000 时 (< 0xFFE00000) 才退出！
         * 若要锁定 0xFFFF0000..0xFFFFFFFF，须同时改为：
         *     while (dst < 0xFFFF0000u);   (即 CMP #0xFFFF0000, R8; BLTU.B)
         */
    } while (dst >= CODE_FLASH_HI_BASE);

    if (status == 1u) {
        /* 擦除包含 0xFFDFFFF0 升级标记的 32 KiB 块（0xFFDF8000..0xFFDFFFFF） */
        if (rf_erase_block_checked(UPDATE_MARKER_BLOCK) != 0u) {
            status = 0xFBu;
        }
    }
out:
    return status;
}

/* ROM 0xFFFFF522 */
static uint32_t rf_erase_block_checked(uint32_t addr)
{
    /* >>> 防刷死擦除保护点 0xFFFFF529 <<<
     * (addr + 0x400000) 将 0xFFC00000 映射为 0x00000000，0xFFFFE000 映射为 0x003FE000。
     * 原版允许擦到 0xFFFFE000；若要保护 0xFFFF0000..0xFFFFFFFF，须收紧至 0x3E8000 或 0x3EFFFF。
     */
    if ((uint32_t)(addr + 0x400000u) > 0x003FE000u) {
        return 0x0Bu;
    }

    uint32_t rc = rf_faci_enter_pe();
    if (rc != 0u) {
        return rc;
    }
    rc = rf_faci_erase_cmd(addr);
    if (rc == 0u) {
        rc = rf_faci_exit_pe();
    }
    if (rc != 0u) {
        (void)rf_faci_clear_error();
    }
    return rc;
}

/* ROM 0xFFFFF557 */
static uint32_t rf_program_block_checked(uint32_t src, uint32_t dst, uint16_t len)
{
    if (dst < CODE_FLASH_LO_BASE || (dst & 0xFFu) != 0u) {
        return 0x0Bu;
    }
    if ((len & 0xFFu) != 0u) {
        return 0x0Au;
    }
    if ((uint32_t)(dst + len - 1u) < 0xFFBFFFFFu) {            /* 检测 32 位回绕溢出 */
        return 0x0Au;
    }

    uint32_t rc = rf_faci_enter_pe();
    if (rc != 0u) {
        return rc;
    }
    rc = rf_faci_program_cmd(&src, &dst, &len);
    if (rc == 0u) {
        rc = rf_faci_exit_pe();
    }
    if (rc != 0u) {
        (void)rf_faci_clear_error();
    }
    return rc;
}

/* 辅助：CMDLK=1 时根据 FPESTAT 与 FSTATR 分类 FACI 错误码（内联于 FFFFF5F0 与 FFFFF69D） */
static uint32_t rf_faci_classify_error(void)
{
    if ((MMIO16(REG_FPESTAT) & 0x01u) != 0u &&
        (MMIO8(REG_FSTATR_B2) & 0x30u) != 0u) {                /* ERSERR | PRGERR */
        return 5u;
    }
    if ((MMIO16(REG_FPESTAT) & 0x02u) == 0u) {
        return 4u;
    }
    if ((MMIO8(REG_FSTATR_B2) & 0x10u) != 0u) {                /* PRGERR */
        return 3u;
    }
    return ((MMIO8(REG_FSTATR_B2) & 0x20u) != 0u) ? 3u : 4u;   /* ERSERR */
}

/* ROM 0xFFFFF5B0（FACI 块擦除命令 0x20 / 0xD0） */
static uint32_t rf_faci_erase_cmd(uint32_t addr)
{
    /* 32 KiB 块与 8 KiB 块的超时上限（原版以 <= 0xFFFF0000 划分） */
    uint32_t timeout = (addr <= 0xFFFF0000u) ? 0x06DDD000u : 0x01B77400u;
    timeout += 1u;

    MMIO16(REG_FCPSR)  = 1u;                                   /* ESUSPMD = 1 */
    MMIO32(REG_FSADDR) = addr;
    MMIO8(FACI_CMD)    = 0x20u;                                /* Block Erase */
    MMIO8(FACI_CMD)    = 0xD0u;                                /* Confirm */

    while ((MMIO8(REG_FSTATR_B2) & 0x80u) == 0u) {             /* 等待 FRDY == 1 */
        if (--timeout == 0u) {
            (void)rf_faci_forced_stop();
            return 0x0Fu;                                      /* 超时 */
        }
    }
    if ((MMIO8(REG_FASTAT) & 0x10u) == 0u) {                   /* CMDLK == 0 */
        return 0u;
    }
    return rf_faci_classify_error();
}

/* ROM 0xFFFFF61D（FACI 256 字节分页写入命令 0xE8 / 0x80 / 0xD0） */
static uint32_t rf_faci_program_cmd(const uint32_t *src_p,
                                    const uint32_t *dst_p,
                                    const uint16_t *len_p)
{
    uint32_t src = *src_p;
    uint32_t dst = *dst_p;
    uint32_t words_left = (uint32_t)(*len_p >> 1);             /* 16-bit halfword 数 */

    while (words_left != 0u) {
        uint32_t chunk_bytes = 0u;
        uint32_t db_wait = 0x21Cu;                             /* 整页共享的 DBFULL 等待预算 */

        MMIO32(REG_FSADDR) = dst;
        MMIO8(FACI_CMD)    = 0xE8u;                            /* Program */
        MMIO8(FACI_CMD)    = 0x80u;                            /* 128 halfwords = 256 B */

        do {
            MMIO16(FACI_CMD) = MMIO16(src + chunk_bytes);
            while ((MMIO8(REG_FSTATR_B2) & 0x04u) != 0u) {     /* 等待 DBFULL == 0 */
                if (db_wait-- == 0u) {
                    uint32_t stop_rc = rf_faci_forced_stop();
                    src += chunk_bytes;
                    dst += chunk_bytes;
                    return (stop_rc != 0u) ? stop_rc : 0x0Fu;  /* 0xFFFFF663: 非零透传 stop_rc，否则 0xF */
                }
            }
            words_left--;
            chunk_bytes += 2u;
        } while (chunk_bytes <= 0xFFu);

        src += chunk_bytes;
        dst += chunk_bytes;
        MMIO8(FACI_CMD) = 0xD0u;                               /* Confirm */

        uint32_t wait = 0x0015F900u;
        while ((MMIO8(REG_FSTATR_B2) & 0x80u) == 0u) {         /* 等待 FRDY == 1 */
            if (wait-- == 0u) {
                (void)rf_faci_forced_stop();
                return 0x0Fu;
            }
        }
        if ((MMIO8(REG_FASTAT) & 0x10u) != 0u) {               /* CMDLK == 1 */
            return rf_faci_classify_error();
        }
    }
    return 0u;
}

/* ROM 0xFFFFF6E3 -> RAM 0x0007D603 */
static uint32_t rf_faci_enter_pe(void)
{
    MMIO16(REG_FENTRYR) = 0xAA01u;                             /* 进入 Code Flash P/E 模式 */
    if (MMIO16(REG_FENTRYR) != 1u) {
        return 3u;
    }
    MMIO16(REG_FPROTR) = 0x5501u;                              /* 解除锁位写保护 */
    return 0u;
}

/* ROM 0xFFFFF6FC -> RAM 0x0007D61C */
static uint32_t rf_faci_exit_pe(void)
{
    uint32_t wait = 0x2580u;
    while ((MMIO8(REG_FSTATR_B2) & 0x80u) == 0u) {             /* 等待 FRDY == 1 */
        if (wait-- == 0u) {
            return 0x0Fu;
        }
    }
    uint32_t err = 0u;
    if ((MMIO8(REG_FASTAT) & 0x10u) != 0u) {                   /* CMDLK == 1 */
        MMIO8(FACI_CMD) = 0x50u;                               /* Status Clear */
        err = 4u;
    }
    MMIO16(REG_FENTRYR) = 0xAA00u;                             /* 退出 P/E 模式 */
    uint32_t rc = (MMIO16(REG_FENTRYR) != 0u) ? 3u : 0u;
    if (err == 4u) {                                           /* 0xFFFFF73A: CMDLK 错误码 4 优先于 3 */
        rc = 4u;
    }
    return rc;
}

/* ROM 0xFFFFF741 */
static uint32_t rf_faci_clear_error(void)
{
    (void)rf_faci_forced_stop();
    if ((MMIO8(REG_FASTAT) & 0x80u) != 0u) MMIO8(REG_FASTAT) &= (uint8_t)~0x80u; /* ROMAE */
    if ((MMIO8(REG_FASTAT) & 0x08u) != 0u) MMIO8(REG_FASTAT) &= (uint8_t)~0x08u; /* DFLAE */
    (void)rf_faci_forced_stop();
    MMIO16(REG_FENTRYR) = 0xAA00u;
    return 0u;
}

/* ROM 0xFFFFF762 -> RAM 0x0007D682 */
static uint32_t rf_faci_forced_stop(void)
{
    MMIO8(FACI_CMD) = 0xB3u;                                   /* Forced Stop */
    uint32_t wait = 0x2580u;
    while ((MMIO8(REG_FSTATR_B2) & 0x80u) == 0u) {             /* 等待 FRDY == 1 */
        if (wait-- == 0u) {
            return 0x0Fu;
        }
    }
    return ((MMIO8(REG_FASTAT) & 0x10u) != 0u) ? 4u : 0u;
}

/* =========================================================================
 * 5. MPC / GPIO 初始化（ROM 0xFFFFE3BE..0xFFFFE861, 0xFFFFEC27..0xFFFFECAA）
 * ========================================================================= */
/* ROM 0xFFFFE3BE..0xFFFFE76C：全量 MPC/PFS/PODR/PDR/ODR/DSCR/PCR/PMR 初始化 */
static void bl_init_ports_mpc(void)
{
    static const uint8_t pfs_zero_offsets[] = {
        0x40u, 0x41u, 0x42u, 0x43u, 0x45u, 0x47u, 0x48u,
        0x4Au, 0x4Bu, 0x4Cu, 0x4Du, 0x4Eu, 0x4Fu, 0x50u, 0x51u, 0x52u, 0x53u,
        0x54u, 0x55u, 0x56u, 0x57u, 0x58u, 0x59u, 0x5Au, 0x5Bu, 0x5Cu,
        0x60u, 0x61u, 0x62u, 0x63u, 0x64u, 0x65u, 0x66u, 0x67u, 0x68u, 0x69u, 0x6Au,
        0x70u, 0x76u, 0x77u, 0x79u, 0x7Au, 0x7Bu, 0x7Cu, 0x7Du, 0x7Eu, 0x7Fu,
        0x80u, 0x81u, 0x82u, 0x83u, 0x86u, 0x87u, 0x88u, 0x89u, 0x8Au, 0x8Bu,
        0x8Cu, 0x8Du, 0x8Eu, 0x8Fu, 0x90u, 0x91u, 0x92u, 0x93u, 0x94u, 0x95u,
        0x96u, 0x97u, 0x98u, 0x99u, 0x9Au, 0x9Bu, 0x9Cu, 0x9Du, 0x9Eu, 0x9Fu,
        0xA0u, 0xA1u, 0xA2u, 0xA3u, 0xA4u, 0xA5u, 0xA6u, 0xA7u, 0xA8u, 0xA9u,
        0xAAu, 0xABu, 0xACu, 0xADu, 0xAEu, 0xAFu, 0xB0u, 0xB1u, 0xB2u, 0xB3u,
        0xB4u, 0xB5u, 0xB6u, 0xB7u, 0xB8u, 0xB9u, 0xBAu,
        0xC0u, 0xC1u, 0xC2u, 0xC3u, 0xC4u, 0xC5u, 0xC6u, 0xC7u,
        0xD3u, 0xD5u
    };
    static const uint8_t port_offsets[] = {
        0x00u, 0x01u, 0x02u, 0x03u, 0x04u, 0x05u, 0x06u, 0x07u,
        0x08u, 0x09u, 0x0Au, 0x0Bu, 0x0Cu, 0x0Du, 0x0Eu, 0x0Fu,
        0x10u, 0x12u
    };

    /* 解锁 MPC.PWPR (0x0008C11F): B0WI=0, PFSWE=1 */
    MMIO8(REG_MPC_PWPR) &= (uint8_t)~(1u << 7);
    MMIO8(REG_MPC_PWPR) |= (1u << 6);

    /* 清空各引脚 PFS 复用，仅 0x0008C149 (P11PFS) 设为 0x14 */
    for (uint32_t i = 0; i < (uint32_t)sizeof(pfs_zero_offsets); i++) {
        MMIO8(REG_MPC_BASE + pfs_zero_offsets[i]) = 0x00u;
    }
    MMIO8(REG_MPC_BASE + 0x49u) = 0x14u;

    /* 配置 MPC 外部总线引脚控制寄存器 0x0008C100..0x0008C10E */
    MMIO8(REG_MPC_BASE + 0x00u) = 0x00u;
    MMIO8(REG_MPC_BASE + 0x02u) = 0x00u;
    MMIO8(REG_MPC_BASE + 0x03u) = 0x00u;
    MMIO8(REG_MPC_BASE + 0x04u) = 0x00u;
    MMIO8(REG_MPC_BASE + 0x05u) = 0x00u;
    MMIO8(REG_MPC_BASE + 0x06u) = 0x00u;
    MMIO8(REG_MPC_BASE + 0x07u) = 0x08u;
    MMIO8(REG_MPC_BASE + 0x0Eu) = 0x00u;

    /* 重新上锁 MPC.PWPR: PFSWE=0 */
    MMIO8(REG_MPC_PWPR) &= (uint8_t)~(1u << 6);

    /* PODR (0x0008C020..0x0008C032) 全部清零 */
    for (uint32_t i = 0; i < (uint32_t)sizeof(port_offsets); i++) {
        MMIO8(0x0008C020u + port_offsets[i]) = 0x00u;
    }

    /* PDR (0x0008C000..0x0008C012) */
    for (uint32_t i = 0; i < (uint32_t)sizeof(port_offsets); i++) {
        MMIO8(0x0008C000u + port_offsets[i]) = 0x00u;
    }
    MMIO8(0x0008C000u) = 0x04u; /* P0 */
    MMIO8(0x0008C007u) = 0x02u; /* P7 */
    MMIO8(0x0008C00Fu) = 0x20u; /* PF */
    MMIO8(0x0008C010u) = 0x90u; /* PG */

    /* ODR0 (0x0008C080..0x0008C0A4 步长 2) 与 ODR1 (0x0008C081..0x0008C0A5 步长 2) 全部清零 */
    for (uint32_t i = 0; i < (uint32_t)sizeof(port_offsets); i++) {
        uint32_t off = (uint32_t)port_offsets[i] * 2u;
        MMIO8(0x0008C080u + off) = 0x00u;
        MMIO8(0x0008C081u + off) = 0x00u;
    }

    /* DSCR (0x0008C0C0..0x0008C0D2) */
    for (uint32_t i = 0; i < (uint32_t)sizeof(port_offsets); i++) {
        MMIO8(0x0008C0C0u + port_offsets[i]) = 0x00u;
    }
    MMIO8(0x0008C0D0u) = 0x20u; /* PG.DSCR */

    /* PCR (0x0008C0E0..0x0008C0F0，仅写反汇编覆盖的端口) */
    MMIO8(0x0008C0E0u) = 0x00u; /* P0 */
    MMIO8(0x0008C0E2u) = 0x00u; /* P2 */
    MMIO8(0x0008C0E5u) = 0x07u; /* P5 */
    MMIO8(0x0008C0E9u) = 0xFFu; /* P9 */
    MMIO8(0x0008C0EAu) = 0xFFu; /* PA */
    MMIO8(0x0008C0EBu) = 0xFFu; /* PB */
    MMIO8(0x0008C0ECu) = 0x1Cu; /* PC */
    MMIO8(0x0008C0EDu) = 0xFFu; /* PD */
    MMIO8(0x0008C0EEu) = 0xFFu; /* PE */
    MMIO8(0x0008C0F0u) = 0x00u; /* PG */

    /* PMR (0x0008C060..0x0008C072) 全部清零 */
    for (uint32_t i = 0; i < (uint32_t)sizeof(port_offsets); i++) {
        MMIO8(0x0008C060u + port_offsets[i]) = 0x00u;
    }
}

/* ROM 0xFFFFE76F..0xFFFFE861：热启动（IOKEEP=1）或升级续传态 GPIO 预设 */
static void bl_preset_gpio_warm_or_upd(void)
{
    MMIO16(REG_PRCR)    = 0xA50Bu;                             /* 解锁保护寄存器 */
    MMIO8(REG_MPC_PWPR) &= (uint8_t)~(1u << 7);                /* PWPR.B0WI = 0 */
    MMIO8(REG_MPC_PWPR) |= (1u << 6);                          /* PWPR.PFSWE = 1 */

    /* PODR (0x0008C020..0x0008C032) */
    MMIO8(0x0008C020u) = 0x04u; /* P0 */
    MMIO8(0x0008C021u) = 0x00u; /* P1 */
    MMIO8(0x0008C022u) = 0x00u; /* P2 */
    MMIO8(0x0008C023u) = 0x00u; /* P3 */
    MMIO8(0x0008C024u) = 0x00u; /* P4 */
    MMIO8(0x0008C025u) = 0x08u; /* P5 */
    MMIO8(0x0008C026u) = 0xD0u; /* P6 */
    MMIO8(0x0008C027u) = 0x02u; /* P7 */
    MMIO8(0x0008C028u) = 0x00u; /* P8 */
    MMIO8(0x0008C029u) = 0x00u; /* P9 */
    MMIO8(0x0008C02Au) = 0x00u; /* PA */
    MMIO8(0x0008C02Bu) = 0x00u; /* PB */
    MMIO8(0x0008C02Cu) = 0x00u; /* PC */
    MMIO8(0x0008C02Du) = 0x00u; /* PD */
    MMIO8(0x0008C02Eu) = 0x00u; /* PE */
    MMIO8(0x0008C02Fu) = 0x00u; /* PF */
    MMIO8(0x0008C030u) = 0x00u; /* PG */
    MMIO8(0x0008C032u) = 0x00u; /* PJ */

    /* PDR (0x0008C000..0x0008C012) */
    MMIO8(0x0008C000u) = 0x04u; /* P0 */
    MMIO8(0x0008C001u) = 0x00u; /* P1 */
    MMIO8(0x0008C002u) = 0x00u; /* P2 */
    MMIO8(0x0008C003u) = 0x00u; /* P3 */
    MMIO8(0x0008C004u) = 0x00u; /* P4 */
    MMIO8(0x0008C005u) = 0x0Fu; /* P5 */
    MMIO8(0x0008C006u) = 0xD1u; /* P6 */
    MMIO8(0x0008C007u) = 0x06u; /* P7 */
    MMIO8(0x0008C008u) = 0x00u; /* P8 */
    MMIO8(0x0008C009u) = 0xFFu; /* P9 */
    MMIO8(0x0008C00Au) = 0xFFu; /* PA */
    MMIO8(0x0008C00Bu) = 0xFFu; /* PB */
    MMIO8(0x0008C00Cu) = 0x60u; /* PC */
    MMIO8(0x0008C00Du) = 0x00u; /* PD */
    MMIO8(0x0008C00Eu) = 0x00u; /* PE */
    MMIO8(0x0008C00Fu) = 0x20u; /* PF */
    MMIO8(0x0008C010u) = 0x99u; /* PG */
    MMIO8(0x0008C012u) = 0x08u; /* PJ */
}

/* ROM 0xFFFFEC27..0xFFFFECAA：回写未用引脚 PDR（P5 置位 bit4..bit6） */
static void bl_init_port_regs_EC27(void)
{
    static const uint8_t rw_lo[] = { 0x00u, 0x01u, 0x02u, 0x03u, 0x04u };
    static const uint8_t rw_hi[] = {
        0x06u, 0x07u, 0x08u, 0x09u, 0x0Au, 0x0Bu, 0x0Cu, 0x0Du, 0x0Eu, 0x0Fu,
        0x10u, 0x12u
    };
    for (uint32_t i = 0; i < (uint32_t)sizeof(rw_lo); i++) {
        uint32_t addr = 0x0008C000u + rw_lo[i];
        MMIO8(addr) = MMIO8(addr);
    }
    MMIO8(REG_PORT5_PDR) |= 0x70u;
    for (uint32_t i = 0; i < (uint32_t)sizeof(rw_hi); i++) {
        uint32_t addr = 0x0008C000u + rw_hi[i];
        MMIO8(addr) = MMIO8(addr);
    }
}

/* =========================================================================
 * 6. Renesas r_bsp 中断与异常控制框架
 *    （ROM 0xFFFFE902..0xFFFFEC26, 0xFFFFECC5..0xFFFFEEB8）
 * ========================================================================= */
/* ROM 0xFFFFEA36..0xFFFFEC26：初始化 ICU.SLIBR128..207 / SLIAR208..255（共 119 项） */
static void bsp_int_vect_init(void)
{
    /* 按 0x00087780 (REG_ICU_SLIBR_BASE) 偏移写入静态映射表，由 bsp_interrupt_open 尾调 */
    static const struct { uint16_t off; uint8_t val; } slibr_init[] = {
        {   0u, 0x01u }, {   1u, 0x02u }, {  18u, 0x03u }, {  19u, 0x04u }, {  20u, 0x05u }, {  21u, 0x06u },
        {  22u, 0x07u }, {  23u, 0x08u }, {  24u, 0x09u }, {  25u, 0x0Au }, {  26u, 0x0Bu }, {  27u, 0x0Cu },
        {  28u, 0x0Du }, {  29u, 0x0Eu }, {   2u, 0x0Fu }, {   3u, 0x10u }, {   4u, 0x11u }, {   5u, 0x12u },
        {   6u, 0x13u }, {  16u, 0x14u }, {   7u, 0x15u }, {   8u, 0x16u }, {   9u, 0x17u }, {  10u, 0x18u },
        {  11u, 0x19u }, {  12u, 0x1Au }, {  13u, 0x1Bu }, {  14u, 0x1Cu }, {  15u, 0x1Du }, {  17u, 0x1Eu },
        {  30u, 0x1Fu }, {  31u, 0x20u }, {  32u, 0x21u }, {  33u, 0x22u }, {  34u, 0x23u }, {  35u, 0x24u },
        {  36u, 0x25u }, {  37u, 0x26u }, {  38u, 0x27u }, {  39u, 0x28u }, {  40u, 0x29u }, {  41u, 0x2Au },
        {  42u, 0x2Bu }, {  43u, 0x2Cu }, {  44u, 0x2Du }, {  45u, 0x2Eu }, {  46u, 0x2Fu }, {  47u, 0x30u },
        {  48u, 0x31u }, {  49u, 0x32u }, {  50u, 0x33u }, {  51u, 0x34u }, {  52u, 0x35u }, {  53u, 0x36u },
        {  54u, 0x37u }, {  55u, 0x38u }, {  56u, 0x39u }, {  57u, 0x3Au }, {  58u, 0x3Bu }, {  59u, 0x3Cu },
        {  60u, 0x3Du }, {  61u, 0x3Eu }, {  62u, 0x40u }, {  63u, 0x41u }, {  64u, 0x44u }, {  65u, 0x45u },
        {  66u, 0x49u }, {  67u, 0x4Au }, {  68u, 0x4Bu }, {  69u, 0x4Cu }, {  70u, 0x4Fu }, {  71u, 0x50u },
        { 593u, 0x01u }, { 594u, 0x02u }, { 595u, 0x03u }, { 596u, 0x04u }, { 597u, 0x05u }, { 598u, 0x06u },
        { 599u, 0x07u }, { 592u, 0x08u }, { 600u, 0x09u }, { 601u, 0x0Au }, { 602u, 0x0Bu }, { 603u, 0x0Cu },
        { 604u, 0x0Du }, { 605u, 0x0Eu }, { 606u, 0x0Fu }, { 607u, 0x10u }, { 608u, 0x11u }, { 609u, 0x12u },
        { 610u, 0x13u }, { 611u, 0x14u }, { 612u, 0x15u }, { 613u, 0x16u }, { 614u, 0x17u }, { 615u, 0x18u },
        { 616u, 0x19u }, { 617u, 0x1Bu }, { 618u, 0x1Cu }, { 619u, 0x1Du }, { 620u, 0x1Eu }, { 621u, 0x1Fu },
        { 622u, 0x20u }, { 623u, 0x21u }, { 624u, 0x22u }, { 625u, 0x23u }, { 626u, 0x24u }, { 627u, 0x25u },
        { 628u, 0x26u }, { 629u, 0x27u }, { 630u, 0x29u }, { 631u, 0x2Au }, { 632u, 0x2Bu }, { 633u, 0x2Cu },
        { 634u, 0x2Du }, { 635u, 0x2Eu }, { 636u, 0x56u }, { 637u, 0x58u }, { 638u, 0x59u }
    };
    for (uint32_t i = 0; i < (uint32_t)(sizeof(slibr_init) / sizeof(slibr_init[0])); i++) {
        MMIO8(REG_ICU_SLIBR_BASE + slibr_init[i].off) = slibr_init[i].val;
    }
}

/* ROM 0xFFFFE902..0xFFFFEA35：EXTB 异常入口与 INTB 向量 16 (BUSERR) 入口
 *   0xFFFFE902 (EXTB+0x50 特权指令)  -> bsp_interrupt_control(0x00, 0, FIT_NO_PTR)
 *   0xFFFFE91A (EXTB+0x54 访问异常)  -> bsp_interrupt_control(0x04, 0, FIT_NO_PTR)
 *   0xFFFFE932 (EXTB+0x5C 未定义指令)-> bsp_interrupt_control(0x01, 0, FIT_NO_PTR)
 *   0xFFFFE94A (EXTB+0x64 浮点异常)  -> bsp_interrupt_control(0x03, 0, FIT_NO_PTR); FPSW &= 0xFFFFFF03
 *   0xFFFFE96C (EXTB+0x78 NMI)       -> 逐位检查 ICU.NMISR[0..6] 分发 id=2,5,6,7,8,9,12 并清标志
 *   0xFFFFE9FF (EXTB 保留槽)         -> bsp_interrupt_control(0x0A, 0, FIT_NO_PTR)
 *   0xFFFFEA17 (INTB 向量 16 BUSERR) -> BSC.BERCLR.bit0 = 1; bsp_interrupt_control(0x0B, 0, FIT_NO_PTR)
 */
void bus_error_isr(void)
{
    MMIO8(REG_BSC_BERCLR) |= 0x01u;
    (void)bsp_interrupt_control(0x0Bu, 0u, (uint32_t *)FIT_NO_PTR);
}

/* ROM 0xFFFFECC5..0xFFFFED1A：R_BSP_InterruptControl 分发器 */
static uint32_t bsp_interrupt_control(uint32_t id, uint32_t cmd, uint32_t *arg)
{
    if (cmd == 0u) {                                           /* BSP_INT_CMD_CALL_CALLBACK */
        uint32_t fn = MMIO32(RAM_BSP_CB_TABLE + (id << 2));
        if (fn == 0u || fn == FIT_NO_PTR) {
            return 1u;
        }
        RX_CALL_IRQ_CB(fn, &id);
        return 0u;
    }
    if (cmd == 1u) {                                           /* BSP_INT_CMD_INTERRUPT_ENABLE */
        return bsp_interrupt_enable_disable(id, 1u);
    }
    if (cmd == 2u) {                                           /* BSP_INT_CMD_INTERRUPT_DISABLE */
        return bsp_interrupt_enable_disable(id, 0u);
    }
    if (cmd == 3u) {                                           /* BSP_INT_CMD_GROUP_INTERRUPT_ENABLE */
        return bsp_gr_int_enable_disable(id, 1u, *arg);
    }
    if (cmd == 4u) {                                           /* BSP_INT_CMD_GROUP_INTERRUPT_DISABLE */
        return bsp_gr_int_enable_disable(id, 0u, 0u);
    }
    return 2u;
}

/* ROM 0xFFFFED1C..0xFFFFED87：单源中断 / FPSW 异常使能控制 */
static uint32_t bsp_interrupt_enable_disable(uint32_t id, uint8_t en)
{
    if (id == 2u) {                                            /* NMI */
        if (en != 1u) {
            return 3u;
        }
        MMIO8(REG_ICU_NMIER) |= 0x01u;
        return 0u;
    }
    if (id == 3u) {                                            /* 浮点异常 (FPSW bits 14..10) */
        uint32_t fpsw = __get_fpsw();                          /* MVFC CR3 */
        if (en == 1u) {
            fpsw |= 0x00007C00u;
        } else {
            fpsw &= ~0x00007C00u;                              /* 0xFFFFED6F: AND #0xFFFF83FF, R14 */
        }
        __set_fpsw(fpsw);                                      /* MVTC CR3 */
        return 0u;
    }
    if (id == 0x0Bu) {                                         /* BUSERR (向量 16) */
        if (en == 1u) {
            MMIO8(REG_ICU_IR16)   &= (uint8_t)~0x01u;
            MMIO8(REG_ICU_IPR000) |= 0x0Fu;
            MMIO8(REG_ICU_IER02)  |= 0x01u;
            MMIO8(REG_BSC_BEREN)  |= 0x03u;                    /* IGAEN | TOEN */
        } else {
            MMIO8(REG_ICU_IER02)  &= (uint8_t)~0x01u;
            MMIO8(REG_BSC_BEREN)  &= (uint8_t)~0x03u;
        }
        return 0u;
    }
    return 3u;
}

/* ROM 0xFFFFED88..0xFFFFEEB8：组中断（BL0/BL1/AL0/AL1）使能与优先级控制（prio 范围 1..15） */
static uint32_t bsp_gr_int_enable_disable(uint32_t id, uint8_t en, uint32_t prio)
{
    uint32_t ir_addr, ier_addr, ipr_addr, gen_addr;
    uint8_t  ier_mask;

    if (en == 1u && (prio == 0u || prio > 0x0Fu)) {
        return 2u;
    }
    if ((uint32_t)(id - 0x0Du) <= 0x1Cu) {                     /* GROUPBL0 */
        ir_addr = 0x0008706Eu; ier_addr = 0x0008720Du; ier_mask = (1u << 6);
        ipr_addr = 0x0008736Eu; gen_addr = 0x00087670u;
    } else if ((uint32_t)(id - 0x2Au) <= 0x14u) {              /* GROUPBL1 */
        ir_addr = 0x0008706Fu; ier_addr = 0x0008720Du; ier_mask = (1u << 7);
        ipr_addr = 0x0008736Fu; gen_addr = 0x00087674u;
    } else if ((uint32_t)(id - 0x3Fu) <= 0x11u) {              /* GROUPAL0 */
        ir_addr = 0x00087070u; ier_addr = 0x0008720Eu; ier_mask = (1u << 0);
        ipr_addr = 0x00087370u; gen_addr = 0x00087870u;
    } else if ((uint32_t)(id - 0x51u) <= 0x03u) {              /* GROUPAL1 */
        ir_addr = 0x00087071u; ier_addr = 0x0008720Eu; ier_mask = (1u << 1);
        ipr_addr = 0x00087371u; gen_addr = 0x00087874u;
    } else {
        return 2u;
    }

    if (en == 1u) {
        MMIO8(ir_addr) &= (uint8_t)~0x01u;
        uint8_t cur = MMIO8(ipr_addr) & 0x0Fu;
        uint8_t nxt = (cur < prio) ? (uint8_t)prio : cur;
        MMIO8(ipr_addr) = (uint8_t)((MMIO8(ipr_addr) & 0xF0u) | (nxt & 0x0Fu));
        MMIO8(ier_addr) |= ier_mask;
        return 0u;
    }
    if (MMIO32(gen_addr) != 0u) {                              /* 仍有使能的子源时拒绝关闭 */
        return 4u;
    }
    MMIO8(ier_addr) &= (uint8_t)~ier_mask;
    MMIO8(ipr_addr) &= 0xF0u;
    return 0u;
}
