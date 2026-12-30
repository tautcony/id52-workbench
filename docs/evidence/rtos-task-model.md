# 52E 1.27 RTOS 任务表、调度与启动事件

固件有 29 个任务。`0xFFE0084B` 的调度循环检查两字节就绪位图，未选到任务时查询事件队列。启动轮询读取副控状态帧。模拟器通过 GPIO 交换状态帧并从复位向量启动，完整条件见[冷启动流程](../hardware/boot.md)和[副控协议](../hardware/subcpu.md)。

下列地址对应原厂 component1，SHA-256 为 `75bee0f8cd4ee512d83a22c27ad9d9881ac40e5c4abab40137bcb2902783a1ad`。使用 1.27 测试夹具核对指令。

```bash
uv run --locked id52 disasm 0xFFE00A84 0xFFE00B25   # 任务表初始化
uv run --locked id52 disasm 0xFFE0084B 0xFFE009E6   # 调度扫描
```

## 一、数据结构布局

| 地址 | 长度 | 含义 | 证据 |
|---|---:|---|---|
| `0x9460` | 1 | 当前运行任务号 | 调度器写入（`0xFFE0088D`、`0xFFE0097A`），空闲时清 0（`0xFFE00811`） |
| `0x9461+i` | 29 | 任务 `i+1` 的状态字节 | 初始化循环 `0xFFE00AD7` 逐个写入 |
| `0x947E` | 2 | 就绪位图，仅任务 1–16 | 调度扫描只读这 2 字节 |
| `0x9480` | — | 事件队列缓冲（自由链） | `[0x9410]` 指向此处；`0xFFE0068E` 按索引取“下一项” |
| `0x9410` | 8 | 队列描述符：`{buf=0x9480, head, tail}` | `0xFFE00848` 取 `4[R1]` 作 head；`0xFFE0086E` 写 `4/5[R1]` |
| `0x939C+(i-1)*4` | 29×4 | 任务 TCB 指针 | 初始化 `0xFFE00A8A`–`0xFFE00AE0` |
| `0x9495+i` | 29 | 每任务附加字节，初始化清零 | `0xFFE00B16`–`0xFFE00B1C` |
| `0x944C` | 4 | 状态清零回调指针 | `0xFFE0079F` |

ROM 侧配置表：

| 地址 | 内容 |
|---|---|
| `0xFFE01BD0` | 29 个初始状态字节：全 `0x02`，仅第 9 个（任务 9）为 `0x01` |
| `0xFFE01BED` | 任务数 `0x1D` = 29（按字节读，见 `0xFFE00AB3` 的 `CMP.B`） |
| `0xFFE01BEE` | 事件任务基值 `0x08`（事件号 + 8 + 1 = 任务号） |
| `0xFFE01ADC` | 29 个 TCB 指针，装入时统一 `-0x50` |
| `0xFFE01BF4` / `0xFFE01BFC` | 置位 / 清位掩码表 |
| `0xFFE01C04` | 位图字节 → 位序号查表 |
| `0xFFE0AFCE` | 每任务 16 位值（`0xA7, 0xE9, 0x134, 0xB1, 0x3A8, …`），调度时写入 `0x88168` |

状态字节实测取值：`0x00` 运行中、`0x01` 就绪、`0x02` 休眠、`0x10` 阻塞（`0xFFE80A5F`
判 `==0x10`）。两个谓词函数确认了这层语义：

```python
# 0xFFE80A5F
return memory[0x9460 + task] == 0x10
# 0xFFE80A74
return memory[0x9460 + task] == 0x02
```

## 二、初始化与状态更新

初始化循环在 `0xFFE00A84`–`0xFFE00B25`，逐任务做三件事：

```asm
FFE00AB1  R8 = index
FFE00AB3  R1 = 0xFFE01BED ; CMP.B [R1], R8 ; BGEU end   ; index >= 29 退出
FFE00AC6  R14 = byte[0xFFE01BD0 + index]                ; 初始状态
FFE00AD7  byte[0x9461 + index] = R14                    ; 状态数组
FFE00ADA  R2 = dword[0xFFE01ADC + index*4] - 0x50
FFE00AE0  dword[0x939C + index*4] = R2                  ; TCB 指针
FFE00B1C  byte[0x9495 + index] = 0
```

任务编号从 1 开始。状态数组 `0x9461..0x947D` 的初值为 `0x02`，仅任务 9（`0x9469`）为 `0x01`。运行期有以下状态写入入口。

| 函数 | 作用 |
|---|---|
| `0xFFE006AE` | `state[task] = R2`，并清对应就绪位 |
| `0xFFE00739` | `state[task] = 1`，并置对应就绪位 |
| `0xFFE0077E` | `state[task] &= ~R2`，减到 0 时转 `0xFFE00739` |
| `0xFFE007BC` | 调度器：当前任务置 1，再切到目标 TCB |

## 三、位图扫描与事件队列

`0xFFE0084B` 的扫描循环：

```asm
FFE0086B  R8 = R6                       ; R6 = 8*group
FFE0086D  R7 = u8(R8)                   ; R7 = group
FFE00875  CMP.B [0xFFE01BF0], R7        ; 上界 = 2
FFE00878  BLT.B scan                    ; group < 2 才继续
FFE0087D  R14 = byte[0x947E + group]    ; 就绪位图
...
FFE00967  R6 += 8 ; R8 += 1             ; 下一组
```

`0xFFE01BF0` 的组数为 2。位图扫描直接覆盖任务 1–16。事件队列有独立的槽号与任务号映射。

扫描不到任何就绪位时走事件路径 `0xFFE0096E`：取 `[0x9414]`（队列 head 槽号），任务号 =
槽号 + `[0xFFE01BEE]`(=8) + 1，即槽号 0 对应任务 9，槽号 2 对应任务 11，槽号 9 对应任务 18。

`0x9410` 指向的 `0x9480` 是槽池：`0xFFE0068E` 把 `[R1+4]`（head）当作槽号，读
`buf[head]` 作为下一槽号，再清 `buf[head] = 0xFF`。例如 `head=2`、`buf[2]=0x09` 时，队首对应任务 11，下一项对应任务 18。单次队列快照只能说明当时的顺序。

## 四、启动事件判定

`0xFFEB8C64` 的判定逻辑（`0xFFEB8C64`–`0xFFEB8C7F`）：

```asm
BSR.W  0xFFEB7157
MOV.L  #0x4BE12, R14   ; R2 = 参数字节 0x4BE12
BSR.A  0xFFEC8176      ; 返回 R1
CMP    #1, R1
STZ    #0, R1
BEQ    0xFFEB8C7F      ; 返回 1 → 走“有事件”分支
CMP    #2, R1
BNE    0xFFEB8C82
```

`0xFFEC8176`（约 400 条指令，`0xFFEC8176`–`0xFFEC8779`）返回 0 的路径在
`0xFFEC8777`（`MOV.L #0, R1 ; RTSD`）；非零路径在 `0xFFEC876C`（`MOVU.W R6, R1` 后
`BRA 0xFFEC7CA5`）。它读取的状态位包括：

| 地址 | 含义（按用法推断） |
|---|---|
| `0x4BA63` | 协议/串口状态字节，`>=0x0A` 时清零并调用 `0xFFE97A52` |
| `0x4BE64`、`0x4BE66`、`0x4BE6A`、`0x4BE6B`、`0x4BE6D`、`0x4BE6E`、`0x4BE75`–`0x4BE77` | 事件/超时标志 |
| `0x45062`、`0x45066`、`0x45068` | 16 位计数器，与 `0x258`(600)、`0x32`(50) 比较 |
| `0x3BBD4+6925/6926` | 来自副控的状态字节 |
| MMIO `0x8C041` bit1、`0x8C044` | 外设状态（`0xFFEC8236`、`0xFFEC822B`） |

### 外设访问点

下表给出轮询与调度路径的外设访问地址。

| 地址 | 读取点 | 用途 |
|---|---|---|
| `0x8C02C` | `0xFFF06F73`、`0xFFF06FCB`、`0xFFF06FA5` 等 | 位 5 握手，前面跟软件延时循环 `0xFFF06F62`–`0xFFF06F6D` |
| `0x8C041` | `0xFFEC8236`、`0xFFECA7A0`、`0xFFF038ED` | 事件探测的 bit1 判定 |
| `0x8C044` | `0xFFEC7BD1`、`0xFFEC822B` | 事件探测 |
| `0x8C028`、`0x8C008`、`0x8C048`、`0x8C046` | `0xFFF7FEF0`、`0xFFF80498`、`0xFFF8A1E6` | 串行/DSP 状态轮询 |
| `0x88164` | 写入 | 中断标志清除 |
| `0x88100` bit5 | `0xFFE009BC`、`0xFFE008C7` | 软件触发，前后关/开中断，并写 `0x88168` |
| `0x88166`/`0x88168` | `0xFFE009AE`、`0xFFE009B9` | 写 0 与每任务 16 位值（`0xB1`、`0x3A8`） |

向量 29 的处理函数是 `0xFFE82098`：

```asm
FFE82098  PUSHM R15-R14 ; PUSHM R5-R1
FFE8209C  BSR.W 0xFFE82081
FFE820A1  POPM R1-R5 ; POPM R14-R15 ; RTE
FFE82081  BSR.W 0xFFE82090
FFE82090  R14 = 0x88001 ; BCLR #1, [R14] ; RTS   ; 清外设标志
```

向量 29 的这条路径清除外设标志，尚无证据将其认定为 RTOS 时基。

## 五、轮询返回值

`0xFFEC8176` 的事件返回值由 `0xFFEC793B` 取得，保存在栈帧中，返回时取低 16 位。

```asm
; 0xFFEC8176 尾部
FFEC81A3  MOV.L R1, R7          ; R7 = 0xFFEC793B()
FFEC81A7  MOV.L R7, 4[R0]       ; 存进栈帧 local[4]
...
FFEC8767  MOV.L 4[R0], R6
FFEC876C  MOVU.W R6, R1         ; 返回值 = local[4] & 0xFFFF
FFEC8770  BRA.W 0xFFEC7CA5
```

```asm
; 0xFFEC793B：先看 UI 状态机
FFEC793B  MOV.L #0x403A8, R14
FFEC7941  MOVU.B 72[R14], R14   ; u8[0x403F0]：0 走事件路径，非 0 直接返回 0
FFEC7947  BRA.A 0xFFE97DB5
```

```asm
; 0xFFE97DB5：协处理器 14-bit 采样值（u8[+40] << 7 + u8[+41]）
FFE97DB5  MOV.L #0x4B21A, R14
FFE97DBB  MOVU.B 40[R14], R15   ; u8[0x4B242]
FFE97DBE  SHLL #0x7, R15
FFE97DC0  ADD.UB 41[R14], R15   ; + u8[0x4B243]
FFE97DC3  MOVU.W R15, R1        ; 截成 16 位
```

即 `返回值 = ((u8[0x4B242] << 7) + u8[0x4B243]) & 0xFFFF`。

当 `0x403F0` 非零时返回 0。状态帧接收链为 `0xFFEB7FA1 → 0xFFE96F28 → 0xFFE9742C → 0xFFE974FA`，后者以 `0x4B21A` 为基址复制数据。检查返回值时需同时看 UI 状态和帧内偏移 40、41。零值本身不能证明调度器阻塞。

反汇编按 RX 取指顺序读取。`0xFFEC818C` 是 4 字节 `sceq.b 20[r6]`，访问状态字节。解码样本与对照范围见 [RX 解码校验](rx-decode-audit.md)。
