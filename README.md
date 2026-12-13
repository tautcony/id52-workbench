# ID-52E 1.27 简体中文离线汉化

本项目使用仓库内的官方 `52E127.dat`，在日文显示分支写入简体中文。当前词表有 409 条译文，构建写入 423 个文本槽，并对写入结果逐条解码、测宽和检查字形。

**生成的 DAT 仅用于离线回读，不能刷机。** 包内 Bank 1 版本仍为原厂 `3.31`，同版本更新会跳过这一资源区。实机显示、升级和恢复均未验证。

## 修改译文并构建

编辑 [全量简体中文词表](wordlists/zh_cn_menu.json) 中的 `translations`。键是固件日文原文，值是中文译文。空值或缺项会保留原文。译文需容纳在原文本槽中，菜单正文区的宽度上限为 296 px。

从仓库根目录执行。构建使用 Python 3.10 或更新版本及 Pillow，本轮使用 Pillow 12.3.0。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install Pillow==12.3.0
python tools/id52.py build --verify
```

命令直接读取原厂 DAT，生成文案清单、写回译文、装包并校验。编辑后重跑最后一条命令即可。

| 产物 | 用途 |
|---|---|
| `build/zh/menu_catalog.json` | 原厂页面、设置项和选项记录 |
| `build/zh/menu/wordlist.md` | 逐条复核原文、译文和写回状态 |
| `build/zh/menu/build.json`、`verify.json` | 写回槽位、跳过原因、回读与测宽明细 |
| `build/zh/menu/glyphs.json` | 汉字码位及字体 0、3、4 的字形记录 |
| `build/zh/menu/52E127-zh-full-verify-only.dat` | 离线回读包 |

## 单页预览与逆向验证

SET > Display 首屏有独立的[单页词表](wordlists/zh_cn_display.json)。单页复现会生成英、日、中文对照图 `build/zh/page_en-jp-zh_splice.png`，并用 Ghidra 执行固件的文字绘制路径。它使用 Pillow、Ghidra 12、RX 扩展与 JDK 21。将 `analyzeHeadless` 加入 PATH，或通过 `GHIDRA` 指定其路径。

```sh
python tools/id52.py preview
```

`tools/id52.py` 是唯一的 Python 命令入口。运行 `python tools/id52.py --help` 查看全部命令，用 `命令 --help` 查看参数。实现位于 `tools/_id52/`，Ghidra 直接加载的 Java 脚本位于 `tools/ghidra/`。

离线测试入口是 `python -m unittest discover -s tests`。依赖单页产物或官方截图的用例在相应输入缺失时跳过。

当前结果见[验证报告](REPORT.md)。拆包、装包、反汇编与补充复现命令见[逆向操作手册](docs/ID52-固件逆向-操作手册.md)。
