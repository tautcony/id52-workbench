# ID-52E PLUS 1.13 屏保与频谱模式静态证据及还原 C 代码（对比 ID-52E 1.27）

对象：`52PLUSE113.dat`（8,925,323 字节，`component1` 解码 `0x1F8000` 字节，按 2 MiB 末端对齐基址 `0xFFE08000` 映射）与 `52E127.dat`（8,875,891 字节，`component1` 解码 `0x200000` 字节，映射基址 `0xFFE00000`）。本文只记录已在二进制与反汇编中直接核实的地址、结构体、指令与对照结果；C 代码严格按对应指令序列还原。

## 一、全局设置结构体基址

- `52E127.dat`：`0x0003BBD4`（见 `0xFFE8E6D0: MOV.L #0x3BBD4, R14`）。
- `52PLUSE113.dat`：`0x0003BC4D`（代码区命中 1,118 次 `MOV.L #0x3BC4D, Rn`）。
- 差值固定为 **`+0x79`**，与 `Display` 菜单表中多数 `+0x28` 设置 ID 的偏移差一致。

## 二、Screen Saver（屏幕保护）与 Display 菜单对照

### 1. `6834` 与 `6984` 在两固件菜单表中的实测对照

`Display` 菜单项首字段分发桩：PLUS 为 `0xFFEA5A76`，`52E127.dat` 为 `0xFFE7CC2C`，步长均为 `0x44` 字节。

| 固件与条目 | VA | `+0x04` | `+0x24` 选项表 | `+0x28` ID（偏移） | `+0x30` | `+0x38` |
|---|---:|---:|---:|---:|---:|---:|
| 52E127 `Dim Timer` | `0xFFE2E098` | — | `0xFFE2A950` | `0x03D714`（6976） | `0` | `6` |
| 52E127 `Brightness (Dim)` | `0xFFE2E0DC` | — | `0x00000000` | **`0x03D686`（6834）** | **`1`** | **`1`** |
| PLUS `Dim Timer` | `0xFFE363A8` | — | `0xFFE32C20` | `0x03D78D`（6976） | `0` | `6` |
| PLUS `Brightness (Dim)` | `0xFFE363EC` | `0x01003104` | `0x00000000` | **`0x03D795`（6984）** | **`3`** | **`6`** |
| PLUS `Screen Saver` | `0xFFE36430` | `0x01000504` | `0xFFE32C48` | **`0x03D6FF`（6834）** | **`1`** | **`1`** |

实测结论：
- 在 `52E127.dat` 中，`Brightness (Dim)` 的偏移为 `6834`（`+0x30=1, +0x38=1`）。
- 在 `52PLUSE113.dat` 中，代码实际读取 **`6984[0x3BC4D]`（`0x03D795`）** 索引 7 项超时表 `0xFFE2B1D4`（范围 `0..6`），而 **`6834[0x3BC4D]`（`0x03D6FF`）** 仅在 `0xFFE8140A` / `0xFFE8C986` 中按 `== 0` 写入 `0xFF8004`（与 `52E127.dat` 的 `6834` 路径一致）。
- 即两项的 `{+0x28, +0x30, +0x38}` 在 PLUS 菜单表原始字节中与文本文案交叉：`6834`（`+0x30=1, +0x38=1`）仍对应原 2 值开关逻辑（`0xFF8004` -> `0xFFA7FB`），`6984`（`+0x30=3, +0x38=6`）对应 7 档屏保超时索引（`0..6`）。移植或模拟器适配必须以代码实读槽位为准。

PLUS `Screen Saver` 选项表 `0xFFE32C48`（7 个英文 + 7 个日文指针）：
- EN：`['OFF', '1min', '2min', '5min', '15min', '30min', '60min']`
- JP：`['OFF', '1分', '2分', '5分', '15分', '30分', '60分']`

### 2. 已闭合：屏保定时器、消息 `0x26` 与随机位置绘制

- `screensaver_tick`（`0xFFE8953A..0xFFE8966D`）：唯一直接调用点 `0xFFE89748`。
- `g_ss_idle_ticks`（`word[0x451E0]`）：在 `0xFFED4EAA` 递增。
- `g_ss_shift_ticks`（`word[0x451D4]`）：在 `0xFFED4BE5` 递增。
- 查表 `0xFFE2B1D4`（u32 BE）：`[0, 300, 600, 1500, 4500, 9000, 18000]`（`200 ms/tick` 对应 `OFF / 1 / 2 / 5 / 15 / 30 / 60 min`）。
- 消息 ID `0x26` 构造（`0xFFE89D4B..0xFFE89D7D`）：`buf[8]` 由 `0xFFE27BA0`（`{0,8,1,2,8,3,8,4}`）与 `0xFFE0A00D` 映射得到，`buf[9] = byte[0x47B3D]`。
- 消息分发（`0xFFF1EDCB..0xFFF1EDD4` 查表 `0xFFE258A8`）：`msg 0x26` → `0xFFF1EF68` → `0xFFF3E23C` → `0xFFF21263(0x22, 0xFFE1F754)`（布局矩形 `{0,0,319,279}, {0,0,319,23}, {0,24,319,183}`）→ `0xFFF20D3D(asset_id, seed)`。
- `0xFFF20D3D`：按主题 `[0xFFA7FB]`（来自 `0xFF8004`）查精灵表 `0xFFE44944 + theme*0xC04 + asset_id*4 + 1228`，取宽高 `(w, h)`，以 `seed` 调 `0xFFFA3B3E(seed)`，再两次调 `0xFFFA3B23()` 对 `(320 - w)` 与 `(280 - h)` 取模算出随机坐标 `(x, y)`，调 `0xFFF20DBA` 绘制精灵 `0x19F..0x1A2`（来自 `0xFFE54330`）。

### 3. Screen Saver 还原 C 代码

```c
#include <stdint.h>

#define SETTINGS_BASE       ((uint8_t *)0x0003BC4D)
#define SS_SETTING_IDX      (*(volatile uint8_t *)(SETTINGS_BASE + 6984)) /* 0x03D795 */

static const uint32_t kScreenSaverTicks[7]  = { 0, 300, 600, 1500, 4500, 9000, 18000 }; /* 0xFFE2B1D4 */
static const uint32_t kMsg26OffsetTbl[8]    = { 0, 8, 1, 2, 8, 3, 8, 4 };              /* 0xFFE27BA0 */
static const uint32_t kScreenSaverAssets[4] = { 0x19F, 0x1A0, 0x1A1, 0x1A2 };          /* 0xFFE54330 */

static volatile uint16_t g_ss_idle_ticks   = 0; /* 0x451E0 (inc @ 0xFFED4EAA) */
static volatile uint16_t g_ss_timeout      = 0; /* 0x445D0 */
static volatile uint16_t g_ss_shift_ticks  = 0; /* 0x451D4 (inc @ 0xFFED4BE5) */
static volatile uint8_t  g_ss_last_mode    = 0; /* 0x47B3A */
static volatile uint8_t  g_ss_pending      = 0; /* 0x47B3B */
static volatile uint8_t  g_ss_active       = 0; /* 0x47B3C */
static volatile uint8_t  g_ss_seed_counter = 0; /* 0x47B3D */
static volatile uint8_t  g_ss_cached_idx   = 0; /* 0x47B3E */

extern void     ui_request_redraw(void);        /* 0xFFE88B33 */
extern uint32_t fn_FFE9429C(void);
extern uint32_t fn_FFF0F538(void);
extern uint32_t fn_FFE89A94(void);
extern uint32_t fn_FFE8FCB5(void);
extern uint32_t fn_FFEC8634(void);
extern uint32_t fn_FFE907B5(void);
extern uint32_t fn_FFE851FD(void);
extern uint32_t fn_FFE852FC(void);

int screensaver_hide(void) { /* 0xFFE894CD */
    if (!g_ss_active) return 0;
    g_ss_active = 0;
    ui_request_redraw();
    return 1;
}

void screensaver_reset_idle(void) { /* 0xFFE894E4 */
    if (g_ss_active) screensaver_hide();
    g_ss_idle_ticks = 0;
    g_ss_pending = 0;
}

uint8_t screensaver_is_active(void)  { return g_ss_active; }  /* 0xFFE89670 */
uint8_t screensaver_is_pending(void) { return g_ss_pending; } /* 0xFFE89679 */

void screensaver_tick(void) { /* 0xFFE8953A..0xFFE8966D, called from 0xFFE89748 */
    uint8_t flag_r6 = *(volatile uint8_t *)(0x42068 + 1204);
    uint8_t suppress = 0;

    if (fn_FFE9429C() || fn_FFF0F538() || fn_FFE89A94() ||
        (*(volatile uint8_t *)0x4BA2E & 0x04)) {
        suppress = 1;
    } else {
        uint8_t mode_now = (*(volatile uint32_t *)0x4327C != 0) ? 1 : 0;
        if (fn_FFE8FCB5() || fn_FFEC8634() || fn_FFE907B5() ||
            SS_SETTING_IDX == 0 || mode_now != g_ss_last_mode ||
            *(volatile uint8_t *)0x4BA22 != 0 ||
            (fn_FFE851FD() && !fn_FFE852FC())) {
            suppress = 1;
        }
        g_ss_last_mode = mode_now;
    }

    uint8_t idx = SS_SETTING_IDX;
    if (idx != g_ss_cached_idx) {
        g_ss_cached_idx = idx;
        g_ss_timeout = (uint16_t)kScreenSaverTicks[idx];
    }

    if (!suppress) {
        if (!g_ss_active && g_ss_idle_ticks >= g_ss_timeout)
            g_ss_pending = 1;
        if (!flag_r6) {
            if (!g_ss_active && g_ss_pending) {
                g_ss_active = 1;
                g_ss_shift_ticks = 0xFA; /* 250 tick: 立即触发首帧 */
                ui_request_redraw();
            }
        } else {
            screensaver_hide();
        }
    } else {
        screensaver_reset_idle();
    }

    if (g_ss_active) {
        *(volatile uint8_t *)0x4BA23 &= ~(1u << 5);
        if (g_ss_shift_ticks >= 0xFA) {
            g_ss_shift_ticks = 0;
            g_ss_seed_counter++;
            ui_request_redraw();
        }
    }
}

void screensaver_build_msg26(uint8_t *msg) { /* 0xFFE89D4B..0xFFE89D7D */
    uint32_t sel = (*(volatile uint8_t *)(0x44FC4 + 2) & 0xF0) >> 2;
    uint32_t off = kMsg26OffsetTbl[sel >> 2];
    msg[0] = 0;
    msg[1] = 0x26;
    msg[8] = *(const uint8_t *)(0xFFE0A00D + off);
    msg[9] = g_ss_seed_counter;
}

typedef struct { uint16_t width, height; } SpriteInfo;
typedef struct { uint16_t x, y; } Point;
typedef struct { uint16_t x0, y0, x1, y1; } Rect;

extern const SpriteInfo *get_sprite_info(uint32_t ptr);             /* 0xFFF1F812 */
extern void lcd_clear_layout(uint32_t id, const void *layout);      /* 0xFFF21263 */
extern void lcd_srand(uint32_t seed);                               /* 0xFFFA3B3E */
extern uint32_t lcd_rand(void);                                     /* 0xFFFA3B23 */
extern void lcd_blit_sprite(uint32_t asset_id, const Point *p,
                            const Rect *r);                         /* 0xFFF20DBA */

void screensaver_render_msg26(int force) { /* 0xFFF3E23C + 0xFFF20D3D */
    const uint8_t *cur  = (const uint8_t *)0xFF8000;
    const uint8_t *prev = (const uint8_t *)0xFF8A54;
    if (!force && cur[8] == prev[8] && cur[9] == prev[9])
        return;

    lcd_clear_layout(0x22, (const void *)0xFFE1F754);
    uint32_t asset_id = kScreenSaverAssets[cur[8]];
    uint32_t seed     = cur[9];
    uint8_t  theme    = *(volatile uint8_t *)0xFFA7FB;

    uint32_t entry = *(const uint32_t *)(0xFFE44944 + theme * 0xC04 + asset_id * 4 + 1228);
    const SpriteInfo *spr = get_sprite_info(entry);
    if (!spr) return;

    lcd_srand(seed);
    uint16_t x = (uint16_t)(lcd_rand() % (320u - spr->width));
    uint16_t y = (uint16_t)(lcd_rand() % (280u - spr->height));

    Point pos = { x, y };
    Rect  rc  = { x, y, (uint16_t)(x + spr->width), (uint16_t)(y + spr->height) };
    lcd_blit_sprite(asset_id, &pos, &rc);
}
```

### 4. 槽位 `6834` 与 `0xFF8004` -> `0xFFA7FB`

- `6834[` 在 `52PLUSE113.dat` 代码区仅 4 处：`0xFFE8135E`（批量写）、`0xFFE8140A`（`== 0 -> 0xFF8004`）、`0xFFE8C986`（`== 0 -> 0xFF8004`）、`0xFFF2ACD1`（非 `0x3BC4D` 基址）。
- `0xFF8004` 仅 2 处读取：`0xFFF1ED5F`（`0xFFF1ED43` 以 `SCNE.B` 写入 **`0xFFA7FB`**，供 `0xFFF1F841..0xFFF229C3` 与 `0xFFF20D45` 读取）与 `0xFFF1F022`（脏比较）。

## 三、Memory Scope 与 Scope Mode (VFO/CALL)

### 1. `Scope Mode` 对照（两固件逻辑一致）

| 项 | `52PLUSE113.dat` | `52E127.dat` |
|---|---|---|
| 菜单项 VA | `0xFFE3363C`（桩 `0xFFEA5AB9`） | `0xFFE2B32C`（桩 `0xFFE7CC6F`） |
| 文案 | `Scope Mode (VFO/CALL)` / `ｽｺｰﾌﾟﾓｰﾄﾞ(VFO/CALL)` | `Scope Mode` / `スコープモード` |
| 选项表（4 项一致） | `0xFFE32108`：`Center`, `FIX`, `Scroll (Center)`, `Scroll (FIX)` | `0xFFE29E70`：同左 |
| Scope Mode（[按键验证](memory-scope-127.md)） | `0x0003D792`（基址 + 6981） | `0x0003D719`（基址 + 6981） |
| Displayed Steps | `0x0003D794`（`0x3BC4D + 6983`） | `0x0003D71B`（`0x3BBD4 + 6983`） |
| Getter / 槽数 / 零桩 | `0xFFEC3F39` / `0xFFEC3F44`（31 或 41）/ `0xFFEC3F36` | `0xFFEB5825` / `0xFFEB5830` / `0xFFEB5822` |

### 2. Memory Scope 完整还原 C 代码

`7013[0x3BC4D + band]` 在 `52E127.dat` 代码区仅命中 2 处，在 `52PLUSE113.dat` 命中 45 处。三条填充分支均写入 `0x3FA38 + band * 0xF8 + 0x16` 处的 4 字节槽 `[bank:u8, pad:u8, ch:u16]`（空槽 `0xFF / 0xFFFF`）。

```c
#include <stdint.h>

#define SETTINGS_BASE       ((uint8_t *)0x0003BC4D)
#define SCOPE_STATE_BASE    ((uint8_t *)0x0003FA38)  /* 步长 0xF8 (248 B) */
#define DR_META_BASE        ((uint8_t *)0x000415E0)  /* 步长 0x38 (56 B) */
#define DR_LIST_BASE        ((uint16_t *)0x07164CA0) /* 每 band 步长 0x124 (292 B) */

typedef struct {
    uint8_t  bank;
    uint8_t  pad;
    uint16_t ch;
} ScopeSlot;

extern uint8_t  scope_get_slot_count(void);                         /* 0xFFEC3F44: 31 或 41 */
extern uint16_t mr_get_total_channels(void);                        /* 0xFFEFC72C */
extern uint16_t scope_get_center_ch(uint8_t band);                  /* 0xFFEFA0AD */
extern uint8_t  scope_get_center_bank(uint8_t band);                /* 0xFFEFA08D */
extern int      mr_find_next_valid_ch(uint16_t *out_ch, uint16_t *cur,
                                      uint16_t *limit, int dir);    /* 0xFFEF9E88 */
extern uint16_t dr_decode_ch(uint16_t raw_entry);                   /* 0xFFEED743 -> 0xFFEFCA9F */
extern uint8_t  dr_get_bank(uint16_t ch);                           /* 0xFFEFCAD4 */
extern void     rp_step_skip_invalid(uint8_t *grp, uint16_t *idx,
                                     uint8_t dir, uint8_t flag,
                                     uint8_t tag, uint8_t opt,
                                     uint8_t center);               /* 0xFFED6435 */
extern uint32_t alt_get_entry_a(uint8_t band);                      /* 0xFFEC3CDB */
extern uint32_t alt_get_entry_b(uint8_t band);                      /* 0xFFEC3D18 */

uint32_t memscope_is_enabled(uint8_t band)     { return (SETTINGS_BASE[band + 7013] >> 2) & 1u; } /* 0xFFEC57D3 */
uint32_t memscope_get_submode(uint8_t band)    { uint8_t v = SETTINGS_BASE[band + 7013] & 3u; return v == 1 ? 1 : (v == 3 ? 2 : 0); } /* 0xFFEC3FD6 */
uint32_t memscope_use_cached_list(uint8_t band){ return (DR_META_BASE[band * 0x38 + 52] >> 7) & 1u; } /* 0xFFEED756 */

uint8_t band_get_mode_code(uint8_t band) { /* 0xFFE96B73 */
    uint8_t f = SETTINGS_BASE[band + 7017];
    if (f & 0x80) return 4;
    if (f & 0x10) return 0;
    if (f & 0x40) return 3;
    if (f & 0x20) return 2;
    return 1;
}

uint32_t memscope_mode_supported(uint8_t band) { /* 0xFFEC57E4 */
    uint8_t m = band_get_mode_code(band);
    return (m == 0 || m == 2) ? 1u : 0u;
}

/* 0xFFEF00A7: 普通 MR 信道前后向填充 */
void memscope_fill_mr(ScopeSlot *slots, uint8_t count, uint8_t band) {
    uint16_t total = mr_get_total_channels();
    uint16_t center_ch = scope_get_center_ch(band);
    uint8_t  center_bank = scope_get_center_bank(band);
    uint8_t  mid = count >> 1;

    slots[mid].bank = center_bank;
    slots[mid].ch   = center_ch;

    uint16_t cand = center_ch + 1, cur = center_ch + 1;
    int dst = mid + 1;
    while (cand < total && dst < count) {
        int rc = mr_find_next_valid_ch(&cand, &cur, &total, 1);
        if (!rc || cand < cur) break;
        if (rc == 1) { slots[dst].bank = center_bank; slots[dst].ch = cand; dst++; cur = cand; }
        cand++;
    }
    while (dst < count) { slots[dst].bank = 0xFF; slots[dst].ch = 0xFFFF; dst++; }

    cand = center_ch - 1; cur = center_ch - 1;
    dst = (int)mid - 1;
    while ((int16_t)cand >= 0 && dst >= 0) {
        int rc = mr_find_next_valid_ch(&cand, &cur, &total, 0);
        if (!rc || cand > cur) break;
        if (rc == 1) { slots[dst].bank = center_bank; slots[dst].ch = cand; dst--; cur = cand; }
        cand--;
    }
    while (dst >= 0) { slots[dst].bank = 0xFF; slots[dst].ch = 0xFFFF; dst--; }
}

/* 0xFFEF01CC: DR / 缓存索引列表前后向填充 */
void memscope_fill_cached_list(ScopeSlot *slots, uint8_t count, uint8_t band) {
    uint16_t center_ch = scope_get_center_ch(band);
    uint8_t  center_bank = scope_get_center_bank(band);
    uint8_t  mid = count >> 1;
    uint8_t  *meta = DR_META_BASE + band * 0x38;
    uint16_t *list = (uint16_t *)((uint8_t *)DR_LIST_BASE + band * 0x124);

    slots[mid].bank = center_bank;
    slots[mid].ch   = center_ch;

    uint16_t cur_ch = dr_decode_ch(list[meta[1]]);
    int idx = (cur_ch == center_ch) ? (meta[1] + 1) : meta[0];
    int dst = mid + 1;
    while (idx < meta[0] && dst < count) {
        uint16_t ch = dr_decode_ch(list[idx++]);
        if (ch != 0xFFFF) { slots[dst].bank = dr_get_bank(ch); slots[dst].ch = ch; dst++; }
    }
    while (dst < count) { slots[dst].bank = 0xFF; slots[dst].ch = 0xFFFF; dst++; }

    idx = (cur_ch == center_ch) ? ((int)meta[1] - 1) : ((int)meta[0] - 1);
    dst = (int)mid - 1;
    while (idx >= 0 && dst >= 0) {
        uint16_t ch = dr_decode_ch(list[idx--]);
        if (ch != 0xFFFF) { slots[dst].bank = dr_get_bank(ch); slots[dst].ch = ch; dst--; }
    }
    while (dst >= 0) { slots[dst].bank = 0xFF; slots[dst].ch = 0xFFFF; dst--; }
}

/* 0xFFEC46E0: mode != 0 分支（中继/组结构前后向步进，跳过无效项） */
void memscope_fill_alt(ScopeSlot *slots, uint8_t count, uint8_t band) {
    uint32_t packed = memscope_get_submode(band) ? alt_get_entry_b(band) : alt_get_entry_a(band);
    uint8_t  center_grp = (uint8_t)(packed >> 24);
    uint16_t center_idx = (uint16_t)(packed & 0xFFFF);
    uint8_t  mid = count >> 1;
    uint8_t  opt = SETTINGS_BASE[6817];

    slots[mid].bank = center_grp;
    slots[mid].ch   = center_idx;

    /* Forward scan */
    uint8_t  grp = center_grp, prev_grp = center_grp;
    uint16_t idx = center_idx, prev_idx = center_idx;
    int dst = mid + 1;
    while (dst < count) {
        rp_step_skip_invalid(&grp, &idx, 1, 1, 0x65, opt, mid);
        if (grp < prev_grp || (grp == prev_grp && idx <= prev_idx)) break;
        slots[dst].bank = grp;
        slots[dst].ch   = idx;
        prev_grp = grp; prev_idx = idx;
        dst++;
    }
    while (dst < count) { slots[dst].bank = 0xFF; slots[dst].ch = 0xFFFF; dst++; }

    /* Backward scan */
    grp = center_grp; prev_grp = center_grp;
    idx = center_idx; prev_idx = center_idx;
    dst = (int)mid - 1;
    while (dst >= 0) {
        rp_step_skip_invalid(&grp, &idx, 0, 1, 0x65, opt, mid);
        if (grp > prev_grp || (grp == prev_grp && idx >= prev_idx)) break;
        slots[dst].bank = grp;
        slots[dst].ch   = idx;
        prev_grp = grp; prev_idx = idx;
        dst--;
    }
    while (dst >= 0) { slots[dst].bank = 0xFF; slots[dst].ch = 0xFFFF; dst--; }
}

/* 0xFFEC4866..0xFFEC48B0: 总分发 */
void memscope_update_slots(uint8_t band) {
    if (!memscope_is_enabled(band) || !memscope_mode_supported(band))
        return;

    uint8_t count = scope_get_slot_count();
    ScopeSlot *slots = (ScopeSlot *)(SCOPE_STATE_BASE + band * 0xF8 + 0x16);

    if (band_get_mode_code(band) == 0) {
        if (!memscope_use_cached_list(band))
            memscope_fill_mr(slots, count, band);
        else
            memscope_fill_cached_list(slots, count, band);
    } else {
        memscope_fill_alt(slots, count, band);
    }
}
```
