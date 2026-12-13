# SET > Display 首屏词条依据（ID-52E 1.27）

## 原厂文本与连续顺序

原始组件为 `build/127/component1.bin`（解码后 2 MiB）。以下坐标是该文件内英文标签的字节偏移；英文串和紧随其后的日文串以 NUL 分隔，日文为 Shift-JIS/CP932。逐偏移解码得到：

| 英文文件偏移 | 英文原文 | 日文偏移 / 原文 | 指针字位置 | 中文 |
|---:|---|---|---:|---|
| `0x57A79` | `Backlight` | `0x57A83` / `バックライト` | `0x2DFA4` | 背光 |
| `0x57A90` | `Backlight Timer` | `0x57AA0` / `バックライトタイマー` | `0x2DFE8` | 背光定时器 |
| `0x57AB5` | `Brightness` | `0x57AC0` / `明るさ` | `0x2E02C` | 亮度 |
| `0x57AC7` | `Dim Screen` | `0x57AD2` / `ディマー` | `0x2E070` | 暗屏 |
| `0x57ADB` | `Dim Timer` | `0x57AE5` / `ディマータイマー` | `0x2E0B4` | 暗屏定时器 |
| `0x57AF6` | `Brightness (Dim)` | `0x57B07` / `明るさ (ディマー)` | `0x2E0F8` | 暗屏亮度 |
| `0x57B19` | `Background Color` | `0x57B2A` / `背景色` | `0x2E13C` | 背景色 |
| `0x57B31` | `Contrast` | `0x57B3A` / `コントラスト` | `0x2E180` | 对比度 |

英文偏移后的原始字节依次为 `Backlight\0`、`Backlight Timer\0`、`Brightness\0`、`Dim Screen\0`、`Dim Timer\0`、`Brightness (Dim)\0`、`Background Color\0`、`Contrast\0`。表中指针字位置存放指向相邻日文串的 big-endian 32-bit 运行地址（组件基址 `0xFFE00000`）。例如位置 `0x2DFA4` 的值为 `0xFFE57A83`。这些原厂指针字位置可供补丁直接定位；`jp_file_offset` 是它指向的字符串文件偏移，`firmware_file_offset` 是英文原文的文件偏移。

Icom 官方 [ID-52A/E Advanced Manual](https://icomuk.co.uk/files/icom/PDF/advancedManuals/ID-52A_E_ENG_Advanced_1.pdf) 的 Display 章节按上述顺序介绍这些菜单项；手册也列出 Backlight、Dim Screen、Dim Timer、Brightness (Dim) 的设置含义。官方 [Basic Manual](https://icomuk.co.uk/files/icom/PDF/productManual/ID-52A_E_ENG_Basic_1.pdf) 的菜单项目表也把前六项列在 SET > Display 下。结合原厂 descriptor 记录连续性和手册顺序，词表 `rows` 选取从 Backlight 起的连续六项。第七、八项及更后项目保留在 `retained_noncontiguous`，不混入渲染 rows。

## 首屏行数与布局旁证

官方 Advanced Manual 第 12-2 页（[PDF](https://www.icomeurope.com/wp-content/uploads/2022/01/ID-52A_E_ENG_Advanced_1.pdf)，PDF 页 181）给出真实 320×280 菜单屏幕图。`SET (2/3)` 列表图在 y=0–39 是标题栏，y=40 起为菜单行；六行的水平分隔线依次在 y=40、80、120、160、200、240、280，行距 40 px，刚好显示六项。

官方 Basic Manual 第 4 章菜单操作示例也给出真实非图标子菜单截图：[PDF](https://www.icomeurope.com/wp-content/uploads/2024/07/ID-52PLUS_A_E_ENG_BM_0.pdf)，PDF 页 35（印刷页 22）。该页的原始菜单图可在临时目录 `build/inventory/basic-ui-001.png` 复核。`TIME SET (1/1)` 截图尺寸为 320×280，行序为 Date/Time、GPS Time Correct、UTC Offset、Auto Power OFF，末行蓝色选中并带右箭头：标题栏高 40 px，四个条目各占 40 px（y=40–199），y=200–279 留白。前三项墨迹最左分别 x=8、7、8；留白/字形左侧 bearing 推得文本原点约 x=5。选中条整行约 x=3–317、y=161–198，箭头约 x=300–309。它旁证无图标子菜单使用同样的 40 px 行距，列表区域可容纳六行。

官方 Basic Manual 附录的 `SET > Display` 项目表按顺序列出 Backlight、Backlight Timer、Brightness、Dim Screen、Dim Timer、Brightness (Dim)、Background Color、Contrast…；1.27 原厂二进制的 descriptor 指针字也以 0x44 间隔列出前述六项，后接 Background Color 和 Contrast。结合 320×280 菜单的六行容量，可以确认 `rows` 是起始首屏六项。当前手册没有提供 Display 子菜单本身的实屏插图，所以“首屏六项”是由原厂菜单次序和官方菜单布局容量共同得出的，而非 Display 实屏照片直接逐行抄录。

## Display 菜单页数、层级与状态

1.27 的 Display 根菜单有 24 个条目：21 个 descriptor 连续排列，范围从 `Backlight` 的指针字 `0x2DFA4` 到 `Single Band Display` 的 `0x2E4F4`，每个条目间隔 `0x44`；之后有带子菜单的 `Display Unit`（英文字符串偏移 `0x550BC`，日文指针字 `0x275A0`），然后是 `Display Language`（`0x2E714`）与 `System Language`（`0x2E758`）。固件字符串区没有 `Screen Saver` 项，不能把 Plus 版本之后增加的该条目算入 1.27。

`Display Unit` 下有七个独立子项：`Latitude/Longitude`、`Altitude/Distance`、`Speed`、`Temperature`、`Barometric`、`Rainfall`、`Wind Speed`。`Speed` 的英文原文在另一个字符串区 `0x57814`，日文 `速度` 在 `0x5781A`，对应日文指针字 `0x2E5C0`；后续项目的指针字依次为 `0x2E604`、`0x2E648`、`0x2E68C`、`0x2E6D0`。

`Display Language` 只在 `System Language` 设为 Japanese 时显示。它出现时根菜单 24 行；隐藏时 23 行。菜单屏幕一页容纳六行，所以两种条件均为四页。设置列表行在官方 TIME SET 非图标截图中都带右向箭头；固件每项都有可执行的设置处理入口，因而 Display 行同样使用进入设置的箭头。当前项蓝色高亮随运行时光标改变，不是某条标签固定的状态。没有 Display 子菜单原厂截图可直接证明每一行在某一实际语言状态下的高亮位置；这些判断根据固件项目目录、条件和同类菜单截图得出。

原厂项目及指针字位置按菜单顺序如下。页码按每页六行推得：

| 菜单页 | 行 | 原厂英文项目 | 日文指针字位置 | 右箭头 / 条件 |
|---|---:|---|---:|---|
| 1/4 | 1 | Backlight | `0x2DFA4` | 有 |
| 1/4 | 2 | Backlight Timer | `0x2DFE8` | 有 |
| 1/4 | 3 | Brightness | `0x2E02C` | 有 |
| 1/4 | 4 | Dim Screen | `0x2E070` | 有 |
| 1/4 | 5 | Dim Timer | `0x2E0B4` | 有 |
| 1/4 | 6 | Brightness (Dim) | `0x2E0F8` | 有 |
| 2/4 | 7 | Background Color | `0x2E13C` | 有 |
| 2/4 | 8 | Contrast | `0x2E180` | 有 |
| 2/4 | 9 | Busy LED | `0x2E1C4` | 有 |
| 2/4 | 10 | RX Call Sign | `0x2E208` | 有 |
| 2/4 | 11 | RX Position Indicator | `0x2E24C` | 有 |
| 2/4 | 12 | RX Position Display | `0x2E290` | 有 |
| 3/4 | 13 | RX Position Display Timer | `0x2E2D4` | 有 |
| 3/4 | 14 | Reply Position Display | `0x2E318` | 有 |
| 3/4 | 15 | RX Picture Indicator | `0x2E35C` | 有 |
| 3/4 | 16 | DV RX Backlight | `0x2E3A0` | 有 |
| 3/4 | 17 | TX Call Sign | `0x2E3E4` | 有 |
| 3/4 | 18 | Scroll Speed | `0x2E428` | 有 |
| 4/4 | 19 | Opening Message | `0x2E46C` | 有 |
| 4/4 | 20 | Voltage (Power ON) | `0x2E4B0` | 有 |
| 4/4 | 21 | Single Band Display | `0x2E4F4` | 有 |
| 4/4 | 22 | Display Unit | `0x275A0` | 有，进入七项子菜单 |
| 4/4 | 23 | Display Language | `0x2E714` | 有，仅系统语言 Japanese 时出现 |
| 4/4 | 24 | System Language | `0x2E758` | 有 |

第 4 页若显示语言不是 Japanese，会省略第 23 行 Display Language，最后显示 System Language；其余页序不变。所有 `Display Unit` 子项也都是可进入设置的行并有右箭头：`Latitude/Longitude` (`0x2E538`)、`Altitude/Distance` (`0x2E57C`)、`Speed` (`0x2E5C0`)、`Temperature` (`0x2E604`)、`Barometric` (`0x2E648`)、`Rainfall` (`0x2E68C`)、`Wind Speed` (`0x2E6D0`)。列表蓝色选中条由当前光标位置决定；上表不把截图里 TIME SET 的第 4 行选中状态当作 Display 的固定状态。

## 页头与父菜单入口

原厂显示设置分类字符串组位于文件偏移 `0x5507B` 起：`DISPLAY\0`（`0x5507B`）、带 `0x0B` 列表前缀的 `Display\0`（`0x55083`）、日文 `ディスプレイ設定\0`（`0x5508C`），随后是 `0x0B` 前缀的日文版本（`0x5509D`）。因此词表将 `DISPLAY` 翻译为页头“显示设置”，并将父菜单入口 `Display` 单独翻译为“显示”。标题和父菜单入口不计入 `rows`。

## 保留的旧译文

先前词表选取的后续项目已移出主 `rows`，在 JSON 的 `retained_noncontiguous` 单独保留：`Background Color` →“背景色”、`Contrast` →“对比度”、`Display Language` →“显示语言”、`System Language` →“系统语言”。后两项的原厂英文偏移分别为 `0x57D99` 和 `0x57DB3`；原厂日文为 `表示言語`（`0x57DAA`）和 `システム言語`（`0x57DC3`）。官方 Basic Manual 菜单项表脚注说明 `Display Language` 仅在 `System Language` 设为 Japanese 时显示；JSON 以 `condition` 保留该条件，未把条件项并进首屏 `rows`。

## 复核命令

```python
from pathlib import Path

b = Path("build/127/component1.bin").read_bytes()
for off in (0x57A79, 0x57A90, 0x57AB5, 0x57AC7, 0x57ADB, 0x57AF6,
            0x57B19, 0x57B31):
    end = b.index(0, off)
    print(hex(off), b[off:end].decode("ascii"))
    jp = end + 1
    jp_end = b.index(0, jp)
    print(hex(jp), b[jp:jp_end].decode("cp932"))
```

校验指针字可用：

```python
import struct

for slot, jp_off in ((0x2DFA4, 0x57A83), (0x2DFE8, 0x57AA0),
                     (0x2E02C, 0x57AC0), (0x2E070, 0x57AD2),
                     (0x2E0B4, 0x57AE5), (0x2E0F8, 0x57B07)):
    value = struct.unpack_from(">I", b, slot)[0]
    assert value == 0xFFE00000 + jp_off
```

## 与全量清单的关系

上文的 8 个槽位是「SET > Display 单页原型」的定点证据。全量汉化改用页面表 `0x26D50` 与条目表 `0x2AF84` 系统枚举，Display 页的页头与六条设置项也在其中，坐标与指针一致；全量统计、词表覆盖与写回差异见[全量清单](menu-catalog.md)。
