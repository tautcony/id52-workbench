# ID-52 microSD NES 模拟器

## 安装与按键

需要使用仓库当前的 32 KiB 应用区版本 `sd_loader`。将 `NES.APP` 和一份 iNES 卡带文件 `GAME.NES` 放在 microSD 卡的 `ID-52/Apps/` 下。从主菜单第二页打开 **SD Apps**，选择 **NES.APP** 后按 ENT。应用只读打开同目录的 `GAME.NES`，成功加载后立即关闭。换卡带前先退出应用。

| 电台按键 | 功能 |
| --- | --- |
| 方向键 | 十字键 |
| SQL、ENT 或 MAIN | A（边走边跳用侧键 SQL） |
| MODE | B |
| MENU / M_CALL | Start / Select |
| QUICK | 按住快进，松开恢复正常速度 |
| V_MHZ | 退出应用 |

过关时先松开方向键，再按住 QUICK。快进时每 8 个逻辑帧显示一次，保留全部 CPU 执行阶段、手柄采样和游戏计时。恢复操作前松开 QUICK，避免加速移动。

0.3.1 真机反馈为画面继续更新，但所有按键和 V/MHz 退出均无响应。模拟器未复现整组失灵。0.3.2 移除应用对副控请求、行选和固件扫描状态的写操作，改由原厂固件扫描。每 8 个逻辑帧返回加载器一次（原为 48），每帧合并按下边沿和只读矩阵。通过 HostApiTable 的 EEPROM 读取函数地址识别 1.22、1.23、1.25、1.26、1.27，未知布局仅处理加载器边沿。真机反馈单键已恢复，前面板仍只能识别一个按键。

0.3.3 额外读取[侧键 SQL](../hardware/side-keys.md)，1.27 对应 `0x4BE1E.bit0`。SQL 与前面板使用独立输入路径，逻辑帧内与 ENT、MAIN 合并为 A，不使用 PTT。按住方向再按 SQL 可同时移动和跳跃。1.27 全固件模拟通过，真机反馈 SQL 组合可用。

**前面板组合键限制**：1.27 的 `0xFFEBB402` 优先返回一个有效列，`0xFFEBB3F0` 命中后写入一行并结束扫描。在下方默认探针命令末尾添加 `--combo` 可复现已知失败。按住 RIGHT 250 ticks 后再按 ENT 250 ticks，矩阵 `0x4BE1F..0x4BE22` 仍为 `00 00 02 00`，PAD 为 `80`，预期 `81`。下一步需验证在不干扰原厂扫描的情况下能否获取第二个键的行列。

没有声音、即时存档或电池存档。

## 构建与复现

在仓库根目录运行。单独构建可用 `uv run --locked id52 sd-app --build nes --plain`。以下命令另外生成原创飞船测试卡带，不会覆盖已有的 `GAME.NES`。

```sh
d=build/probes/127/nes
uv run --locked python -m tools.apps.nes --out-dir "$d/release/ID-52/Apps" --demo
uv run --locked --isolated --python pypy3.11 python -m unittest tests.tools.apps.test_nes
uv run --locked python -m tools.apps.app_hub --with sd_loader --base 52E127.dat --out "$d/test.dat" --plain
uv run --locked python -m tools.apps.app_hub --inspect "$d/test.dat" --plain
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_nes
```

探针使用 1.27 原厂 component1 定位菜单变量，从测试 DAT 启动，使用测试 EEPROM 和独立 FAT16 镜像。6500 ticks 后按 MENU、LEFT、ENT、ENT 进入应用。默认先测 RIGHT → RIGHT + SQL → RIGHT → 松开，再测 SQL → SQL + LEFT → SQL → 松开。预期 PAD 分别为 `80 81 80 00`、`01 41 01 00`（十六进制）。随后依次按下并松开 MENU、ENT、MAIN、MODE、M_CALL、UP、DOWN、LEFT，每步等待 250 ticks，检查 PAD 和松开归零。另检查向右移动时飞船 X 从 124 增至 168、LCD 内容变化及 V/MHz 返回浏览器后句柄归零。提供本地卡带时可复测另一条路径。

```sh
uv run --locked --isolated --python pypy3.11 python -m tools.analysis.probe_nes --rom MARIO.nes
```

卡带不随仓库提供。探针将输入复制到镜像中的 `ID-52/Apps/GAME.NES`，保留原文件。默认探针和外部卡带分别输出到 `build/probes/127/nes/demo/` 与 `build/probes/127/nes/rom/`。外部卡带的时间点针对本次测试的 40,976 字节文件设计。达到第 40、65、225 帧时分别采集标题、按 MENU 后的开场和关卡。只按住一次 RIGHT，在第 275 和 315 帧附近采样，保持 RIGHT 并按 SQL，至少 8 帧后确认 PAD 为 `0x81`，再依次松开 SQL 和 RIGHT，确认 PAD 为 `0x80`、`0x00`。需要查看截图确认画面语义。其他游戏可能有不同启动时间和菜单。

## 实现与限制

- [构建器](../../tools/apps/nes/__init__.py) 用两遍 RX 汇编生成 ABI v1 应用。只接受 Mapper 0、16 或 32 KiB PRG、8 KiB CHR ROM，不支持 trainer、四屏、NES 2.0 或 PRG RAM。
- [CPU](../../tools/apps/nes/cpu.py) 实现 151 个正式操作码。每帧最多执行 9000 条指令，分阶段模拟 vblank、NMI 和精灵零命中。未实现逐周期调度、APU、IRQ 或非正式操作码。
- [画面](../../tools/apps/nes/video.py) 居中显示 256×240 像素，按 16 行一组更新。每次回调最多推进 8 个逻辑帧，正常每两帧检查变化。分屏位置近似到 16 行。未实现 8×16 精灵、每行精灵数量限制及精确碰撞。

## v0.3.4 过关与快进

- 背景名称表中的数字改变时，若上次显示的上下区域均无纵向滚动，按名称表偏移右移 6 位确定更新条带。属性表或纵向滚动时仍保守地整屏更新。测试卡带只改写 `$2042` 时，更新范围从 15 个条带缩至 1 个。
- 精灵属性 bit5 置位时，按当前条带的滚动量、名称表镜像及 CHR 图案两位判断前景遮挡。图案索引为零才让后方精灵显示，即使两种背景颜色的 RGB565 相同也能区分。
- QUICK 不占 NES 手柄位，按住时省去帧间 TPU2 等待，只提交每批末帧。未修改卡带、计分规则或关卡状态。

在准备好上面的 1.27 测试 DAT 后执行以下命令。关底探针通过 SHA-256 限定本地卡带版本。仅在准备阶段调整模拟 NES RAM 的纵坐标与纵向速度，越过障碍和楼梯。在旗杆前停止写入，之后由游戏自行触旗、进门、计分和进入下一关。正常与快进均从松开 RIGHT 后的同一快照开始，每 50 ticks 检查一次关卡号和操作状态，每 500 ticks 留图。开场探针可另加 `--timings` 或 `--timings --quick` 对照。

```sh
uv run --locked python -m tools.analysis.probe_nes --rom MARIO.nes --castle
```

1.27 全固件模拟从冷启动复跑，起点为第 2360 帧，剩余时间 312。正常模式在 3500 ticks 采样时角色已被城堡门遮挡，剩余时间降到 297，10000 ticks 采样时已归零。结算后还有 1-2 标题和自动走入水管的过程。以 NES RAM `$075C=1` 且 `$000E=8` 为恢复操作判据，正常为 23750 ticks，按住 QUICK 为 11600 ticks，缩短约 51%。两者均为新版的模拟时间，未测真机耗时。

## v0.2.0 SRAM 分配与加载

[加载器布局](../sd-app-dev-guide.md)中 `ENTRY_TABLE + MAX_APPS × ENTRY_STRIDE` 为 `0x64A80`，到 `LCD_BUF` 还有 17,792 B。只在该前台应用运行期间使用。应用检查 LCD 缓冲基址，不修改原厂堆、其他应用常驻状态或目录项。调整加载器布局时需重新验证，不能仅凭 ABI 主版本推断兼容。

| 地址 | 长度 | 用途 |
| --- | ---: | --- |
| `0x64A80..0x64E7F` | 1,024 B | 第二张名称表 |
| `0x64E80..0x64F7F` | 256 B | OAM |
| `0x64F80..0x64FFF` | 128 B | 未用 |
| `0x65000..0x68FFF` | 16,384 B | NROM-256 高半区 PRG |
| `0x69000..0x6B7FF` | 10,240 B | 仅在 on_render 内使用的 LCD 条带 |
| `0x6C000..0x6D247` | 4,680 B | RX 代码、压缩指令分发表、调色板及文本 |
| `0x6D248..0x6DF47` | 3,328 B | 状态、CPU RAM、第一张名称表 |
| `0x6DF48..0x71F47` | 16,384 B | 低半区 PRG |
| `0x71F48..0x73F47` | 8,192 B | CHR |
| `0x73F48..0x73FFF` | 184 B | 应用区余量 |

应用区内各段地址随构建变化。NROM-256 顺序读取文件头、低半区、高半区和 CHR，共 4 次读取，0 次定位。NROM-128 跳过高半区读取，[总线](../../tools/apps/nes/bus.py) 将高半区镜像到低半区。运行时没有文件访问。单测检查边界哨兵、文件读取次数、长按和释放。整机探针在启动后和退出前逐字节核对 PRG 和 CHR。

## 1.27 完整固件测试记录

`MARIO.nes` 文件头为 `4E 45 53 1A 02 01 01 00`，即 NROM-256、垂直镜像。v0.1.0 只处理按下边沿，反复敲击 RIGHT 后移动很少。记录 RX 回调入口和返回时发现，两次回调之间约有 245 个模拟毫秒等待，每次重读 CHR 约需 20 个模拟毫秒。旧版第 225 至 246 帧相隔 12,560 个模拟毫秒，约 1.67 个逻辑帧/秒。

v0.2.0 运行期间和退出后均为零文件句柄。下表中画面更新数按至少重绘一个条带的次数累加。最后一列是该卡带 OAM 中第二个精灵的屏幕 X 坐标，滚屏后不代表关卡内绝对位置。

| tick | 逻辑帧 | 画面更新数 | 场景 | X |
| ---: | ---: | ---: | --- | ---: |
| 11280 | 41 | 15 | 标题和人数选项 | 40 |
| 12700 | 65 | 20 | MENU 后出现 WORLD 1-1 和剩余生命 | 96 |
| 18850 | 225 | 30 | 关卡起点，开始按住 RIGHT | 40 |
| 24150 | 275 | 53 | 仍按住 RIGHT | 82 |
| 29050 | 315 | 63 | 背景已滚动，松开 RIGHT | 102 |
| 30770 | 328 | 67 | ENT 后角色离地，Y 从 176 降到 151 | 107 |

第 225 至 315 帧推进了 90 个逻辑帧、33 次画面更新，共 10,200 个模拟毫秒，分别约为 8.82 帧/秒和 3.24 次/秒。tick 32790 采样时已返回浏览器。两版操作方式和采样区间不同，不能将差异全部归因于 SD 读取。以上是 EmuSession 的虚拟时间，未测真机取指、SDHI 时序和实际速度。
