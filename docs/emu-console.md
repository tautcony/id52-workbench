# 仿真控制台与 MCP

从仓库根目录启动原厂 1.27 并打开 [控制台](http://127.0.0.1:8520)。默认暂停，点击「连续运行」开始。

```sh
uv run --locked id52 runtime 52E127.dat build/radio --icf 52_JPN_250909.icf
./emu.sh --dir build/radio
```

仅首次需要转换。文件命名、外部 EEPROM 和 SD 卡覆盖规则见[运行目录与物理存储](hardware/storage.md)。

总览显示仿真时间、实际经过时间和本轮倍率。电源可分别设置电池类型、电池电压、外部连接及外部电压，固件有[周期采样延迟](hardware/subcpu.md#5-运行中切换电源固件-127)。显示、音频、CPU、中断定时、GPIO、ADC、副控、时钟、内存和存储分别有独立面板。RAM 读取限 1–4096 字节，跳过 MMIO。模拟输入可调，固件输出用于观察。

## 数字语音、USB 和音频附件

| 设备树入口 | 操作与观察 |
| --- | --- |
| 板级外设 → DSP / DV | ID-52 选择 A 或 B，填写呼号、短消息和持续时间，可选 CRC 错误及 AMBE 帧，点击“注入来电”。每行填写 6 或 9 字节十六进制数据，最多 150 帧。查看接收剩余时间、最近接收头、混音采样和发射捕获。ID-50 只显示 DSP 状态。 |
| 片内外设 → USB | 接通 VBUS，可触发总线复位并注入 CI-V 十六进制帧。观察 V94、IC23、FIFO 选管、管道字节数和最近 8 次传输的前 64 字节。OUT 表示主机发往设备。设备未配置时仍可测试管道，固件可能不应答。 |
| 板级外设 → 外接附件 | 选择手咪或接入 J302，运行时按住手咪 PTT，观察 TX、麦克风路由与 IC37/38。松开或离开面板结束长按。J301 控制模拟机身扬声器和 EARANT。 |
| 板级外设 → 音频 | 可注入测试音，或导入最长 2 秒的 8 kHz S16LE 裸 PCM，双声道按左右交错。“应用硬件增益”控制模拟器是否使用 IC25 的增益与静音。查看 SSI、DMAC5 和输入队列判断固件是否采集。 |

浏览器麦克风需 HTTPS 或本机安全上下文。在音频面板点击“启用麦克风”并授权，浏览器以 8 kHz 单声道发送至当前模拟器。延迟过高时会跳过输入块。离开面板、断开连接、复位或恢复快照会停止采集。停止后队列内的 PCM 仍可随快照保存，按需点击“清空队列”。

暂停时可以注入数据，固件处理需要推进仿真时间。普通 PTT 不保证固件启用 DMA，详见[1.27 固件验证](hardware/roadmap.md#probe-audio)。

## 时间与输入

- 实时限速默认开启。每个 tick 代表 1 ms。调度按单调时钟的绝对截止时间放行 5 ms 批次，先等够时间再执行。单次采样有批次和执行耗时造成的滞后。短暂迟到时相邻批次最少间隔 4 ms，逐步恢复进度。落后超过 250 ms 时丢弃积压，避免长时间挂起后集中补跑。
- 本轮倍率为本轮仿真毫秒数除以本轮实际毫秒数，含等待和 I/O。暂停冻结统计，重新运行或切换限速重新计时。主机吞吐不足时倍率会低于 1。关闭限速后按主机性能运行。
- 按键与旋钮只排队，按下和松开各占一个事件，按键队列最多 64 个事件。普通点击最短 70 ms。暂停时可用 +0.1 秒、+0.5 秒或 Shift + →（1 ms）推进。连续运行时手动推进会被拒绝。浏览器和 MCP 共用同一个运行时钟。
- 回归命令为 `uv run --locked python -m unittest tests.emu.server.test_stream tests.emu.server.test_monitor_http`。其中用模拟时钟每 100 ms 注入一次 8 ms 停顿，检查每次调度均未超前且 10 秒没有累计漂移。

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
./emu.sh --mcp --dir build/radio --port 8520
```

用 `inspect_device("overview")` 检查运行状态，`set_realtime(true)` 开启限速，`control("run")` 运行。用 `inspect_device("subcpu")` 查询按键名，`press_key("MENU")` 和 `turn_encoder("DIAL", 1)` 排队输入。暂停时可用 `control("tick", 300)` 推进 300 ms 后用 `screen()` 取 PNG。用 `read_memory("0x403DC", 3)` 读取电池与 DC 采样。可写入的外设工具还有 `set_power`、`set_gpio`、`set_adc`、`set_rtc`。

### 读取当前界面

运行总览、HTTP `GET /api/state` 的 `devices.screen` 和 MCP `inspect_device("screen")` 共用同一份只读状态。MCP 返回 `ticks` 和 `screen`，也可从 `inspect_device("overview")` 或按键动作返回值中读取。输入排队后先推进仿真再采样。需要逐像素确认时使用 `screen()`。

解析采用**通用优先、按能力叠加**的两层设计，不依赖指定固件版本或写死的 RAM/ROM 地址：

- **第一层（通用硬件与画面布局，`source: "layout"`）**：适用于所有固件版本、补丁/汉化 ROM 以及全部已仿真机型（ID-52、ID-52 PLUS 320×280 彩色 ST7796S 与 ID-50 128×104 单色屏）。仅从显示可见性、硬件 PLL 调谐频率和 LCD 帧缓冲像素识别：
  - `kind`：`off`、`blank`、`main`、`grid`、`list`、`popup`、`dialog`、`editor`、`detail`、`unknown`。
  - `visible`：模拟器是否允许显示帧；`tuned_hz`：两路接收调谐值（来自硬件 PLL，不保证等同于屏幕数字）。
  - `cursor` 与 `items`：通过高亮条/焦点框和可见行内容识别 1 基光标与条目槽位；九宫格/四宫格按从左到右、从上到下编号。
- **第二层（通用文本捕获，`source: "layout+text"`）**：当 ROM 中唯一匹配标准 CC-RX 字形渲染循环（ID-52 1.22–1.27、汉化/补丁版、ID-52 PLUS 等）时自动挂载，无需固件版本号判断或私有 RAM 地址：
  - `title`、`page`、`pages`、`items[].label`、`selected` 和 `lines` 均来自实际渲染的文字。
  - 通过对比 LCD 帧缓冲中对应绘制区域的像素活性自动剔除已擦除的旧画面文本（如开机画面、关闭后的弹窗或翻页残留行）。
  - 汉化外字自动使用当前 NOR 页内嵌的 Unicode 映射，旧汉化镜像需重新构建后才能识别私有码。固件升级等双边框对话框返回 `dialog`，保留页头和弹窗正文，隐藏底层文件列表和光标。详见[文字解码与弹窗](hardware/lcd-controller.md#文字解码与弹窗)。
  - 快照会保存当前已捕获的文字记录；位图图标和主屏大号数字不经过通用文字入口。
