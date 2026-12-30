# `tools/` 目录结构

`tools/` 按用途分为**运行与构建工具**和**调查、分析与性能工具**两类：

[输出目录表](../docs/manual.md#输出目录)列出各入口的默认落点与路径参数。新增工具共用 [paths.py](analysis/paths.py) 中的构建根目录。

## 运行与构建工具（Runtime / Build）

| 路径 | 用途 |
| --- | --- |
| `tools/id52.py` | CLI 入口脚本 |
| `tools/_id52/` | CLI 子命令实现与固件格式库（`dat.py`、`icf.py`、`pack.py`、`unpack.py`、`runtime.py`、`update.py`、`rxdis.py`、`catalog.py`、`text.py`、`bitmaps.py`、`menu_tiles.py`、`preview.py`、`progress.py`、`display/`） |
| `tools/_id52/build.py` | 兼容转发层，实际实现位于 `tools/apps/zh_cn/` |
| `tools/apps/` | App Hub 与模块化固件补丁/应用包（`app_hub.py`、`bundle_tui.py`、`fw_resolve.py`、`rx_asm.py`，以及 `zh_cn/`、`app_info/`、`sd_loader/`、`game_2048/`、`screensaver/`、`memory_scope/`、`sd_files/`、`storage_dump/`、`nes/`） |

## 调查、分析与性能工具（Analysis / Probes / Profiling）

| 路径 | 用途 |
| --- | --- |
| `tools/analysis/paths.py`、`sd_image.py`、`prepare_fixtures.py` | 公共路径、SD 镜像与测试 fixture 准备工具（被测试、部分 App 及探测脚本共用） |
| `tools/analysis/probe_*.py` | 针对外设、固件逻辑、音频、射频、存储、校准及各应用的动态探测脚本。NES 的加载与画面验证见 [probe_nes.py](analysis/probe_nes.py) |
| `tools/analysis/profile_*.py` | 性能分析与微基准脚本（`profile_emu.py`、`profile_cpu_insns.py`、`profile_hw_peripherals.py`） |
| `tools/analysis/analyze_real_dump.py`、`calibration_fields.py`、`export_pseudoc_skeleton.py`、`extract_font_baseline.py`、`peripheral_audit.py` | 离线转储分析、字段整理、伪代码骨架导出、字体基线提取与外设审计 |
| `tools/analysis/disassembly/*.java`、`tools/analysis/pcode/*.java` | Ghidra 反汇编与 P-code 分析脚本 |
| `tools/analysis/research/` | 字体、P-code 与截图核对辅助模块（`glyphs.py`、`pcode.py`、`screenshots.py`，供 `id52` CLI 的 `screenshot`、`text`、`frame-png` 子命令及单元测试调用） |
