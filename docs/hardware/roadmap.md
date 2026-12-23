# 硬件抽象缺口分析与实施路线图

本文档记录 Icom ID-52 / ID-52 PLUS / ID-50 模拟器尚未实现或仅部分实现的硬件抽象组件、缺失功能、实现效果与分阶段实施计划。实际装配以 [machine.py](../../emu/runtime/machine.py) 和 [models.py](../../emu/runtime/models.py) 为准，设备拓扑与外设覆盖清单见 [模拟器架构](../architecture.md)。

## 一、待实现组件总览

### 1. 仍需联调的硬件链路

| 优先级 | 硬件组件 / 链路 | 物理位置与接口 | 缺失的功能 | 实现后的效果 |
| --- | --- | --- | --- | --- |
| P1 | **USB 控制器与切换开关** | 片上 `USBa`（`0x000D0400`，V94）+ `IC23 TS3USB30ERSWR` + `VBUS` 检测 | 核心寄存器/FIFO/控制与批量传输已实现（`usb.py`）；尚缺外部 VBUS 触发与固件内 USB 菜单（CI-V / 大容量存储）端到端联调 | 宿主机可通过虚拟串口/桥接直接发送标准 CI-V 命令（对接 Hamlib/wfview），或进入 SD 读卡器模式与 USB 菜单验证 |
| P2 | **音频 Codec 控制与麦克风输入链** | `IC25 TLV320AIC3105`（`P80/P82` 控制接口）+ `SSI RX` / `DMAC5` 采集链 | 双页 I²C、`DMAC5` 采集、Voice Recorder 与 Voice TX 录制/回放已验证（`codec.py`）；尚缺 QSO 录音验证 | 补齐 QSO 录音全流程闭环 |
| P2 | **RF 基带解调、亚音与发射调制链** | `ADET/BDET` 解调音频、WFM 广播、`ADC0 ch2–5`（`AWXALT`/`BWXALT`/`ACTCIN`/`BCTCIN`）、`MOD_DATA/CLK/LRCLK` | 收信仅亮 S 表和 BUSY 灯而无解调音频、无 CTCSS/DTCS 亚音静噪与气象警报、PTT 无发射调制输出 | 实现可听收信（FM/AM/WFM 音频混入 `AudioSink`）、亚音静噪与扫描、以及可观测发射调制 |
| P3 | **外接耳麦 / SP-MIC 附件接口** | 耳机/外接麦插孔检测、外接 `MIC_PTT`、音频路由切换 | 插拔检测、外接 `MIC_PTT` 与路由遥测已实现（`accessory.py`）；尚缺线控按键与分离的宿主机内外音频设备 | 完善外接附件独立音频路由与线控行为 |
| P3 | **主板 I/O 扩展器、独立 D/A 与传感器** | `J5↔J303` 的 `IOSTB`/`DASTB`、功放偏置/静噪 DAC、`TTEMP`、充电控制 `PCON1/PCON2` | 频段滤波器与发射功率档位不可观测、动态温度保护与充放电硬件状态机缺失 | 实时观测发射功率档位与滤波器切换，支持高温保护与 ID-52 关机充电全流程验证 |

### 2. 已有模型的能力边界

| 优先级 | 组件 | 当前实现状态 | 缺失的核心能力 | 实现后的效果 |
| --- | --- | --- | --- | --- |
| P1 | **ID-52 运行期 DSP（`IC18 TMS320C5517`）与 D-STAR 数字语音** | 支持 SCI1 状态、DV 头和短消息、AMBE 解码与发射帧捕获 | 语音编码、GPS-A 帧交互与数字静噪 | 验证双向 DV 语音通信 |
| P2 | **蓝牙业务面与音频链路（`IC5 HRM1016`）** | 已实现 `SCI6`、电源/复位联动、基础信息/改名/波特率及 `PROTO_CIV` 接口；`0x0E` 硬编码返回无连接 | 扫描发现、配对/连接状态机、HFP/HSP 音频（`BTAF/BTMIC`）、SPP/BLE 数据透传、VS-3 按键 | 蓝牙菜单完整闭环，宿主机可直接通过蓝牙 CI-V 桥接控制电台或模拟耳机/手机连接 |
| P3 | **Sub-CPU（`IC2 STM32L051R8H6`）深层控制** | 协议级行为模型（53 字节状态帧 + PLL 字节 `8..21` 与蓝牙字节 `36` 监听） | 其余 TX 寄存器（充电/电源门控/杂项）与状态帧保留位语义 | 完整覆盖关机充电、电源门控与板级杂项控制 |

### 3. 片上外设与存储的细部缺口

- **通用 DMAC 引擎（`DMAC0..7`）**：当前仅分散绑定 `DMAC0`/`DMAC2`/`DMAC4`/`DMAC5`，缺乏统一抽象。
- **未绑定寄存器与中断**：`SCI0`（`0x0008A000`，V58）、`GROUPBL0`（`0x00087630`，V110）、`MPC` 引脚复用（`0x0008C11F`/`0x0008C156..158`）、`WDT/IWDT`。
- **外设边界能力**：SDHI 热插拔与写保护切换；GPS 的 `GPS2` 供电、`G_RES` 复位、外接 GPS 与星历/AGPS；FACI 忙时序与锁定位；LCD 硬件背光亮度阶梯与未建模控制命令。

---

## 二、实施路线与进度跟踪

- [x] **阶段 1：ID-52 运行期 DSP 与 D-STAR 数字语音（`dsp_id52.py` + `ambe.py` + 音频/监控接口）**
  - [x] 逆向 ID-52 1.27 固件 `SCI1` DSP 帧格式、命令集、就绪/状态引脚与 D-STAR DV 收发路径（`0xFFED9480..0xFFED9CD4`）
  - [x] 实现 `DspSerial` 运行期请求/响应协议与 DV 模式状态机（`0x02` 状态、`0x04` 42B DV 接收头+CRC-16、`0x08` 慢速数据、`0x03`/`0x07` 发射捕获）
  - [x] 接入 `pymbelib` 9 字节 D-STAR AMBE 解码与 `AudioSink` 混音，支持注入 DV 帧并在 模拟器中的 ID-52 1.27 原厂固件上验证 RAM 呼号/短消息解析与 PCM 输出
  - [x] 补齐单元测试与回归验证（`tests/emu/hardware/board/test_dsp.py` + `tests/emu/hardware/board/test_ambe.py`）
- [/] **阶段 2：片上 USB 控制器（`USBa` `0x000D0400`）与 CI-V / 大容量存储链路**
  - [x] 逆向 ID-52 1.27 固件 USB 初始化（`0xFFF7AD69`）、V94 中断（`0xFFEADE24 -> 0xFFF7A51D`）、大端 FIFO（`CFIFO+3` 等）与 `IC23` 切换引脚（`PORT7.1`）
  - [x] 实现 RX71M/RX64M `UsbController`（`emu/hardware/onchip/usb.py`）寄存器、管道/FIFO、VBUS 插拔、总线复位、控制传输与批量 IN/OUT 桥接，并接入 `machine.py`/`monitor.py`/`snapshot.py`
  - [ ] 进一步定位并联动外部 VBUS 检测触发器与固件内 USB 菜单（CI-V / SD Card 大容量存储）端到端实机联调
  - [x] 补齐 `USBa` 单元测试（`tests/emu/hardware/onchip/test_usb.py`）与文档更新
- [ ] **阶段 3：蓝牙 CI-V 桥接、配对连接状态机与 RF 解调音频/亚音**
  - [ ] 蓝牙扫描/配对/连接状态机与宿主机 CI-V 桥接
  - [ ] `rf.py` 扩展解调音频注入 `AudioSink` 与 `ADC0 ch4/5` CTCSS/DTCS 亚音仿真
- [/] **阶段 4：音频输入链（`DMAC5` + `TLV320AIC3105`）与外接附件**
  - [x] `TLV320AIC3105` 控制寄存器（`PORT8.0/PORT8.2` I2C 双页模型、`emu/hardware/board/codec.py`）与 `DMAC5`/`SSI RX` 麦克风输入注入（`0x0007F000` 4 KiB 环缓冲 + 硬件 DAC/ADC 增益静音联动 + 监控/快照/隔离采集验证）
  - [x] 外接耳麦/手咪插拔检测与音频路由切换（`emu/hardware/board/accessory.py` `SpMicJack`：`J301/J302` 插拔与机身扬声器自动静音、ID-52 Sub-CPU `payload[51].bit1` / ID-50 `PORTB.4` 外接 `MIC_PTT`、`IC37/IC38` `INTMIC`/`MICSW`/`BTMICSW` 实时路由遥测）
  - [x] Voice Recorder 通过 PTT 启停，验证固件主动采集、REC Level 和 SD 卡 WAV。
  - [x] 验证 Voice TX 保存、以及普通录音与 Voice TX 的机内回放。
  - [ ] 验证 QSO 录音。
- [ ] **阶段 5：主板扩展 I/O、传感器与片上细部补完**
  - [ ] 主板 `IOSTB/DASTB`、功放功率/温度/充电状态机与 `SCI0`/`GROUPBL0`/`MPC`/SDHI 热插拔等补完

<a id="probe-audio"></a>
## 三、ID-52 1.27 原厂固件复现

从仓库根目录执行以下命令。探针使用未打补丁的测试夹具与 ICF 转换的 EEPROM，冷启动 6500 ticks。各组从相同快照开始，输入后推进 300 ticks。

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_audio_routes
```

IC25 冷启动收到 106 次 I²C 写入，其中 Page 0 和 Page 1 分别计数 48、52。下表的 ADC 增益按左、右声道排列。松键或拔出手咪后再运行 600 ticks，两组均回到 LINE2，TX LED 熄灭，`0x47665` 清零。

| 输入 | RAM `0x47665` | IC37/38 | TX LED | 输入源 | ADC 增益 (dB) | DAC 左增益 (dB) |
| --- | --- | --- | --- | --- | --- | --- |
| 空闲 | 00 | 0281 | 灭 | LINE2 | 10.5 / 10.5 | 0 |
| 机身 PTT | 80 | 52C0 | 亮 | LINE1 内置 | 10 / 14 | -63.5 |
| 手咪 PTT | 40 | 12C0 | 亮 | LINE1 外接 | 10 / 14 | -63.5 |

**采集条件**。三组在采样点均为 `SSICR=0x9C2B0`、`DMAC5.DTE=0`，按正常调度再运行 10 ticks 均采集 0 帧。恢复采样点快照，显式置位 REN 和 DTE，仅执行 `audio.tick(10)`，才得到 80 帧。DMAC5 寄存器组位于 `0x82140`，源为 `SSIFRDR=0x8A51C`，目的指针从 `0x7F000` 前进至 `0x7F140`。单声道输入 1000 时，空闲每帧为 `0x0D160D16`，两种 PTT 均为 `0x0C5A1394`。CPU 直接读取时模型只保留一个未读立体声字。插孔路由与机身扬声器静音由遥测反映，宿主机仍使用一条混音输出。

**DV**。注入前低 RAM 中没有测试字符串。注入后首次找到 `JA1ABC` 和 `HELLO` 的位置分别为 `0x30D6` 和 `0x40740`。5 帧 AMBE 静音数据经混音器消费 800 个样本。该检查不覆盖屏幕显示和语音听感。两个频段分别计时，共享一条语音解码通道。快照保留待解码帧和已解码 PCM，恢复时重置解码器内部预测状态。

**USB**。仅接入 VBUS 后，`PORT7.1=1`，USBE 和 DPRPU 均未置位，V94 请求计数为 0。控制与批量传输由寄存器级测试覆盖。下一步需跟踪 USB 菜单和板级检测输入是否触发固件初始化 `0xFFF7AD69`。


## 四、Voice Recorder 录音和 REC Level

运行 `uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_voice_recorder`。使用 1.27 未打补丁的测试夹具、ICF 转换 EEPROM 和内存中的 64 MiB FAT32 卡。启动至 11400 ticks，依次按 `MENU RIGHT ENT DOWN ENT ENT PTT`，每键按住 240 ticks，释放后运行 900 ticks。录音页的 PTT 使 `SSICR=0x9C2B3` 并启用 DMAC5。

- PCM 路径经过 `0xFFED8671` 读取 DMAC5 目的指针，`0xFFED86D8/DB` 从每帧前两字节读取左声道。修复前用 1 kHz 测试音即可在 SD 卡 WAV 中找到非零样本，但电平全灰。
- 电平另走 SCI1。收到 DSP 消息 `0x19` 后，`0xFFED9816` 将载荷首字节写入 `0x4D982`，`0xFFED9FB0` 转存到 `0x4D9E8`。固件在 `0xFFEB56B8` 读取、限制在 30 格内并处理衰减和峰值保持。`0xFFE7AE01/05` 把 `0x4BD85/86` 复制到 `0xFF8045/46`，`0xFFF2B096` 据此绘制。单独注入 `04 19 14 1A FF` 时亮 20 格。
- 模型每 40 ms 取增益和限幅后的左声道绝对峰值，按每格 2 dB 估算，变化时通过 SCI1 上报。周期与刻度尚未实机标定。固件自行刷新 LCD。
- 探针分四段注入幅度 0.15 的 997 Hz 测试音，每段 1600 ms，注入前、注入后 1200 和 7800 ticks 的电平依次为 0、27、0。再按 PTT 停止，读取 `/ID-52/VoiceRec` 下的 8 kHz 单声道 16 位 WAV，检查首尾静音和中间波形。截图和 WAV 保存在 `build/probes/127/rec/`。

### Voice TX 保存和两种录音的回放

同一命令加 `--voice-tx`，启动后按 `MENU ENT ENT`，按住 PTT 3000 ticks，开始时注入 2000 ms 的 997 Hz 测试音，松开后再运行 2000 ticks。屏幕保留 `0:02`，SD 卡生成 `/ID-52/VoiceTx/voicetx.wav`，按 ENT 回放。普通录音停止后用 `V_MHZ DOWN ENT ENT ENT` 回放。

- Voice TX 首次建文件时，1.27 在 `0xFFF6E607` 调用 `0xFFEA774F`，比较地址 0 与 `0x4B507` 的内容。两处全零时从 `0xFFF6E60D` 跳到 `0xFFF6E6B6`，跳过打开文件，松键后显示 `--:--`。同一起点只把地址 0 改为 FF 即可保存。ID-52 默认将低 SRAM 首字初始化为全 FF，这是模拟器对未初始化内存的假设，未测量真机上电值。显式 rx-ram 镜像和快照仍按原值恢复。
- 回放时 `0xFFED8332` 读取 DMAC4 指针，`0xFFED838C` 限制每轮最多填 50 帧。旧预算（每毫秒 10000 步、每步 6 个 PCLKB 周期）下约 10 ms 才填一次，赶不上 8 kHz 消耗，输出重复 1024 帧。现将全局指令预算统一提升至每毫秒 15000 步、每步 4 个 PCLKB 周期，保持 `PCLKB = 60 MHz` 不变，回放与普通主循环均可稳定跟上。
- 探针读取模拟器输出左声道，按测试配置的 −4 dB DAC 增益换算 WAV，要求 WAV 全部样本在输出中连续匹配。997 Hz 可检出 1 kHz 会掩盖的整圈重复。普通录音 68720 帧和 Voice TX 21280 帧均连续匹配。该检查止于发送给浏览器的 PCM，未测量宿主声卡。
