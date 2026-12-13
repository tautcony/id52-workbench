# P2：Bank 1 更新选择与回滚模拟

## 范围

使用官方 ID-52E 1.27 原包、当前 `build/zh/52E127-zh-proto-verify-only.dat`，以及字体 0/3/4 完整资源运行静态更新模型。路径依据固件更新逻辑的逆向记录和 DAT 容器编解码器；不写入设备，也不序列化 `3.32` 候选包。

```sh
python3 tools/id52_update_check.py \
  --resources build/zh/component4.patched.bin \
  --glyph-map build/zh/glyphs.json
python3 -m unittest discover -s tests -p 'test_update_check.py' -v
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

## 限制

以上是固件静态分析与 Python 内存状态模型，不代表设备更新、NOR 擦写时序、断电中断、实机启动或恢复已验证。当前 verify-only DAT 仍不可用于刷机。
