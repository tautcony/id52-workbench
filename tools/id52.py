#!/usr/bin/env python3
"""ID-52E 1.27 界面汉化与固件虚拟机。"""

import argparse
import sys

from _id52 import build, catalog, dat, pack, preview, unpack, update, update_package
from _id52.emu import cli as emu_cli
from _id52.emu import rxdis as emu_disasm
from _id52.emu import ui_server as emu_ui
from _id52.research import pcode, screenshots


def main(argv: list[str] | None = None) -> int:
    commands = {
        "build": (build.main, "构建全量中文离线回读包"),
        "preview": (preview.main, "复现 Display 单页预览，或单独运行其中一步"),
        "catalog": (catalog.main, "从原厂 DAT 提取文案和固件地址"),
        "unpack": (unpack.main, "从 DAT 提取裸组件和可载入分析环境的 ELF"),
        "pack": (pack.main, "把 ELF 或裸组件装回 DAT 并校验"),
        "dat": (dat.main, "查看 DAT 头部、字库、字符串及容器回读"),
        "update-check": (update.main, "模拟 Bank 1 的更新选择与回滚"),
        "update-package": (update_package.main, "生成 Bank 1 更新候选包并验证安装与回滚"),
        "update-audit": (update_package.audit_main, "复核已有 DAT 的安装与原厂回滚"),
        "screen-check": (screenshots.check_main, "对照官方截图复核菜单渲染"),
        "font-match": (screenshots.match_font_main, "从截图匹配原厂字形与坐标"),
        "p1-render": (pcode.render_main, "运行 PCode 字形绘制并比较完整帧"),
        "p1-measure": (pcode.measure_main, "运行 PCode 文字测宽"),
        "p1-loop": (pcode.loop_main, "执行 PCode 整行绘制循环"),
        "frame-png": (pcode.frame_png_main, "将 RGB565 帧缓冲转成 PNG"),
        "emu-p1": (emu_cli.main, "用纯 Python RX 模拟器执行 P1 字形绘制"),
        "emu-ui": (emu_ui.main, "启动 ID-52 固件 UI 实时交互控制台"),
        "disasm": (emu_disasm.main, "解码 RX 固件指定地址区间"),
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=tuple(commands), metavar="命令")
    parser.epilog = "运行 %(prog)s 命令 --help 查看参数。\n\n" + "\n".join(
        f"  {name:14} {help_text}" for name, (_, help_text) in commands.items()
    )
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv[:1])
    if args.command is None:
        parser.print_help()
        return 0
    run, _ = commands[args.command]
    return run(argv[1:]) or 0


if __name__ == "__main__":
    raise SystemExit(main())
