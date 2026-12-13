# ID-52E 简体中文离线原型

当前工作只针对仓库中的 ID-52E 官方 1.27 固件 `52E127.dat`。离线原型覆盖 SET > Display 页头、父菜单入口和从 Backlight 起的六条连续设置项。它原位替换对应日文文本，并在原字库空槽中补入汉字字形；原有菜单框、行距、图标、箭头、颜色和英文分支保持不变。

**当前产物仅用于回读与离线验证，不能刷机。** 原型沿用 Bank 1 的原厂版本标记 `3.31`，更新路径会跳过同版本的 Bank 1。实机显示、升级和恢复均未验证。

## 复现

需要 Python、Pillow；固件 PCode 绘制验证另需 Ghidra 12、RX 处理器扩展和 JDK 21。环境准备后，从仓库根目录运行：

```sh
PY=/tmp/id52venv/bin/python
JAVA_HOME=/Library/Java/JavaVirtualMachines/zulu-21.jdk/Contents/Home
PY=$PY JAVA_HOME=$JAVA_HOME bash tools/run_zh_proto.sh
$PY tools/id52_update_check.py \
  --resources build/zh/component4.patched.bin \
  --glyph-map build/zh/glyphs.json
```

脚本会从原厂文本和资源生成英文、日文、汉化三张 320×280 菜单图，并将主流程 PNG 原样拼为 `build/zh/page_en-jp-zh_splice.png`（960×280）。同时生成 TIME SET 官方截图与固件渲染并排图 `build/zh/time_set_reference_vs_render.png`，验证菜单背景、行、标题、箭头、页码和滚动条资源。Display 子页本身没有官方实屏图；它使用原厂 UI 资源和已核对的同尺寸菜单坐标，不能当作设备实测画面。

## 当前验证范围

- 原厂指针记录确认了连续首屏顺序：Backlight、Backlight Timer、Brightness、Dim Screen、Dim Timer、Brightness (Dim)。页头“显示设置”和父菜单入口“显示”另行处理，不计入六条设置项。指针、字符串偏移和手册依据见[词条证据](docs/evidence/display-items.md)。
- 8 个文本槽（页头、入口、六项）均原位容纳；英文分支未改。13 个不同汉字使用同一映射，并为字体 0、3、4 生成字形。补字范围位于 Bank 1。
- 英、日、中文屏的非文字区域逐像素相同（72,695/72,695）；SET (2/3) 官方菜单图的滚动条区域逐像素相同（2,151/2,151）。TIME SET 对照的原始截图像素完全覆盖率为 69.54%（平均每通道差 0.956，最大差 7）；按官方 PDF 的 RGB565 导出低位清零模型比对，89,600/89,600 像素完全一致。两项数值分开报告，不把归一后的结果称为原图逐像素一致。干净工作区缺少官方截图时，主预览仍会生成，报告会标记 `unverified`。
- 固件 PCode 使用字体 0 执行标题和六行文字；七个测宽结果与字库查表一致。另以真实字形点阵重建整张 320×280 帧缓冲，像素逐点核对通过。详见 [P1 测宽](docs/evidence/p1-measure-summary.txt) 和 [P1 绘制](docs/evidence/p1-render.txt)。
- 当前容器回读一致，42 项测试通过。P2 仅为更新选择和恢复的内存模拟，限制见 [P2 证据](docs/evidence/p2-update-bank1.md)。

常用产物在忽略目录 `build/zh/`：`patch.json` 是原位补丁清单，`page_zh_real.png` 是改后文本的离线页面图，`glyphs.json` 是汉字码位表。项目输入和固件分析背景见 [REPORT.md](REPORT.md) 与[逆向操作手册](docs/ID52-固件逆向-操作手册.md)。
