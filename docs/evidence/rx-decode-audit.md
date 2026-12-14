# RX 解码器对照校验（binutils `rx-elf` 作为基准）

模拟器与 `rxdis.py` 共用一套手写 RX 解码。此前没有任何外部参照，只能靠“能跑通某条路径”自证。
本文用 **binutils 的 rx-elf 反汇编器**作为基准，对真实执行过的指令逐条比对，并列出据此修正的
5 处解码错误。

固件：`build/127/component1.bin`（SHA-256 `75bee0f8cd4ee512d83a22c27ad9d9881ac40e5c4abab40137bcb2902783a1ad`）。

## 一、基准工具怎么来

Ghidra 12.2 不自带 RX 处理器，LLVM 也没编进 RX 目标，所以直接在本地编一份 binutils。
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

`build/verify-disasm.py` 做三件事：

1. 跑 2M 步，记录**真实执行过**的 PC（比线性扫描可靠：数据表不会混进来）；
2. 用 `objdump` 线性扫描整片 ROM，解析每条指令的起始地址与长度；
3. 对每个执行过的 PC 比较长度与助记符。

线性扫描在数据表处会失步，所以“参考里查不到”的地址单独计数，不计入差异；出现可疑差异时，
再用 `--start-address=<pc>` 从该地址单独解码确认。

```sh
uv run --locked python build/verify-disasm.py 2000000
```

## 四、结果

```text
executed distinct PCs: 31286 after 2060000 steps
reference instruction starts parsed: 440132
compared: 22461, reference missing (data/desync): 8825, mismatches: 0
```

- **指令长度差异：0**。执行流没有因为解码错误而错位。
- **助记符语义差异：0**（修正后）。剩余的差异只是写法不同，例如
  `BLTU.B`↔`bnc.b`、`BGEU.B`↔`bc.b`、`ADD.L`↔`add`（binutils 省略尺寸后缀）。

## 五、据此修正的 5 处

| 字节 | 正确（binutils） | 修正前 | 影响 |
|---|---|---|---|
| `FC D1 60 14` | `sceq.b 20[r6]`（4 字节） | `SCEQ.B R6` + 幽灵 `BEQ.S`（3+1） | 少了写内存，凭空多出一次条件跳转 |
| `FC 4B E6` | `stz r14, r6` | `MIN R14, R6` | 语义完全不同：Z 置位时写 0，被当成有符号取小 |
| `FC 4F E6` | `stnz r14, r6` | `MAX R14, R6` | 同上 |
| `FD E5 03` / `FD E0 F1` | `bmeq #5, r3` / `bnot #0, r1` | `BM.0 R3`（按位图解释，条件码表越界） | 位号与条件都错，`cc=0xF` 时是 `BNOT` |
| `FD D1 60` | `shll #17, r6, r0` | `SCCnd R6` | `SHLL #16..#31` 被整段吞掉，移位变成置位 |

其中 `FC D1 60 14` 落在开机轮询函数 `0xFFEC8176` 内部（`0xFFEC818C`）。修正前那份反汇编里
`0xFFEC8190` 之后看起来像“先 CMP 再 BEQ.S”，实际是 `sceq.b 20[R6]` 先写一个状态字节再比较。

`rxdis.py` 里 `SCCnd` 的四种寻址形式（`[Rd]` / `dsp8` / `dsp16` / `Rd`）、`SZNAME` 越界，
以及 `MVFACHI/MVFACLO/MVFACMI` 的编号顺序也一并修正。

## 六、局限

- 只覆盖“执行过”的指令。未走到的代码（例如 UI 主界面分支）还没有基准证据。
- `component1.bin` 之外的 ROM 区域、以及运行时自修改的代码不在比对范围内。
- 浮点指令只按模拟器已实现的子集比对，FPSW 语义未验证。
- 线性扫描遇到数据表会失步，`reference missing` 的 8825 个地址就是这类情况，需要时按地址单独解码。
