# Bank 1 更新选择与回滚模拟

## 范围

使用官方 ID-52E 1.27 原包（SHA-256 `e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce`）与全量汉化包 `build/zh/menu/52E127-zh-full-verify-only.dat` 运行静态更新模型。路径依据固件更新逻辑的既有公开记录和 DAT 容器编解码器；不写入设备，也不序列化 `3.32` 候选包。

```sh
uv run --locked id52 update check \
  --candidate build/zh/menu/52E127-zh-full-verify-only.dat \
  --resources build/zh/menu/component4.patched.bin \
  --glyph-map build/zh/menu/glyphs.json \
  --prototype-glyph-map build/zh/menu/glyphs.json \
  > build/zh/menu/update-check.json
uv run --locked python -m unittest discover -s tests -p 'test_update_check.py' -v
```

## 模拟结果

- 当前 verify-only 包的 Bank 1 版本字段与 component4 标记仍为 `3.31`，主控审计标记相符，最低版本检查通过；
- 包内与原厂有差异的资源字节全部位于 Bank 1（Bank 1 外差异为 0），副控、DSP 与主控 boot block 均保持原样；同版本更新选择会跳过（`changed_bank1_payload_would_be_skipped = true`）；
- 内存候选将头部字段 5、主控 Bank 1 审计标记和 component4 Bank 1 标记联动到 `3.32` 后，更新会选择 Bank 1，写入 sector `102–106` 与 marker sector `119`，写入扇区列表与候选差异扇区列表完全一致；
- 新增汉字码位在字体 0/3/4 均存在（`mapping_compatible = true`）；
- 回滚至原厂包与恢复路径均选择 Bank 1，四组件逐字节还原；负例（候选标记退回 `3.31`）仍能被检出资源未恢复。

输出见 `build/zh/menu/update-check.json`。

## 限制

以上是固件静态分析与 Python 内存状态模型，不代表设备更新、NOR 擦写时序、断电中断、实机启动或恢复已验证。当前 verify-only DAT 仍不可用于刷机。

Bank 1 更新候选包已通过安装与原厂回滚模拟，命令与产物说明见 [README](../../README.md)。
