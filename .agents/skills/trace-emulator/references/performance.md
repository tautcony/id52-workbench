# 热点定位与快速路径等价性

## 找到代码与断点

```sh
rg -n 'disabled_fast_paths|_batch_poll|_batch_display_blit|remaining -=' emu/core/cpu.py
```

从采样热点进入 run，取实际走到的批处理入口和返回的 skipped。两次从同一快照开始，仅一侧执行 s.cpu.disabled_fast_paths.add("poll") 关闭轮询批处理，LCD 对应 "display_blit"。按累计客体指令数对齐，对首次不同区间缩小预算，定位哪一次跨越了退出或观测条件。

## 如何解释观测结果

先运行 `uv run --locked python -m tools.analysis.profile_emu --help`，分别采样冷启动和稳定空闲。检查热点对应的 PC、调用栈、客体工作量和宿主 CPU 时间。先确认轮询最终能退出，避免加速一个缺失完成信号的死循环。

固定起点和指令预算，逐条执行作参照。在循环中段、行末前后、断点、预算耗尽和挂起中断处比较 PC、寄存器、标志、剩余预算、内存与设备副作用。批量路径跨越可观察事件就缩短批次或退回单步。

历史 LCD 行传输与 RAM 忙等实验按解释器分别预热，交替启停快速路径，取五轮 CPU 耗时中位数。另报完整场景墙钟时间和结果一致性。保持相同限速与观测配置，测量时移除诊断钩子。局部加速比不能外推到整机。
