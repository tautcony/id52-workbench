# RX 解码器对照校验（binutils `rx-elf` 作为基准）

以 GNU binutils 2.43.1 的 `rx-elf-objdump` 为外部参照。52E 1.27 执行样本中，22,461 个可对齐的指令起点在长度和助记符语义上均一致。另有 8,825 个起点无法在线性扫描结果中对齐，未计入一致项。

固件：`build/127/component1.bin`（SHA-256 `75bee0f8cd4ee512d83a22c27ad9d9881ac40e5c4abab40137bcb2902783a1ad`）。

## 一、基准工具

缺少 RX 目标支持时可在本地编译 binutils。
工具链放在 `build/toolchain/`（`build/` 已在 `.gitignore` 里，属本机工具，不入库）：

```sh
cd build/toolchain
curl -O https://ftp.gnu.org/gnu/binutils/binutils-2.43.1.tar.xz
tar xf binutils-2.43.1.tar.xz && mkdir rx-build && cd rx-build
AR=/opt/homebrew/opt/llvm/bin/llvm-ar RANLIB=/opt/homebrew/opt/llvm/bin/llvm-ranlib \
  ../binutils-2.43.1/configure --target=rx-elf --with-system-zlib --disable-nls --disable-werror \
  --disable-ld --disable-gas --disable-gprof --disable-gprofng --disable-sim --disable-gdb \
  --disable-libdecnumber --disable-readline
make -j8 MAKEINFO=true all-bfd all-opcodes all-libiberty
```

已经编好时可跳过上面整段，直接用 `build/toolchain/rx-build/binutils/objdump`；
要重新构建，请在 `build/toolchain/rx-build` 里重新 `configure`（构建目录记录了绝对路径，整体搬动后
不能增量 `make`，但已链接好的 `objdump` 可以照常运行）。

macOS/arm64 上要注意两点，否则链接会失败：

1. 必须用 `llvm-ar`（Xcode 的 `ar` 生成的成员不满足 8 字节对齐，`ld` 会拒绝）；
   交叉编译器生成的 `libtool` 里 `AR`/`RANLIB` 是写死的，需要一并改成 `llvm-ar` / `llvm-ranlib`。
2. 加 `MAKEINFO=true`，否则缺 `makeinfo` 时会在文档目标上中断。

产物只需要一个：`binutils/objdump`。

## 二、指令字节序

固件按 RX 的 MDE=0 存放：指令按 32 位字整体翻转（取指等价于 `addr ^ 3`）。
所以先把整片镜像按 4 字节分组翻转，得到线性小端镜像，再交给 `objdump -EL`：

```sh
python3 - <<'EOF'
from pathlib import Path
rom = Path("build/127/component1.bin").read_bytes()
Path("build/toolchain/c1_rx.bin").write_bytes(
    b"".join(rom[i:i+4][::-1] for i in range(0, len(rom), 4)))
EOF

./build/toolchain/rx-build/binutils/objdump -D -b binary -m rx -EL --adjust-vma=0xFFE00000 \
  --start-address=0xFFEC818C --stop-address=0xFFEC8190 build/toolchain/c1_rx.bin
```

## 三、比对方法

执行样本按以下方式比对。

1. 跑 2M 步，记录**真实执行过**的 PC（比线性扫描可靠：数据表不会混进来）；
2. 用 `objdump` 线性扫描整片 ROM，解析每条指令的起始地址与长度；
3. 对每个执行过的 PC 比较长度与助记符。

线性扫描在数据表处会失步，所以“参考里查不到”的地址单独计数，不计入差异；出现可疑差异时，
再用 `--start-address=<pc>` 从该地址单独解码确认。

仓库内可用 `uv run --locked python -m unittest tests.emu.core.test_cpu_decode` 复核固定编码样本。该测试与全量执行轨迹的统计范围不同。

## 四、结果

```text
executed distinct PCs: 31286 after 2060000 steps
reference instruction starts parsed: 440132
compared: 22461, reference missing (data/desync): 8825, mismatches: 0
```

- **指令长度差异：0**。执行流没有因为解码错误而错位。
- **助记符语义差异：0**。剩余的差异只是写法不同，例如
  `BLTU.B`↔`bnc.b`、`BGEU.B`↔`bc.b`、`ADD.L`↔`add`（binutils 省略尺寸后缀）。

## 五、指令编码与语义

| 取指字节 | GNU RX 解码 | 核对重点 |
|---|---|---|
| `FC D1 60 14` | `sceq.b 20[r6]` | 4 字节内存写入。启动轮询中 PC 为 `0xFFEC818C`，下一条位于 `0xFFEC8190` |
| `FC 4B E6` | `stz r14, r6` | Z 置位时将 R14 写入 R6 |
| `FC 4F E6` | `stnz r14, r6` | Z 清零时将 R14 写入 R6 |
| `FD E5 03` / `FD E0 F1` | `bmeq #5, r3` / `bnot #0, r1` | 位号和条件码分开解码，`cc=0xF` 表示 BNOT |
| `FD D1 60` | `shll #17, r6, r0` | 三操作数移位，立即数范围覆盖 16 至 31 |

## 六、局限

- 只覆盖“执行过”的指令。未走到的代码（例如 UI 主界面分支）还没有基准证据。
- `component1.bin` 之外的 ROM 区域、以及运行时自修改的代码不在比对范围内。
- 浮点指令只按模拟器已实现的子集比对，FPSW 语义未验证。
- 线性扫描遇到数据表会失步，`reference missing` 的 8825 个地址就是这类情况，需要时按地址单独解码。

## SD 应用加载器的 CRC32 指令

加载器在 `ST_LOAD_APP` 阶段检查包头及载荷 CRC32，校验通过才调用 `on_enter`。浏览目录只读取版本信息。标准文件头首字节为 `0x49`，与初值 `0xFFFFFFFF` 异或得到低字节 `0xB6`，第二次位循环执行多项式异或。

`xor #0xedb88320,r1` 的 GNU RX 编码为 `fd 70 d1 20 83 b8 ed`。负例 `74 d1 20 83 b8 ed` 的开头为非法编码，CPU 抛出 `RxTrap`。以下测试分别检查汇编输出、CPU 拒绝非法编码及加载器与 zlib 的一致性。

```sh
uv run --locked python -m unittest tests.tools.apps.test_rx_asm.TestRxAsm.test_xor_immediate_gnu_rx_encodings tests.emu.core.test_cpu_decode.TestRxCoreOps.test_reject_invalid_short_tst_xor tests.tools.apps.test_sd_loader.SdLoaderTests.test_crc32_update_matches_zlib
```

完整固件对照使用 52E 1.27、`sd_loader` 与 `app_info`、测试 EEPROM 和仅含 `HELLO.APP` 的 FAT16 镜像。冷启动 6500 ticks，按 MENU、RIGHT × 10、ENT 进入列表，再按 ENT 启动，UP 使计数从 0 变为 1，V_MHZ 返回列表。状态依次为 2、4、4、2。状态地址取决于模块组合，见[加载器兼容性与验证](../sd-loader-freeze.md)。
