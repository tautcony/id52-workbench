"""ID-52E 固件汉化、打包和验证工具。"""

import argparse
import sys

from . import build, catalog, dat, pack, preview, rxdis, unpack, update, update_package
from .research import pcode, screenshots


COMMANDS = {
    "build": (build.main, "构建全量中文离线回读包"),
    "preview": (preview.main, "复现 Display 单页预览，或单独运行其中一步"),
    "catalog": (catalog.main, "从原厂 DAT 提取文案和固件地址"),
    "audit-ui": (catalog.audit_ui_main, "扫描固件中被指针引用的全部日文界面文案"),
    "unpack": (unpack.main, "从 DAT 提取裸组件和可载入分析环境的 ELF"),
    "pack": (pack.main, "把 ELF 或裸组件装回 DAT 并校验"),
    "disasm": (rxdis.main, "反汇编指定的 RX 固件地址范围"),
    "dat": (dat.main, "查看 DAT 头部、字库、字符串及容器回读"),
    "update": ({
        "check": (update.main, "模拟 Bank 1 的更新选择与回滚"),
        "package": (update_package.main, "生成更新候选包并验证安装与回滚"),
        "audit": (update_package.audit_main, "复核已有 DAT 的安装与原厂回滚"),
    }, "检查、生成或复核更新包"),
    "screenshot": ({
        "check": (screenshots.check_main, "对照官方截图复核菜单渲染"),
        "match-font": (screenshots.match_font_main, "从截图匹配原厂字形与坐标"),
    }, "对照截图验证菜单和字体"),
    "text": ({
        "render-glyphs": (pcode.render_main, "逐字绘制菜单并比较完整帧"),
        "measure-width": (pcode.measure_main, "测量菜单文字宽度"),
        "render-lines": (pcode.loop_main, "执行固件整行文字绘制循环"),
    }, "验证固件文字测宽与绘制"),
    "frame-png": (pcode.frame_png_main, "将 RGB565 帧缓冲转成 PNG"),
}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    commands = COMMANDS
    prog, description = "id52", __doc__
    while True:
        parser = argparse.ArgumentParser(
            prog=prog, description=description, formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="\n".join(f"  {name:16} {help_text}" for name, (_, help_text) in commands.items()),
        )
        parser.add_argument("command", choices=tuple(commands), metavar="命令")
        if not argv:
            parser.print_help()
            return 0
        name = parser.parse_args(argv[:1]).command
        action, description = commands[name]
        argv = argv[1:]
        if not isinstance(action, dict):
            return action(argv) or 0
        commands = action
        prog += " " + name
