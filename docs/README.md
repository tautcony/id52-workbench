# 文档目录索引

`docs/` 按**文档类**（指南、架构与硬件分析结论）和**证据类**（逆向取证、原始反汇编与校验审计）两层组织。

## 一、文档类

### 1. 指南与架构（`docs/`）
- [仿真控制台与 MCP](emu-console.md) — 启动、限速、输入队列和子系统操作
- [manual.md](manual.md) — ID-52A/E 固件汉化与虚拟机操作手册（工具用法、DAT 容器格式、字库与写回约束）
- [默认输出目录](manual.md#输出目录) — 构建、预览、分析和运行目录的用途与覆盖参数
- [architecture.md](architecture.md) — 虚拟机架构说明（会话装配、冷启动流程、虚拟时间调度与各硬件抽象内部逻辑）
- [app-dev-guide.md](app-dev-guide.md) — ID-52E 多应用二次开发与 App Hub 架构规划指南
- [sd-app-dev-guide.md](sd-app-dev-guide.md) — ID-52E microSD 动态应用（`.APP` / ABI v1）开发、打包与验证手册
- [sd-loader-freeze.md](sd-loader-freeze.md) — sd_loader 首次发布冻结方案、问题复现与验收条件

### 2. 硬件与外设分析结论（`docs/hardware/`）
- [运行目录与物理存储](hardware/storage.md) — DAT 转换、芯片映射、FACI 擦写、全设备 ROM/RAM 地址映射与 App Hub / SD Loader 资源规划
- [rx-cpu.md](hardware/rx-cpu.md) — RX 主控 CPU 核心（`IC1: R5F571MLDDBG`，`RxCpu`/`rxops`/`HookManager`）与内存总线（`MemoryBus`）
- [boot.md](hardware/boot.md) — 原生冷启动、早启动代码 Flash 空白检查、双接收链路与五版本实测校验
- [onchip-peripherals.md](hardware/onchip-peripherals.md) — 片内基础外设（`SYSTEM`、`ICU`、定时器、`GPIO`）与五版本中断向量表
- [lcd-controller.md](hardware/lcd-controller.md) — 并行 LCD 控制器（`DS12`，ST7796S）与五版本总线协议
- [subcpu.md](hardware/subcpu.md) — Sub-CPU 协处理器（`IC2: STM32L051R8H6`，`3.02-E00`）5 线同步串行协议与 53 字节状态帧
- [side-keys.md](hardware/side-keys.md) — 1.27 侧键输入、诊断函数、ADC 对照与复现命令
- [peripheral-audit.md](hardware/peripheral-audit.md) — 外设覆盖清单、MMIO 审计命令及 1.27 按键对照
- [roadmap.md](hardware/roadmap.md) — 尚未实现的硬件抽象组件分析、缺失功能与分阶段实施路线图
- [sd-card.md](hardware/sd-card.md) — SDHI 模型与写回行为、总线定位实验、镜像与快照验收、[开机图与并行 NOR](hardware/sd-card.md#opening-picture)
- [external-peripherals.md](hardware/external-peripherals.md) — 外部外设与板级总线协议（I2C EEPROM、外部 RTC、SCIFA10 SPI Flash、SCI1 DSP、按键、ADC、音频）
- [anti-brick.md](hardware/anti-brick.md) — ID-52A/E 防刷死可行性分析、三档方案对比与 Phase 0 全存储 Dump 规划

## 二、证据类（`docs/evidence/`）

### 1. 解码审计与系统逆向
- [ID-52 实机存储转储](evidence/real-dump.md) — EEPROM 校准表读写与台站记录、Data Flash 擦除周期、双区代码与 NOR 差异
- [ID-52 1.27 校准字段逐项对照](evidence/calibration-fields.md) — 187 个调整项的 ROM 标签、预设、EEPROM 地址和实机差异
- [ID-50 1.05](evidence/id50-dat.md) — 两段 DAT 解码与兼容边界
- [ID-50 与 ID-52 语音音频格式与汉化分析](evidence/speech-audio.md) — ID-50（AMBE-2400）与 ID-52（Bank 2 IMA ADPCM）编码格式、512 项词表、首尾底噪取证与语音替换可行性
- [DAT 尾部 RSA 签名](evidence/dat-signatures.md) — ID-52 PLUS 与 ID-50 末尾签名布局、公钥和覆盖范围
- [ID-52E PLUS 1.13 屏保与频谱模式静态证据](evidence/id52plus-screensaver-scope.md) — `Screen Saver`、`Scope Mode (VFO/CALL)`、`Memory Scope` 的菜单表、设置 ID、分发代码与未决项
- [ID-52E 1.27 Screen Saver 模拟器实验](evidence/screensaver-127.md) — 补丁构建、菜单索引、计时和画面复现
- [ID-52E 1.27 Memory Scope 模拟器实验](evidence/memory-scope-127.md) — 分组信道、逐槽频率、QUICK 菜单与 VFO 对照
- [rx-decode-audit.md](evidence/rx-decode-audit.md) — RX 指令解码器对照校验（以 `rx-elf-objdump` 为基准）
- [rtos-task-model.md](evidence/rtos-task-model.md) — 1.27 固件 RTOS 任务模型与调度逆向记录

### 2. 汉化与界面逆向证据
- [menu-catalog.md](evidence/menu-catalog.md) — 全量界面文案三层结构、清单统计、词表与字形注入
- [font-baseline.md](evidence/font-baseline.md) — 9 套原厂字体空间占用、字符集构成、点阵地址与视觉样张基线
- [menu-text-callchain.md](evidence/menu-text-callchain.md) — 菜单文本调用链与语言模式字节静态证据
- [menu-text-disasm.txt](evidence/menu-text-disasm.txt) — 文本绘制链路原始反汇编输出

## 三、归档（`docs/archive/`）

- [从 HLE 迁移到硬件模型的原始方案](archive/vm-hardware-model-plan.md) — 早期故障现场、阶段目标和当时的验收条件
- [bank1-update-check.md](archive/bank1-update-check.md) — 早期 Bank 1 更新选择与回滚静态模拟
- [display-coordinates.md](archive/display-coordinates.md) — 早期无图标设置行坐标证据与官方截图字形匹配
- [display-items.md](archive/display-items.md) — 早期 `SET > Display` 单页原型词条偏移依据
- [menu-background.md](archive/menu-background.md) — 早期无图标设置菜单底图与滚动条证据
