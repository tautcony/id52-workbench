# ID-52E 1.27 简体中文离线验证报告

## 当前范围

验证输入是官方 ID-52E 固件 [52E127.dat](52E127.dat)，SHA-256 为 `e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce`。当前只处理 SET > Display 首屏：页头“显示设置”、父菜单入口“显示”，以及 Backlight、Backlight Timer、Brightness、Dim Screen、Dim Timer、Brightness (Dim) 六项。菜单记录顺序、指针和官方手册旁证见[词条证据](docs/evidence/display-items.md)。

原型原位替换日文显示分支文本，保留英文原文和原厂 UI 图形、行距、图标、箭头及调色板。8 个文本槽均能容纳，指针归属检查为唯一。其他后续设置项仅保留旧译文记录，不属于本轮构建范围。

**当前包是 verify-only 离线产物，不能刷机。** 原型中的 Bank 1 资源版本仍为原厂 `3.31`；同版本设备会跳过更新。当前没有实机显示、升级或恢复验证。

## 实测

- 词表共 13 个不同汉字。Noto Sans SC Regular 为字体 0、3、4 生成同一组补充码位字形；只使用原厂空闲描述符和点阵空间。完整 C1/C4 对比仅在文本槽和 Bank 1 资源有变化，C2、C3 保持原样。
- 完整菜单图使用原厂 C1/C4 背景纹理、选中条、箭头、行分隔线、颜色和页码；Display 根菜单有 24 个项目，六行一页，首屏计数为 `1/4`，滚动条显示在右侧。标题起点 `(5,3)`，正文行距 40 px，文字矩形角色 `0x579` 的局部区域从 `(4,2)` 开始、宽 296 px。Display 子页本身没有官方实屏图；绝对位置来自同尺寸原厂菜单和固件坐标表，不是设备测量。见[坐标证据](docs/evidence/display-coordinates.md)与[背景证据](docs/evidence/menu-background.md)。
- Font 0 PCode 测宽顺序为标题、六条正文，宽度分别是 `100 / 50 / 125 / 50 / 50 / 125 / 100 px`，都小于 296 px 文本区。PCode 值与 Python 字库查表一致。
- 固件 PCode 逐条执行这七个文本槽并产生 320×280 帧；P1 全帧像素核对通过，4016 个非背景像素与字模点阵重建结果匹配。英文回归 PNG 与基线逐字节相同。图片和复核入口见 [P1 测宽](docs/evidence/p1-measure-summary.txt)、[P1 绘制](docs/evidence/p1-render.txt)。
- 三张 320×280 英文、日文、中文菜单图来自主流程输出，横向拼接为 960×280 的 `build/zh/page_en-jp-zh_splice.png`。非文字区域 72,695/72,695 像素一致；目检确认六行、`1/4` 页码、标题、选中条、箭头和滚动条完整，没有新增 UI 元素。
- TIME SET 官方截图与固件渲染并排图在 `build/zh/time_set_reference_vs_render.png`。对未处理的 PDF 截图，320×280 全屏原始 RGB 精确匹配率为 69.54%，平均每通道差 0.956、最大差 7。PDF 截图颜色经 RGB565 导出模型处理（逐通道清除低位，纯黑/白保留）后，89,600/89,600 像素完全相同；该归一结果与原始 RGB 数值分别记录。SET (2/3) 截图滚动条区域 2,151/2,151 像素完全相同。Display 页面没有对应官方实屏图，不能据 TIME SET 对照宣称实机已验证。
- 全套构建包含 42 项单元测试，均通过。verify-only DAT 成功回读，四组件与输入内容一致；SHA-256 为 `ffcba56cfacf22596817ef8663324112d0c310c6ee7d70fc7aba81728d60678b`。本结果依赖本地构建环境，重生成以当前词表和脚本输出为准。干净工作区若没有官方 TIME SET 截图，主预览仍能生成，但基准验证报告必须保持 `unverified`。

## 更新路径模拟

verify-only 包沿用 Bank 1 `3.31` 标记，修改后的 3747 个资源字节在同版本更新规则下会被跳过。单独将字段 5、主控审计标记和资源 Bank 1 标记联动到 `3.32` 的内存候选，可选择并安装 Bank 1；模型写入 sector `102–105` 和 marker sector `119`，共 5 个 Bank 1 扇区，且与候选差异扇区一致。回滚至原厂包后，四组件逐字节恢复。完整资源验证改动只在 Bank 1，副控和 DSP 保持原样。

这是静态路径及 Python 内存模型结果，不代表实机刷写、NOR 时序、断电恢复或启动验证。细节见 [P2 更新证据](docs/evidence/p2-update-bank1.md)。

## 复核

```sh
PY=python3 bash tools/run_zh_proto.sh
python3 tools/id52_update_check.py \
  --resources build/zh/component4.patched.bin \
  --glyph-map build/zh/glyphs.json
python3 tools/measure_p1.py --row-font 0 \
  --c1 build/zh/component1.patched.bin \
  --c4 build/zh/component4.patched.bin
python3 tools/p1_loop.py
```

构建需要 Pillow；测宽和 P1 帧执行还需要 Ghidra 12、RX 扩展和 JDK 21。完整拆包、装包及反汇编说明见[操作手册](docs/ID52-固件逆向-操作手册.md)。
