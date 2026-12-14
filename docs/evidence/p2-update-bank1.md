# P2：Bank 1 更新选择与回滚模拟

## 范围

使用官方 ID-52E 1.27 原包、当前 `build/zh/52E127-zh-proto-verify-only.dat`，以及字体 0/3/4 完整资源运行静态更新模型。路径依据固件更新逻辑的既有公开记录和 DAT 容器编解码器；不写入设备，也不序列化 `3.32` 候选包。

```sh
uv run --locked python tools/id52.py update-check \
  --resources build/zh/component4.patched.bin \
  --glyph-map build/zh/glyphs.json
uv run --locked python -m unittest discover -s tests -p 'test_update_check.py' -v
```

## 观察结果

原包 SHA-256：`e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce`。

当前 verify-only 包的 Bank 1 版本字段和 component4 标记都仍为 `3.31`。包内 3747 个资源字节与原包不同，均在 Bank 1；主控、资源标记相符且最低版本检查通过，但同版本更新选择会跳过 Bank 1，因此这些字形不会安装。

内存候选将头部字段 5、主控 Bank 1 审计标记和 component4 Bank 1 标记联动到 `3.32`。模拟结果：

- DAT 编解码回读一致，副控和 DSP 的存储流不变；
- 更新会选择 Bank 1，并写入变化扇区 `102–105` 及 marker sector `119`，共 5 个扇区；写入扇区列表与候选差异扇区列表相同；
- 全部 13 个补充码位存在于字体 0/3/4，资源差异只在 Bank 1；
- 使用原厂包回滚时也会选择 Bank 1，四组件逐字节恢复为原包；
- 负例将候选标记错误退回 `3.31` 后，同版本规则会跳过恢复数据，模型检测到资源仍与原包不同。

完整资源检查显示 component4 相对原包共 3747 字节不同，Bank 1 外差异为 0。副控、DSP 与主控 boot block 均保持原样。

## 全量包的同一模拟

全量汉化包 `build/zh/menu/52E127-zh-full-verify-only.dat`（SHA-256 `4e0b33de2ec3381aa164e19ebb4b7682ff7405930abc27d66cd7f77a516fe001`）重复同一模型，同时指定全量 DAT、资源和码位表：

```sh
uv run --locked python tools/id52.py update-check \
  --candidate build/zh/menu/52E127-zh-full-verify-only.dat \
  --resources build/zh/menu/component4.patched.bin \
  --glyph-map build/zh/menu/glyphs.json \
  --prototype-glyph-map build/zh/menu/glyphs.json \
  > build/zh/menu/update-check.json
```

结论与单页原型一致，规模更大：

- Bank 1 版本字段与 component4 标记仍为 `3.31`，主控审计标记相符，最低版本检查通过；
- 包内 **88,944** 个资源字节与原包不同，全部在 Bank 1（Bank 1 外差异 0），同版本更新选择会跳过（`changed_bank1_payload_would_be_skipped = true`）；
- `3.32` 内存候选会选择 Bank 1，写入 sector `102–106` 与 marker sector `119`，共 **6** 个扇区，写入扇区列表与候选差异扇区列表相同；
- **311** 个补充码位在字体 0/3/4 均存在（`mapping_compatible = true`）；
- 回滚至原厂包与恢复路径均选择 Bank 1，四组件逐字节还原；负例（候选标记退回 `3.31`）仍能被检出资源未恢复。

输出见 `build/zh/menu/update-check.json`。

## 限制

以上是固件静态分析与 Python 内存状态模型，不代表设备更新、NOR 擦写时序、断电中断、实机启动或恢复已验证。当前 verify-only DAT 仍不可用于刷机。

Bank 1 更新候选包已通过安装与原厂回滚模拟。命令见 [README](../../README.md)，结果见 [验证报告](../../REPORT.md)。
