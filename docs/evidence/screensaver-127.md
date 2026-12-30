# 52E 1.27 屏幕保护

屏保在 `SET → Display` 提供关闭和六档时长。主屏空闲达到阈值时按机型和主题选择图案，按键或 PTT 可唤醒。[模块](../../tools/apps/screensaver/__init__.py)使用仓库内的图案资源，[PLUS 静态证据](id52plus-screensaver-scope.md)说明源图索引和定时逻辑。

独立探针包使用原厂 `52E127.dat`，只改写 component1。App Hub 合包使用 component4 的 NOR 资源池，并按是否安装 `zh_cn` 选择界面文字。以下计时与绘制结果来自独立探针包，未覆盖长期实机收发和恢复出厂设置。

## 复现

从仓库根目录执行。首次运行先用 `uv run --locked python -m tools.analysis.prepare_fixtures` 生成独立测试输入。

```sh
uv run --locked python tools/apps/screensaver/__init__.py
uv run --locked python -m unittest tests.tools.apps.test_screensaver
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_screensaver
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_screensaver --dark
```

产物在 `build/probes/127/screensaver/`。探针解包其中的 `screensaver.dat`，用由 `52_JPN_250909.icf` 生成的 EEPROM 冷启动 6500 ticks。所有写入留在会话内存。通过 MENU → SET → Display → Screen Saver → 1min → ENT → MENU 返回主屏，用连续空闲验证计时和移位，最后按 SQL。探针不写计数器。单测则单步执行实际补丁指令，覆盖各档边界、无效索引、LCD 忙、PTT、菜单、移位和种子回绕。

## 布局与依据

- component1 基址为 `0xFFE00000`。设置表从文件偏移 `0x1A2000` 开始，Display 列表、选项表和定时表分别位于 `0x1A8000`、`0x1A8080`、`0x1A8100`。入口代码从 `0x1A9000` 开始。

- `0xFFE79C8E` 载入 `0xFFE2AF58`，以条目编号乘 68 取设置指针。按这个运行时行首，Dim Timer 为编号 185，行首 `0xFFE2E07C`，标签在 +44 和 +56，选项表在 +64。以分发桩为起点会把当前标题与下一项设置配对。复制原 311 行，将 56 个 MOV.L 表基址立即数改指副本，在末尾追加编号 311。复用 Dim Timer 的单字节编辑器，默认值、下界和上界分别为 0、0、6。独立探针包两种语言都显示英文选项。
- `0xFFE200D4` 的数量由 24 增为 25，原始列表 `0xFFE026DC` 每项三字节。在第六项后插入 `02 01 37`。菜单运行时 `0x47691+18` 可读回该三元组。语言隐藏规则仍生效。
- 选择 `0x3BBD4+6984 = 0x3D71C`。原厂夹具中 `0x3D71C..0x3D723` 连续八字节为 FF，前后都有已用字段。原表无此指针，指令流无该绝对地址，位移 6984 的三处字节命中均为立即数指令内的字节，未见对应半字、长字访问。初值 FF 和其他越界值归零。检查 `0x3D714` 全程不变，`0x3D686` 只在深色对照主动改变 Background Color 时切换。静态搜索及这条操作路径不能排除其他模式的间接访问。
- 16 B 状态区从 `0x74100` 开始。两个 u16 计数器位于 +0、+2，active、pending、seed 位于 +4、+5、+6，上次绘制的 active 和 seed 位于 +8、+9。计时器初始化时清零。独立包堆起点为 `0x74110`，合包为 `0x76000`。

## 调度与绘制

`0xFFEA59E0` 每 200 ms 进入 tick。OFF、PTT 状态位 `0x47665.bit7` 或菜单页号 `word[0x3D932] != 0` 清空等待状态。活动入口为 `0xFFEFDCDA`。达到阈值后锁存 pending，等 `0x47991` 清零再激活，把 shift 置为 250 并立即处理首帧。此后每 250 个周期递增一次字节种子。尚未逐一映射 PLUS 的全部抑制函数。

LCD 跳转表 `0xFFE1B6AC` 的 66 项都有目标。复用 `0xFFE89B03` 请求刷新，在 `0xFFF2B951` 将状态变化纳入消息比较。单独请求重绘时，连续相同的 LCD 消息会被过滤。分发点 `0xFFF2B732` 在激活时走屏保分支，退出时通过 `0xFFF2D808` 恢复全屏重绘，避免只恢复信号条。

## PLUS 图案与自动选择

PLUS 的 `0xFFF3E276` 把索引左移三位，`0xFFE54330` 每项占 **8 字节**，读取前四字节作为精灵 ID。主题表按 `0xFFE44944 + theme*0xC04 + 1228 + 4*ID` 读取记录号。按 `0xFFF1F822` 的算法，以下记录位于 PLUS component4 文件偏移 `0xD673C0 + (记录号 - 42)*8`，格式为大端宽、高、像素指针。像素指针减 `0x05000000` 得到 RGB565 数据偏移。

| 索引 | 精灵 ID | 浅色记录 | 深色记录 | 标识 | 尺寸 |
|---:|---|---|---|---|---|
| 0 | 0x19F | 0x1B3 | 0x346 | ID-52PLUS | 193×21 |
| 1 | 0x1A0 | 0x1B4 | 0x347 | ID-52E PLUS | 221×21 |
| 2 | 0x1A1 | 0x1B5 | 0x348 | ID-52A PLUS | 225×21 |
| 3 | 0x1A2 | 0x1B6 | 0x349 | ID-52E PLUS | 221×21 |

每套主题的索引 1、3 共用像素。独立包从 component1 偏移 `0x1B0000` 存放图案表和像素。App Hub 合包在 `0x1A9800` 存放 8 条描述符，像素由 NOR 资源地址定位。两者均调用 `0xFFF1023D` 绘制。

PLUS `0xFFE89D4B` 读取 `0x44FC6` 高四位。1.27 的 `0xFFE8A87D` 使用 `0x4504A` 高四位和两张内容相同的表。取该值为 n，第一张表 `0xFFE24CD4` 按 u32 返回偏移，第二张表 `0xFFE03241` 按字节返回图案索引。n 为 0 至 7 时分别得到 `2,0,2,2,0,2,0,1`。补丁对越界值按 n=0 处理。未发现独立选图菜单，种子只影响位置。

`0xFFF11CB9(0x22, 0xFFE159A8)` 按 `0xFFA7C3` 的主题清为白色或黑色。未定位 1.27 的等价 PRNG 入口，按 PLUS 的 32 位递推式 `s = s * 1103515245 + 12345` 取两次 `(s >> 16) & 32767`，分别模 `320-w` 和 `280-h`。原厂背光策略保留。

## 连续运行结果

当前夹具的机型值 n=0，选中索引 2，显示 ID-52A PLUS。种子 1 和 2 的左上角分别为 (23,60)、(53,25)。下表是默认白色背景结果，tick 是模拟器时钟，idle、shift 是固件 200 ms 计数器。探针按预期位置和主题生成整帧 RGB565 数据，逐字节核对首帧、移位前后画面。

| 截图 | tick | idle | shift | active | seed |
|---|---:|---:|---:|---:|---:|
| before | 83590 | 298 | 0 | 0 | 0 |
| first | 86590 | 300 | 13 | 1 | 1 |
| stationary | 132590 | 300 | 242 | 1 | 1 |
| shifted | 137090 | 300 | 14 | 1 | 2 |
| wake | 138910 | 9 | 0 | 0 | 2 |

SQL 后主频率与副频率均恢复。会话 EEPROM 偏移 `0x3CA88` 从 FF 变为 01，未写回原夹具。另取该会话写回的 EEPROM 副本启动新会话，6500 ticks 时读回 1min，计时从头开始。

深色对照通过 `--dark` 在同一菜单进入 Background Color，按 UP 从 White 选到 Black，再按 ENT 确认。输出在 `dark/`。tick 89270 首帧、135270 移位前、139770 移位后均通过整帧比较，141590 已恢复黑底主画面。两套主题各八种 n 值另由 RX 单步测试验证，实际冷启动仅观测到 n=0。
