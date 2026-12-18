# 冷启动卡死、IRQ 与任务调度

## 找到代码与断点

```sh
rg -n '_advance_ticks|pending_interrupt|deliver_to|trigger_interrupt' emu/runtime/session.py emu/hardware/onchip/icu.py emu/core/cpu.py
```

在设备置请求的地方标记向量和 tick，在 pending_interrupt 的返回处记录被选中的向量，再看 deliver_to 和 trigger_interrupt 的返回值。请求有而选择为空就逐个检查屏蔽条件。选择正确却进错入口，检查向量基址、表项字节和实际 PC。入口正确就追 RTE 前后的栈帧。

## 如何解释观测结果

对复位向量、首次设备初始化、首次中断、任务切换和主屏分别记录首次命中 tick。对齐最后相同阶段，从第一个缺失事件逆查。无 Hook 启动验收时关闭会改变寄存器、返回值或 PC 的干预。

重复 PC 时同时采集 tick、退休指令、SP、PSW、等待标志和中断请求。tick 不动先查宿主推进。tick 在走但 CPU 等待时检查事件源、IR、IER、优先级与屏蔽。能进入 ISR 时继续跟到清请求、RTE、恢复的 PC/SP 和被唤醒任务。重复进入同一 ISR 时检查电平重触发。

向量 144 使用基线：

`uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_vector144 --start 1`

固定 1.27 和指定 ICF，tick 3000 注入 VOL +1，到 5500 采样。先核对观测安装时刻，再单独改变冻结或修正项。以正常调度复现最终结果。详见 [启动记录](../../../../docs/hardware/hardware-boot.md)。
