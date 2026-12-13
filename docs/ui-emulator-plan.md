# ID-52 Firmware UI Emulator 设计方案与实施计划

## 1. 项目定位

本项目定位为 **ID-52 Firmware UI Emulator**（而非通用硬件级板级模拟器），采用 **LLE + HLE 混合模拟方案**：

- **LLE（真实执行）**：使用纯 Python 实现的 Renesas RX（Big-Endian 模式）CPU 模拟器，直接执行原厂 / 汉化后的 `component1.bin` 固件机器码（菜单状态机、字库解码、文本测宽、字形/图标/背景绘制、按键响应、参数校验等）。
- **HLE（高层虚拟化）**：通过**函数级 Hook** 与选择性 MMIO 桩，虚拟化射频收发、DSP、音频编解码、电池/GPS/信号强度等无线电外设状态，以及 RTOS 调度与时钟同步原语。
- **技术栈**：全流程保持 **Python**（不引入 Rust/WASM，不追求极限主频），优先保证**指令语义准确、可调试性强、与现有 `tools/id52.py` 及 `tests/` 无缝集成**。

---

## 2. 架构设计

```
+-------------------------------------------------------------------+
|                 ID-52 Firmware UI Emulator (Python)               |
|                                                                   |
|  +---------------------------+    +----------------------------+  |
|  |   RXv3 CPU Core (BE/MDE0) |<-->|   Function Hook Dispatcher |  |
|  |   R0(SP)..R15, PC, PSW    |    |   ADDR -> Python Handler   |  |
|  +-------------+-------------+    +-------------+--------------+  |
|                |                                |                 |
|                v                                v                 |
|  +---------------------------+    +----------------------------+  |
|  |        Memory Bus         |    |   Virtual Peripherals /    |  |
|  |  - RAM (0x00000000..)     |    |   HLE Services             |  |
|  |  - ExtFlash (0x05000000)  |    |   - Virtual Display (FB)   |  |
|  |  - MMIO / High RAM        |    |   - Virtual Keypad / Dial  |  |
|  |  - ROM (0xFFE00000)       |    |   - Virtual Radio State    |  |
|  |    (BE data / addr^3 insn)|    |   - Virtual Clock / RTOS   |  |
|  +---------------------------+    +----------------------------+  |
+-------------------------------------------------------------------+
```

### 2.1 已确认的固件内存与字节序模型（ID-52E 1.27）

基于 `build/127/manifest.json`、`tools/_id52/unpack.py` 与 `docs/evidence/p1-menu-callchain-1.27.md`：

1. **架构与字节序**：
   - Ghidra 12.0 识别为 `RX:LE:32:RXv3`，实际硬件运行于 **RX Big-Endian 模式（`MDE = 0`）**。
   - **数据读写**：ROM、RAM、ExtFlash 均为 **Big-Endian**（如复位向量 `0xFFFFFFFC` 为 `0xFFFFE281`，调色板 `0xFFE41790` 为 BE16）。
   - **取指令（Instruction Fetch）**：在 Big-Endian 模式下，固件镜像中的指令流按 32 位字内翻转存放，因此取指令字节时读取 `addr ^ 3`。
2. **关键地址空间**：
   - `0x00000000 – 0x0007FFFF`：主控片内 RAM（含堆栈 `0x00038000` / `0x00040400`、帧缓冲 `0x0000B8DC`、`320x280` stride `0x280`）。
   - `0x00080000 – 0x000FFFFF`：片内外设 MMIO 寄存器区（可按需 Hook/Stub）。
   - `0x00FF8000 – 0x00FFFFFF`：扩展 RAM / 运行时状态区（如 `0x00FF8002` 系统语言解码模式、`0x00FFA7C3` 渲染全局标志）。
   - `0x05000000 – 0x05FFFFFF`：外部 Flash（`component4.bin`，16 MB，含 Bank 0–3 图像、字库点阵）。
   - `0xFFE00000 – 0xFFFFFFFF`：主控程序 ROM（`component1.bin`，2 MB，入口 `0xFFFFE281`）。

### 2.2 函数级 Hook 与调用约定（CC-RX）

- **传参**：`R1–R4` 传递前 4 个参数，其余参数压栈。
- **返回值**：`R1`（或 `R1:R2`）。
- **寄存器保护**：Hook 处理函数返回时（模拟 `RTS` 从 `[SP]` 弹出返回地址并恢复 `SP += 4`），仅修改 `R1`（及约定的 scratch 寄存器），严格保留 callee-saved 寄存器（`R6–R13`）。

### 2.3 启动策略

1. **Direct Call / UI Boot（P0–P2）**：直接初始化必要 RAM 与堆栈，从已知渲染或 UI 入口（如 `0xFFF11063`、`0xFFF121D7`）启动，快速验证 CPU 精度与单页显示。
2. **Controlled Cold Boot + Snapshot Boot（P2–P5）**：从复位向量 `0xFFFFE281` 启动，Hook 跳过外设等待循环与射频/DSP 握手，待 RTOS 与全局 RAM 初始化完成、进入 UI 主循环前导出内存+寄存器快照，后续秒级恢复。

---

## 3. 实施阶段（P0–P6）

| 阶段 | 主要工作 | 验收标准 |
|---|---|---|
| **P0** | Python RX 内存总线、指令解码与执行引擎、Hook 调度器 | 在纯 Python 下运行固件 `pixel_writer` (`0xFFF11063`)，输出帧缓冲与 Ghidra P-Code 结果一致 |
| **P1** | 用 Python 引擎跑通固件 `DrawText` (`0xFFF121D7`) 与 `0xFFF10FAE` 整链，替代外部 Ghidra 依赖 | 无头模式生成 320×280 菜单文本帧，通过 `tests/` 像素比对 |
| **P2** | 逆向复位初始化链（`0xFFFFE281` 起）、RTOS 任务调度与全局 RAM 初始化（如 `0xFF8002`） | 受控 Cold Boot 到达 UI 任务入口并导出可恢复快照 |
| **P3** | 逆向按键输入队列、长/短按与旋钮事件、菜单状态机主循环 | 注入上/下/确认键，真实固件驱动菜单高亮移动与子页跳转 |
| **P4** | Hook 无线电状态查询与 RTOS 定时/消息服务，构建虚拟硬件状态面板 | 模拟低电量、FM/DV、S 表、GPS、发射态等 UI 场景 |
| **P5** | 补齐外设/配置持久化桩，兼容原厂与汉化修改版固件 | 不同版本/补丁固件无需手工改地址即可运行 |
| **P6** | 自动化菜单遍历、截图回归、异常/缺字/超宽检测 | 接入 `tools/id52.py` 与 CI 测试，自动巡检全量汉化界面 |
