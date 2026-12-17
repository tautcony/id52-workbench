# 仿真控制台与 MCP

从仓库根目录启动原厂 1.27 并打开 [控制台](http://127.0.0.1:8520)。默认暂停，点击「连续运行」开始。

```sh
uv run --locked --isolated --python pypy3.11 id52-emu --dir build/127 --icf 52_JPN_250909.icf --port 8520
```

总览显示仿真时间、实际经过时间和本轮倍率。电源可分别设置电池类型、电池电压、外部连接及外部电压，固件有[周期采样延迟](hardware/subcpu.md#5-运行中切换电源固件-127)。显示、音频、CPU、中断定时、GPIO、ADC、副控、时钟、内存和存储分别有独立面板。RAM 读取限 1–4096 字节，跳过 MMIO。模拟输入可调，固件输出用于观察。

## 时间与输入

- 实时限速默认开启。每个 tick 代表 1 ms。调度按单调时钟的绝对截止时间放行 5 ms 批次，先等够时间再执行。单次采样有批次和执行耗时造成的滞后。短暂迟到时相邻批次最少间隔 4 ms，逐步恢复进度。落后超过 250 ms 时丢弃积压，避免长时间挂起后集中补跑。
- 本轮倍率为本轮仿真毫秒数除以本轮实际毫秒数，含等待和 I/O。暂停冻结统计，重新运行或切换限速重新计时。主机吞吐不足时倍率会低于 1。关闭限速后按主机性能运行。
- 按键与旋钮只排队，按下和松开各占一个事件，按键队列最多 64 个事件。普通点击最短 70 ms。暂停时可用 +0.1 秒、+0.5 秒或 Shift + →（1 ms）推进。连续运行时手动推进会被拒绝。浏览器和 MCP 共用同一个运行时钟。
- 回归命令为 `uv run --locked python -m unittest tests.test_emu_stream tests.test_emu_monitor`。其中用模拟时钟每 100 ms 注入一次 8 ms 停顿，检查每次调度均未超前且 10 秒没有累计漂移。

## MCP

MCP SDK 随项目安装。将 MCP 客户端的工作目录设为仓库根目录，使用 stdio。连接上面已运行的实例可用以下配置。

```json
{
  "mcpServers": {
    "id52": {
      "command": "uv",
      "args": ["run", "--locked", "id52-emu", "mcp", "--port", "8520"]
    }
  }
}
```

也可让客户端直接启动模拟器和 Web 控制台，选择空闲端口。

```sh
uv run --locked --isolated --python pypy3.11 id52-emu --mcp --dir build/127 --icf 52_JPN_250909.icf --port 8520
```

用 `inspect_device("overview")` 检查运行状态，`set_realtime(true)` 开启限速，`control("run")` 运行。用 `inspect_device("subcpu")` 查询按键名，`press_key("MENU")` 和 `turn_encoder("DIAL", 1)` 排队输入。暂停时可用 `control("tick", 300)` 推进 300 ms 后用 `screen()` 取 PNG。用 `read_memory("0x403DC", 3)` 读取电池与 DC 采样。可写入的外设工具还有 `set_power`、`set_gpio`、`set_adc`、`set_rtc`。
