# 从一个 RAM 字节找到读写它的固件代码

以 ID-50 J1.05 的 0xE9EB 为例。问题是哪些指令写它，哪些指令在写完后读取它，读取结果是否影响分支。若没有实验设备，先用 `uv run --locked id52 runtime 50J105.dat build/probes/50J105/key-study` 创建一次。已有目录不重建。

## 第一次运行只找候选 PC

在稳定阶段短时包裹总线方法。地址使用区间重叠判断，避免漏掉跨过目标字节的宽读写。保留事件次序，原方法只调一次，避免重复读取有副作用的寄存器。

```python
from pathlib import Path
from contextlib import ExitStack
from unittest.mock import patch
from tools.analysis.probe_hw import create_runtime_session

s = create_runtime_session(Path("build/probes/50J105/key-study"), 6500)
target = 0xE9EB
events = []
def watch(name, width):
    original = getattr(s.mem, name)
    def traced(addr, *args, **kwargs):
        if not addr <= target < addr + width:
            return original(addr, *args, **kwargs)
        pc = s.mem.current_pc
        before = s.mem.ram_low[target]
        result = original(addr, *args, **kwargs)
        events.append((s.ticks, s.mem.access_origin, hex(pc) if pc is not None else None,
                       name, hex(addr), before, s.mem.ram_low[target], result))
        return result
    return traced

with ExitStack() as stack:
    for op in ("read", "write"):
        for width in (1, 2, 4):
            name = f"{op}_u{width*8}"
            stack.enter_context(patch.object(s.mem, name, watch(name, width)))
    s._advance_ticks(30)
for row in events[:20]:
    print(row)
```

在仓库根目录直接运行上面的代码块：

```sh
sed -n '/^```python$/,/^```$/p' .agents/skills/trace-emulator/references/watch.md | sed '1d;$d' | uv run --locked --isolated --python pypy3.11 python -
```

## 第二次看指令怎样使用读出的值

实跑时 tick 6500 的读点为 0xFFF41C96，写点为 0xFFF41CCE。先从已知函数入口反汇编，避免变长指令错位。以下截取只适用于该机型已确认的高 2 MiB 应用区。

```sh
mkdir -p build/probes/50J105/key-trace
tail -c 2097152 build/probes/50J105/key-study/rx-code.bin > build/probes/50J105/key-trace/app.bin
uv run --locked id52 disasm --rom build/probes/50J105/key-trace/app.bin 0xFFF41C82 0xFFF41CF8
```

入口把 0xE9C6 放进 R5。37[R5] 正好是 0xE9EB。读到 R4 后，0xFFF41CA1 执行 AND #0xE0，低五位全被丢弃，随后拼入端口值再写回。这个读点只保留旧高位。要找低位消费者，跟踪能保留目标位的掩码、移位、条件跳转或复制目的地。

若只看见自读自写，按成本依次排查：

- 扩展到一次完整输入周期，比较空闲和单引脚变化，先汇总全部事件的不同 PC，避免前 20 行截断。
- `rg -n '_resolve\(|ram_low|SMOV|SSTR' emu/core` 查块传输和直接缓冲访问。在 _resolve 记录覆盖目标的地址范围，再回调用点看实际复制方向与长度。返回缓冲区不等于已经写入。若复制源为 A、目的为 B，就继续跟踪 B + (target - A)。
- 查地址形成方式。搜索 0xE9C6 等结构基址以及指针表；若经寄存器传参，沿调用点跟踪寄存器，检查数据是否在写回前已被转交。没有证据时保留多种解释。
