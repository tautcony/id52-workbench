# SD 应用加载器的兼容性与验证

`sd_loader` v1.1.0 运行 ABI 主版本 1 的原生 RX 应用。文件头、接口偏移、回调参数及错误码见[应用开发手册](sd-app-dev-guide.md)。下表按设备行为列出判定条件，代码入口为 [Loader](../tools/apps/sd_loader/__init__.py)、[格式校验器](../tools/apps/sd_loader/format.py)和 [ABI 定义](../tools/apps/sd_loader/abi_spec.py)。

## 兼容性

| 检查项 | 判定 |
|---|---|
| 文件头 | `ID52SD1\0`、大端 80 B、`abi_major = 1`，载荷中的 RX 代码按 32 位字预交换 |
| 宿主表 | `api_size = 160`，共 40 项。`min_api_size` 按 4 字节对齐，至少 24 B，且不超过宿主表长度 |
| 能力 | `required_caps` 必须是宿主能力的子集。`CAP_FS_EXT` 对应 `0x88..0x9C`，文件管理器需要该组接口 |
| 内存 | 载荷和清零后的 BSS 合计不超过 32 KiB。四个回调入口必须落在载荷范围内 |
| 完整性 | 主 CRC32 覆盖文件头前 76 B 和载荷。尾部资源单独声明长度及校验值，不计入执行区 |
| 信任范围 | 原生代码无运行隔离。校验失败的包不执行回调。组合键退出依赖固件调度和应用返回 |

## 浏览、运行和退出

目录 `ID-52/Apps/` 最多显示 32 个应用，每个目录项 84 B。59、60、64、75 字节名称均可完整构造路径。名称超过 75 字节或已截断时跳过并显示 `!LONG`，列表溢出显示 `+MORE`。仅 `0xFFFFB97E`（`GRP_FS_EOF`）表示正常结束，其他负值保留在 `S_RC` 并报告 `ERR_READDIR`。

进入运行态后，按键回调和 `request_tick` 可请求重绘。渲染完成只确认本帧开始时的序号，期间到达的请求留给下一帧。`LCD_BUF` 只在 `on_render` 期间借用。退出路径清除 Tick 请求。

| 事件 | 回调与结果 |
|---|---|
| 包校验失败 | 不调用 `on_enter` 和 `on_exit`，显示错误 |
| `on_enter` 返回非零 | `on_exit` 收到原因 3，清理后保留原始返回码 |
| `on_key` 返回 2 或 MENU + VFO | 退出原因分别为 1 和 2。调用一次 `on_exit`，回收托管句柄，返回目录 |
| 清理后仍有在途 I/O | `ST_CLEANUP_FAILED` 阻止复用应用区，提示重启 |

加载器最多托管 4 个文件、2 个目录。应用自行结束业务操作并恢复使用过的硬件。执行区和目录表的复用以清理完成为前提。

## 验证范围

[加载器测试](../tests/tools/apps/test_sd_loader.py)在独立 RX 环境中检查以下行为。

| 范围 | 可复现断言 |
|---|---|
| 二进制契约 | 字段布局快照、主机与离线校验结果、CRC32 与 zlib 一致 |
| 目录 | 0、32、33 项，长文件名，正常末尾与读取错误 |
| 生命周期 | 进入失败、正常退出、组合键退出、句柄耗尽、重复关闭、在途 I/O、100 轮交替启动 |
| 显示与输入 | 帧序号和 Tick、主菜单分发、退出重入、HELLO 交互 |
| 应用 | 文件浏览与写入、转储中途取消、[NES 按键与卡带加载](evidence/nes.md) |

从仓库根目录运行。首次使用或原厂输入变化时先准备夹具。

```sh
uv run --locked python -m tools.analysis.prepare_fixtures
uv run --locked --isolated --python pypy3.11 python -m unittest tests.tools.apps.test_sd_loader tests.tools.apps.test_sd_files tests.tools.apps.test_sd_app_tui tests.tools.apps.test_storage_dump tests.tools.apps.test_nes
```

[存储转储](evidence/real-dump.md)和 [NES](evidence/nes.md) 各有独立实机观测。局部 RX 测试和单个应用的运行结果无法覆盖所有机型、固件和入口。跨版本完整启动、实体卡长文件名、移卡和写入取消时的恢复仍需逐项实测。
