# ID-52 文档索引

## 构建和运行

- [操作手册](manual.md)涵盖固件选择、汉化、模块合包、校验与模拟器启动。[输出目录](manual.md#输出目录)列出产物路径和覆盖参数。
- [模拟器控制台与 MCP](emu-console.md)说明如何操作面板、控制时间、注入输入与读取设备状态。
- [运行目录与存储映射](hardware/storage.md)列出 DAT 组件、芯片镜像、持久化行为和 App Hub 的 ROM、RAM 分配。
- [模拟器架构](architecture.md)汇总固件版本、会话装配、虚拟时间和外设覆盖范围。

## 汉化与应用

| 任务 | 文档 |
|---|---|
| 维护译文、核对写入位置 | [界面清单与词表](evidence/menu-catalog.md) · [原厂字体与汉化字库](evidence/font-baseline.md) |
| 定位语言选择和绘制入口 | [菜单文本调用链](evidence/menu-text-callchain.md) · [原始反汇编](evidence/menu-text-disasm.txt) |
| 开发内置模块 | [App Hub 开发指南](app-dev-guide.md) |
| 开发与验证卡上应用 | [SD 应用格式与 ABI](sd-app-dev-guide.md) · [加载器兼容性与验证](sd-loader-freeze.md) · [NES 应用](evidence/nes.md) |
| 核对屏保与存储频谱 | [52E 1.27 屏幕保护](evidence/screensaver-127.md) · [52E 1.27 Memory Scope](evidence/memory-scope-127.md) · [52E PLUS 1.13 静态证据](evidence/id52plus-screensaver-scope.md) |

## 启动与外设

- [冷启动与串行链路](hardware/boot.md) · [RX 主控与内存总线](hardware/rx-cpu.md) · [RX 指令解码审计](evidence/rx-decode-audit.md)
- [片内外设与中断](hardware/onchip-peripherals.md) · [RTOS 任务与调度](evidence/rtos-task-model.md) · [副控协议与状态帧](hardware/subcpu.md)
- [LCD、背光与指示灯](hardware/lcd-controller.md) · [侧键与 ADC](hardware/side-keys.md)
- [SDHI、镜像与写回](hardware/sd-card.md) · [开机图与并行 NOR](hardware/sd-card.md#opening-picture)
- [外设验证范围和未实现功能](hardware/roadmap.md)

## 机型差异与实机证据

- [ID-50 与 ID-52 板级对照](hardware/id50-id52-boards.md) · [ID-50 1.05 DAT](evidence/id50-dat.md) · [PLUS 与 ID-50 的 DAT 签名布局](evidence/dat-signatures.md)
- [ID-50 与 ID-52 语音格式](evidence/speech-audio.md)涵盖词表、音频编码、播放路径与录音底噪。
- [ID-52 实机转储](evidence/real-dump.md)和[校准字段对照](evidence/calibration-fields.md)列出样机、地址、字段含义与取样范围。
- [固件更新与恢复边界](hardware/anti-brick.md)区分原厂更新机制、硬件接口与未验证的恢复方案。

## 历史归档

归档保留当时的输入、假设与实验条件。当前构建和验证以以上各节为准。

- [HLE 到硬件模型的迁移方案](archive/vm-hardware-model-plan.md)
- [Bank 1 更新选择与回滚模拟](archive/bank1-update-check.md)
- [Display 页坐标](archive/display-coordinates.md) · [词条偏移](archive/display-items.md) · [底图和滚动条](archive/menu-background.md)
