# P2：更新选择、字体 0 资源与原包恢复

## 范围与方法

使用本地 ID-52E 1.27 原包、`build/zh/52E127-zh-proto-verify-only.dat` 和可选的完整字体 0 component4 资源执行静态/内存模拟。更新版本选择、NOR Bank 1 边界、主控审计标记和 staging 逻辑依据[更新路径逆向记录](https://github.com/grayhex/ID52Mod/blob/a7803967f0d613e22f176d7c25ae0ab36b7714e1/docs/reverse-engineering/firmware-update.md)。模拟器用仓库的 DAT codec 将候选在内存重封装并回读；不写出候选 DAT，不执行硬件操作。

复核命令：

```sh
python3 tools/id52_update_check.py
python3 tools/id52_update_check.py \
  --resources build/p1_font0/component4.patched.bin \
  --glyph-map build/p1_font0/glyphs.json
python3 -m unittest discover -s tests -p 'test_update_check.py' -v
```

## 观察结果

原包 SHA-256 为 `e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce`。当前 verify-only 原型的 Bank 1 内容相对原包有 1,136 个字节不同，但字段 5 和 component4 Bank 1 版本标记仍为 `3.31`；设备上也是 `3.31` 时更新器清除此 bank 的 dirty flag，模拟显示这些资源会被跳过。当前 component1 的 Bank 1 审计标记与 component4 标记一致，因此仅看该启动版本检查不会揭示被跳过的数据。

使用现有字体 3/4 原型资源并把 Field 5、component1 Bank 1 审计标记、component4 Bank 1 marker 联动到 `3.32`，内存候选可通过编码/解码回读、更新选择、最低版本门槛和标记一致检查。副控、DSP 存储流保留原始字节，主控 boot block 不变；应用原厂包后四组件逐字节恢复。单独的 3/4 原型数据在模拟中更新/恢复各涉及 4 个不同的 Bank 1 扇区。

再以 `build/p1_font0/component4.patched.bin` 替换候选的完整 component4。脚本验证其与原包相比的改动都在 Bank 1 内（Bank 1 共 1,755 个不同字节，Bank 1 之外 0 字节不同），`build/p1_font0/glyphs.json` 的码位映射与 `build/zh/glyphs.json` 完全相同，并在字体 0 中为所有映射码位找到非空字形。该内存候选重封装回读一致；Bank 1 安装 mask 为 `0x04`，主控 Bank 0/1 marker 检查通过，原厂包回滚后四组件完全相同。安装和恢复各有 5 个内容不同的 Bank 1 扇区：`0x66`–`0x69` 与 marker sector `0x77`。

负例将已安装 marker 错置回 `3.31` 后再使用原厂包恢复；同版本比较会跳过 Bank 1，资源仍与原包不同。这验证模拟器能够发现错误版本标记造成的恢复跳过。

## 限制

这些结果来自固件静态分析与 Python 内存模型，不代表实机刷写、NOR 擦写时序、掉电过程或硬件启动行为。特别是主控 staging bank-copy 续作与外部 NOR Bank 1 写入中断是不同路径；此处没有模拟断电。字体 0 资源也没有在设备上显示验证。
