# 1.27 固件 RTOS 任务模型与开机阻塞点

本文替换此前“任务 27/28 卡在 `0x20`”的结论。全部地址来自 `build/127/component1.bin`
（SHA-256 `75bee0f8cd4ee512d83a22c27ad9d9881ac40e5c4abab40137bcb2902783a1ad`）的静态
解码与模拟器实测，解码器为 `tools/_id52/emu/rxdis.py`，语义与 `cpu.py` 严格同源。

复现命令：

```bash
uv run --locked python build/dis.py 0xFFE00A84 0xFFE00B25   # 任务表初始化
uv run --locked python build/dis.py 0xFFE0084B 0xFFE009E6   # 调度扫描
uv run --locked python build/state-probe.py                 # 谁写 0x9460 表
uv run --locked python build/who-runs.py 6000000            # 实际切到哪些任务
uv run --locked python build/long-boot.py 30000000          # 长时冷启动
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
| `0xFFE01BD0` | 29 个初始状态字节：全 `0x02`，仅第 9 个（任务 8）为 `0x01` |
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

## 二、任务表是谁写的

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

实测（`build/state-probe.py`，构造期 60 000 步内）：第 33 091–33 946 步之间，`0x9461`
到 `0x947D` 被依次写成 `0x02`，`0x9469` 写成 `0x01`——即 **任务 27/28 在初始化后就是
`0x02`**，不是 `0x20`。

运行期改写状态的只有 4 个 API：

| 函数 | 作用 |
|---|---|
| `0xFFE006AE` | `state[task] = R2`，并清对应就绪位 |
| `0xFFE00739` | `state[task] = 1`，并置对应就绪位 |
| `0xFFE0077E` | `state[task] &= ~R2`，减到 0 时转 `0xFFE00739` |
| `0xFFE007BC` | 调度器：当前任务置 1，再切到目标 TCB |

## 三、调度器只扫两个字节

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

实测每轮只扫 `group=0`、`group=1` 两字节（`build/scan-probe.py` 输出 74 次扫描，全部
`r7=0/1`，`bound=2`），即 **任务 1–16**。任务 17–29 的就绪位写在 `0x9480`/`0x9481`，
这两个字节调度循环永远读不到。

扫描不到任何就绪位时走事件路径 `0xFFE0096E`：取 `[0x9414]`（队列 head 槽号），任务号 =
槽号 + `[0xFFE01BEE]`(=8) + 1，即槽号 0 对应任务 9，槽号 2 对应任务 11，槽号 9 对应任务 18。

`0x9410` 指向的 `0x9480` 是槽池：`0xFFE0068E` 把 `[R1+4]`（head）当作槽号，读
`buf[head]` 作为下一槽号，再清 `buf[head] = 0xFF`。实测 `head=2`、`buf[2]=0x09`、
`tail=3`，即队列里挂着槽 2（任务 11）和槽 9（任务 18），**head 一直停在 2**：任务 11
每次被调度后没有走弹队路径，槽 9（任务 18）因此永远轮不到。

这也能解释为什么任务 18–28 在 1.79M 步被集体置为就绪（`wake`）后仍然不动：它们既不在
被扫描的 2 字节位图内，也无法从卡住的槽池里被取出。

## 四、实测：6M 步只切换过 4 个任务

`build/who-runs.py` 挂 `0xFFE00615`（上下文恢复）统计实际切换目标：

```text
switches: 37
distribution: {9: 20, 12: 1, 26: 1, 11: 15}
states 0x9461..0x9480: 02 02 02 02 02 02 02 02 02 02 00 01 02 02 02 01 02 01 01 01 01 01 01 01 01 02 01 01 02 00 00
bitmap 0x947E/0x947F: 00 00
[0x9410]= 00009480 0x9414..0x9417: 02 03 00 00
```

第 268 724 步之后只剩任务 26 一次、然后长期只有任务 11。任务 18–28 状态全为 `0x01`
（就绪），但对应就绪位在 `0x9480`/`0x9481`（实测 `ff ff`），从不被调度。

这批任务是在第 1 798 216 步被集中唤醒的——同一段代码里对 18…28 连续做
`clear_bits(id,2)` + `wake(id)`，也就是调度器 `0xFFE007F4` 分支（目标状态带 bit1 时先
清位再唤醒）。唤醒之后没有任何路径把它们跑起来。

## 五、开机真正卡在哪

`build/long-boot.py 30000000`（30M 步、2994 次 tick，无任何注入）：

```text
entries {'wait_helper': (1705, 1812655), 'event_probe': (1705, 1812662), 'is_dormant': (3, 1827760)}
flags {'0x4be0a': '0x0', '0x4be03': '0x0', '0x4be05': '0x0', '0x4be10': '0x0', '0x4be12': '0x0'}
fb nonzero 0
```

即：

1. `0xFFEB8C64`（开机轮询）被调用 1705 次，`0xFFEC8176` 同次数，**每次都返回 0**。
2. `0xFFE80A74` 只被调用 3 次（首次 1 827 760 步），不是此前判断的“484 次死等”。
3. 30M 步后帧缓冲仍为 0 字节，从未进入 `0xFFF2B6AA`。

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

在模拟器里这些字节全程为 0，所以返回 0，循环不前进。

## 六、MMIO 侧已确认的握手点

`build/mmio-probe.py` 统计 2.6M 步内的外设读（地址、PC、次数）：

| 地址 | 读取点 | 用途 |
|---|---|---|
| `0x8C02C` | `0xFFF06F73`、`0xFFF06FCB`、`0xFFF06FA5` 等 | 位 5 握手，前面跟软件延时循环 `0xFFF06F62`–`0xFFF06F6D`，共 1808 次 |
| `0x8C041` | `0xFFEC8236`、`0xFFECA7A0`、`0xFFF038ED` | 事件探测的 bit1 判定 |
| `0x8C044` | `0xFFEC7BD1`、`0xFFEC822B` | 事件探测 |
| `0x8C028`、`0x8C008`、`0x8C048`、`0x8C046` | `0xFFF7FEF0`、`0xFFF80498`、`0xFFF8A1E6` | 串行/DSP 状态轮询 |
| `0x88164` | 959 次写 | 中断标志清除 |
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

也就是说向量 29 只是外设应答，不像 RTOS 时基。注入 tick 能让开机任务每次向前挪一步，
但 30M 步内只轮询了 1705 次（tick 2994 次），二者并不同步，时基中断号需要重新确认。

## 七、结论与下一步

- `0x9460` 状态表的写入者已经完全确定：初始化 `0xFFE00A84`，运行期 4 个 API。
- 任务 27/28 的初值是 `0x02`，第 1.8M 步后变 `0x01`，全程没有出现过 `0x20`。
- 卡点不在状态表，而在「就绪但永不被调度」：任务 18–28 的就绪位落在调度循环不扫描的
  `0x9480`/`0x9481`，事件槽池的 head 又卡在槽 2（任务 11）。下一步两条待验证路径：
  1. 找到扫描 `0x9480` 起第二个位图的调度入口（时基中断里尚未定位）；
  2. 找到槽池的弹队者（清 `buf[head]` 并推进 head 的那段代码），看任务 11 为什么不走它。
- 在调度修好之前，`0xFFEC8176` 的输入（`0x4BExx`、`0x4506x`、`0x8C041`/`0x8C044`）
  不可能变化，继续增加步数没有意义。返回值的精确来源见下一节。

## 八、开机轮询返回值的精确来源

`0xFFEC8176` 的返回值不是从 `0x4BExx` 标志位直接算出来的，而是三层转手：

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
FFE97DC0  ADD.UB 41[R14], R15   ; + u8[0x4B243]（旧版 rxdis 误缩放为 164[R14]）
FFE97DC3  MOVU.W R15, R1        ; 截成 16 位
```

即 `返回值 = ((u8[0x4B242] << 7) + u8[0x4B243]) & 0xFFFF`。

实测（3M 步，无注入）：

```text
u8[0x403F0] = 0x00
u8[0x4B242] = 0x00
u8[0x4B243] = 0x00   ->  返回值 0
```

全 ROM 对 `0x4B242` 没有直接引用，唯一写入者是通过 `0x4B21A` 偏移写入的协处理器收包拷贝
`0xFFE974FA`（由 `0xFFE9742C` 解析 `0xFC..0xFE` 串口帧后调用；`0xFFE96F28` 尾部转入 `0xFFE9742C`）。
冷启动 `0xFFEB7FA1` 确实调用了 `0xFFE96F28`，但 `tools/_id52/emu/ui_server.py` 将
`0xFFE96F28` hook 为直接 `ret(0)`，导致 `0x4B21A + 12..52` 全程保持 0、返回值恒为 0，
`0x4BE0A` 的状态机（`0xFFEB8C64` 里 `CMP #1` / `CMP #2`）永远停在 0。

这解释了为什么此前把 `0xFFEC8176` 的返回值硬改成 1 能让循环前进：该函数只是转发这个
计数，把上游补上等价于伪造事件。真正要补的是这个计数器的写入者。

> 上述解码结果已用 binutils `rx-elf` 的 `objdump` 逐条对齐（此前 `rxdis.py` 把
> `0xFFEC818C` 的 `sceq.b 20[r6]` 解成了 `SCEQ.B R6` + 幽灵 `BEQ.S`）。校验方法与
> 其它 4 处修正见 [RX 解码器对照校验](rx-decode-audit.md)。

新增工具：`tools/_id52/emu/rxdis.py`（RX MDE=0 指令解码，与 `cpu.py` 同一套编码）。
`tests/test_emu_rx.py::TestRxDisassembler` 用 3 段已知地址的指令文本 + 20 000 步真实执行流
的长度一致性做回归。
