# sd_loader 首次发布冻结方案与依据

**状态：协议与核心实现已完成（2026-12-22），待补齐完整固件专项 E2E 与真机验收后封存发布。** 本文记录首次发布前所做的取舍、冻结规格和分阶段验收状态。冻结 ABI v1 二进制格式及调用约定见[开发手册](sd-app-dev-guide.md)，机器可读单一事实源见 [`tools/apps/sd_loader/abi_spec.py`](../tools/apps/sd_loader/abi_spec.py)。

## 1. 冻结目标与范围

首次发布前允许一次性重排文件头、函数表、回调和内存布局。仓库里的开发版 App 全量重建，不保留旧解析器、兼容分支或旧二进制运行要求。首发后，以已刷入设备的 Loader 为基准，新增应用、更新界面和业务逻辑只替换 SD 卡文件。

| 所属层 | 首发时确定的职责 | 后续变更方式 |
|---|---|---|
| Loader | 识别包、检查运行条件、装载、分发事件、管理资源、退出与报错 | 只为确认的缺陷或必要的底层能力变更重新发布固件 |
| 固件适配与 App Hub | 解析原厂地址、分配空间、串接按键和 LCD Hook、管理主菜单槽位 | 新固件版本重新定位并运行同一套验收 |
| App SDK | 控件、字体、图片解码、资源读取、任务分片 | 按需链接进 App，随 App 发布 |
| App | 业务状态、界面、数据格式、取消时的业务处理 | 独立打包和更新 |

冻结约束针对设备上可观察的行为。Python 生成器仍可整理。新增能力若依赖首发设备没有提供的硬件原语，更新 SDK 无法补齐，必须明确最低要求。保留修复固件缺陷的发布渠道。

**信任范围**限定为经过审核的原生 RX App。Loader 直接调用 RAM 中的代码，CRC32 用于检测意外损坏，不证明来源，也不提供运行隔离。组合键依赖按键任务仍能运行，不能承诺中断任意失控代码。若计划开放未经审核的第三方 App，需要重新评估运行模型。

## 2. 首发协议决策

### 2.1 一次确定文件格式与主机接口

[当前格式](../tools/apps/sd_loader/format.py)使用 64 字节大端头、ABI 号 1 和 144 字节函数表。[函数表生成器](../tools/apps/sd_loader/__init__.py#L1686)已有 36 项，包含文件系统、SPI 和请求下一帧等能力。单个版本号不能说明某个构建实际提供了什么。

首发采用新的包标识，与开发包明确区分。旧标识直接拒绝。正式 ABI 从 1 开始计数。保留大端编码、固定加载基址、16 KiB Arena 和预交换指令格式。文件头按实际字段重排，不受现有 64 字节限制。

| 拟定字段 | 所属位置 | 规则 |
|---|---|---|
| `abi_major` | 文件头和主机表 | 定义指令存储、寄存器和回调契约，必须相等 |
| `header_size` | 文件头 | 首版只接受规范定义的固定长度，打包器与 Loader 共用常量 |
| `min_api_size` / `api_size` | 文件头 / 主机表 | 单位为字节，包含表头。主机表须覆盖应用所需的最后一个字段 |
| `required_caps` / `caps` | 文件头 / 主机表 | 应用必需的能力必须全部可用。可选能力由 SDK 查询并提供降级路径 |
| `loader_version` | 主机表 | 只用于报告和复现，不按版本号猜测功能 |
| `off_on_exit` | 文件头 | 首发统一提供退出回调。无资源的 App 由 SDK 生成空实现 |

建立一份机器可读的字段定义，生成打包器常量、Loader 偏移和 SDK 声明。另存一份独立审核过的首发布局作为测试基准，避免生成器和测试一起漂移。冻结前逐项记录宽度、字节偏移、寄存器参数、返回值、可调用阶段、阻塞行为和资源所有权。首发后已有表项不移动、不复用、不改变语义。

### 2.2 文件、内存和显示约定

- [当前装载流程](../tools/apps/sd_loader/__init__.py#L675)检查读取长度、ABI、大小、入口和 CRC。保留这些检查，将新字段纳入校验范围，并让离线验包与设备对同一组样本给出一致结论。拒绝包时不得执行 App 回调。
- 维持 `0x5FD40..0x63D3F` 作为代码、只读数据及 BSS 的总预算。BSS 在进入前清零。目录表与 App [复用同一地址](../tools/apps/sd_loader/__init__.py#L70)，所以重新扫描目录就是复用应用内存，必须等退出完成。
- 当前 CRC 覆盖头部前 56 字节及载荷，不含尾部资源。首发明确声明资源长度与校验方式。Loader 核对文件布局，SDK 在消费资源时检查实际读取长度和资源校验值。大资源按块校验，避免每次启动读完整个资源文件。
- [开发手册内存表](sd-app-dev-guide.md#L14)禁止直接写条带，但[同一手册的 API 表](sd-app-dev-guide.md#L128)和 [storage_dump 进度条](../tools/apps/storage_dump/__init__.py#L304)允许自绘。现行手册授权 App 仅在绘制回调期间借用 `LCD_BUF` 的 320 × 16 × 2 字节，提交后不依赖原内容。其余 Loader 缓冲区保持私有。冻结前同步修订手册与示例。

## 3. 运行与退出

### 3.1 先结束旧任务，再复用内存

[当前组合键路径](../tools/apps/sd_loader/__init__.py#L1255)清除 Tick 后直接切到目录扫描，跳过 [storage_dump 的 VFO 取消逻辑](../tools/apps/storage_dump/__init__.py#L1305)。现有 API 直接向 App 暴露文件系统调用，Loader 没有统一登记 App 所持句柄。已确认清理流程有缺口，尚未证实真机发生句柄泄漏或数据损坏。

建议所有退出原因汇入同一个流程。

```text
RUNNING / ENTER_FAILED
  → EXIT_REQUESTED    停止投递普通按键、绘制和新任务
  → CLEANUP           等待当前回调返回，处理在途操作，释放资源
  → LOAD_DIR / ERR    确认内存可复用后才进入目录或错误页
```

1. 正常退出、组合键和进入失败分别记录原因。仅对已经调用过 `on_enter` 的实例调用一次 `on_exit(reason)`，允许部分初始化。进入失败保留原始错误码。
2. 由 Loader 提供文件和目录操作封装，登记所属实例、句柄和在途请求。隐藏可绕过登记的原始接口。SDK 与 App 负责业务取消，Loader 负责核对资源归还，避免重复关闭。先在现有 App 上统计并发需求，再确定固定表容量与满表错误。
3. 只有确认在途操作不再引用 App 内存、句柄已处理、外设已恢复，才清除回调地址和待处理事件并复用 Arena。等待必须有上限。无法确认完成时停止启动新 App，保留诊断信息，提示重新启动设备。不能仅凭超时推断 I/O 已结束。
4. 验收时分别记录回调次数、活动句柄、在途请求和关闭结果。组合键只保证在调度仍正常时发起退出。对永不返回的原生回调，不承诺同一执行上下文可以完成清理。

### 3.2 明确回调时序

[按键分发](../tools/apps/sd_loader/__init__.py#L1269)与[绘制分发](../tools/apps/sd_loader/__init__.py#L1411)位于不同 Hook。[绘制结束](../tools/apps/sd_loader/__init__.py#L1429)读取当时的最新序号作为已绘制序号。**实际能否交错尚未验证**，不能凭这段代码认定已经发生丢帧。

在完整固件记录任务、tick、回调进入和返回、状态、请求序号及完成序号。用等时长空闲、连续按键、等待 I/O 的绘制三组对照。若可重入，按键 Hook 仅收集事件，在同一执行上下文串行调用 App，并定义队列满时的行为。若已串行，保留现有结构并用测试固定该前提。无论采用哪种结构，绘制只确认本帧开始时取得的序号，更新的请求留给下一帧。

[当前 Tick 检查](../tools/apps/sd_loader/__init__.py#L1359)也会在浏览和错误状态执行，而[进入失败路径](../tools/apps/sd_loader/__init__.py#L841)没有统一清零。首发规定仅运行态接受下一帧请求，同帧重复请求合并，离开运行态统一清零。测试进入失败、正常退出和组合键退出后均无持续刷新。

## 4. 目录与文件名

### 4.1 已复现的路径截断

[目录读取](../tools/apps/sd_loader/__init__.py#L511)允许最多 69 字节，先验证后缀，再[保存最多 59 字节](../tools/apps/sd_loader/__init__.py#L595)。[ENT 构造路径](../tools/apps/sd_loader/__init__.py#L409)使用保存后的字符串。

在仓库根目录运行以下局部 RX 测试。使用模拟目录项，无需 EEPROM、冷启动或实际 SD 卡。采样点为 ENT 后的 `PATH_BUF`。

```sh
uv run --locked python - <<'PY'
from tests.tools.apps.test_sd_loader import SdLoaderHarness, _read_cstr, sd_loader as sl

for n in (59, 60, 64):
    h = SdLoaderHarness()
    name = "A" * (n - 4) + ".APP"
    h.dirents = [(3, name, 640), (1, "A~1.APP", 640)]
    h.call("load_dir_pc")
    h.press(row1=2)
    path = _read_cstr(h.mem, sl.PATH_BUF)
    print(n, path.endswith(name), path[-8:])
PY
```

| ASCII 名称字节数 | 路径结尾 | 判定 |
|---:|---|---|
| 59 | `AAAA.APP` | 完整 |
| 60 | `AAAAA.AP` | 缺最后一个字节 |
| 64 | `AAAAAAAA` | 后缀丢失 |

建议保留 32 项，单项从 64 扩至 80 字节。目录占用从 2048 增至 2560 字节，仅在浏览时使用。同步修改索引寻址和长度常量，验证首项、末项及翻页。只允许截短显示文本。无法确认完整名称时跳过并提示，不使用截断路径。真实长文件名编码和目录接口的截断指示仍需真机核对。

### 4.2 目录结束与故障

[扫描循环](../tools/apps/sd_loader/__init__.py#L500)将所有负返回值带到相同的关闭和浏览流程。[测试替身](../tests/tools/apps/test_sd_loader.py#L112)使用 `0xFFFFB9ED` 表示结束，这不能单独证明全部固件的返回码语义。先采集空目录、正常末尾、中途失败和移卡的返回值。只将确认的结束码视为成功，其余错误保留原始返回码并允许重试。超过 32 项时提示列表未完整显示。

## 5. 首发验收与冻结记录

按下表顺序执行。未完成项不得作为通过项。当前基线已升级至冻结 ABI v1：`test_sd_loader`（15 项）+ `test_sd_files`（9 项）+ `test_sd_app_tui`（4 项）共 **28 项通过**，`sd_loader` ROM 代码 `4,755 B / 6,144 B`（127 版），5 个版本（1.22/1.23/1.25/1.26/1.27）及全部 3 个 `.APP` 均 0 未知指令；多版本静态构建不等同于五个版本已运行完整固件。

| 阶段 | 状态 | 验收条件 | 保存的证据 |
|---|---|---|---|
| 协议定稿 | **已完成** | 新包标识 `ID52SD1\0`、80 B 头部、34 槽 136 B API 表已定稿，全部仓库 App（`HELLO.APP`、`SD_FILES.APP`、`SD_DUMP.APP`）已重建；开发包及能力不足包离线与机内均返回一致错误 | `abi_spec.py`、`format.py`、`test_frozen_abi_layout_snapshot`、`test_offline_and_device_validation_parity`（22 组样本） |
| 局部 RX 测试 | **已完成** | 59/60/64/75 字节名称路径完整，>=76 字节跳过并标 `!LONG`；目录 0/32/33 项及 `+MORE` 结果明确；`GRP_FS_EOF` 与 `ERR_READDIR` 可区分 | `test_directory_filename_lengths_overflow_and_readdir_error` |
| 生命周期 | **已完成** | 进入失败（保原 RC）、正常/热键退出、泄漏句柄回收、满表/双关报错、在途 I/O 阻断（`ST_CLEANUP_FAILED`）、帧序快照与 Tick 门控、`SD_DUMP` 途中热键退出清理全部覆盖；100 轮三应用交替启动资源计数归零 | `test_lifecycle_cleanup_handles_and_inflight_block`、`test_frame_seq_snapshot_and_tick_gating`、`test_sd_dump_mid_dump_chord_cleanup`、`test_100_round_alternating_app_launch_stress` |
| 存储转储 | **专项测试 + 实机验证中** | `SD_DUMP.APP` v1.3.1 的 SPI / EEPROM 读失败、短写、关闭失败、FCU 镜像、`SPI_NOR.ERR` 跳过和诊断告警；已完成 v1.3.0 NVM+RAM 与 v1.3.1 NVM 真机采集（`Dump2/`），`DF_DIAG`（`DF=03`）待补 `0xB3` 复位后复测，见[转储清单和历史证据](evidence/real-dump.md#当前转储工具与历史证据边界) | [转储执行测试](../tests/tools/apps/test_storage_dump.py)、[诊断和清单测试](../tests/tools/apps/test_app_info.py)、[五版原生接口核查](../tests/tools/apps/test_storage_read_contracts.py) |
| 完整模拟 | **待完成** | 每个声明支持的版本从两个菜单入口启动同一份 App，验证按键、绘制、退出、重新进入和返回原厂界面 | 待新增 `tests/e2e/test_sd_loader_e2e.py` 及 `build/probes/<ver>/sd-loader-freeze/` 日志与截图 |
| 真机 | **待完成** | 用独立测试卡核对长文件名、空目录、写入取消、异常恢复和原厂功能，确认物理 RX71M SRAM 取指与 SDHI 时序 | 待实机刷写后记录机型、固件、卡格式、操作记录与未覆盖项 |
| 发布封存 | **待完成** | 完整模拟与真机通过后，封存首发固件、SDK、测试包、构建参数和校验清单（开发手册 `docs/sd-app-dev-guide.md` 已先行同步） | 待发布标签及可复现构建记录 |

现有验证入口如下。首次使用或原厂输入变化后先准备独立 fixtures。

```sh
uv run --locked python -m tools.analysis.prepare_fixtures
uv run --locked python -m unittest tests.tools.apps.test_sd_loader
uv run --locked --isolated --python pypy3.11 python -m unittest discover -s tests -t .
```

完整固件专项验收仍待补齐，计划覆盖 `tests/e2e/test_sd_loader_e2e.py`。使用独立 FAT16 测试镜像，诊断输出放到 `build/probes/<版本>/sd-loader-freeze/`。未验证的硬件行为单独标明，不能用模拟器结果替代。

## 6. 实施顺序

1. 把已复现的路径错误和现有退出行为写成测试，采集任务时序、目录返回码和资源使用基线。
2. 定稿首发协议、资源所有权与退出流程，同时修改 Loader、SDK、打包器及所有仓库 App。先核对 [6 KiB 代码预算](../tools/apps/sd_loader/__init__.py#L66)和状态区用量。
3. 完成目录、Tick 和生命周期修复。主菜单槽位与 Hook 串接由 [App Hub](../tools/apps/app_hub.py#L426) 管理。纯代码拆分单独提交，用生成字节对比验证无行为变化。
4. 逐项执行验收，记录未通过项。通过后才发布首个冻结版本。后续新增 App 默认只更新 SDK 和 SD 卡文件。
