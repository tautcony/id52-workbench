"""ID-52E 固件汉化、打包和验证工具。"""

import argparse
import sys

from tools.analysis.research import pcode, screenshots

from . import catalog, dat, icf, pack, preview, runtime, rxdis, unpack, update


def _bundle_main(argv: list[str] | None = None) -> int:
    from tools.apps import app_hub
    return app_hub.main(argv)


def _sd_app_main(argv: list[str] | None = None) -> int:
    from tools.apps.sd_loader import sd_app_tui
    return sd_app_tui.main(argv)


def _build_main(argv: list[str] | None = None) -> int:
    from tools.apps import zh_cn
    return zh_cn.main(argv)


COMMAND_GROUPS = {
    "主流程": {
        "bundle": (_bundle_main, "按需组合安装汉化、SD 动态加载器、屏保、频谱、2048 与应用状态页"),
        "sd-app": (_sd_app_main, "交互式制作、校验与打包 microSD 动态应用（.APP / ABI v1）"),
        "build": (_build_main, "构建全量中文固件"),
        "runtime": (runtime.main, "从 DAT、ICF 或 EEPROM BIN 创建模拟器运行目录"),
        "unpack": (unpack.main, "提取 ID-50/52 裸组件，ID-52 另生成 ELF"),
        "catalog": (catalog.main, "从原厂 DAT 提取文案和固件地址"),
        "pack": (pack.main, "把 ELF 或裸组件装回 DAT 并校验"),
    },
    "格式转换": {
        "icf": (icf.main, "互转 ID-52 ICF 和 EEPROM BIN"),
        "frame-png": (pcode.frame_png_main, "将 RGB565 帧缓冲转成 PNG"),
    },
    "验证与测试": {
        "preview": (preview.main, "生成并打开 Display 英、日、中文对照图"),
        "screenshot": ({
            "check": (screenshots.check_main, "对照官方截图复核菜单渲染"),
            "match-font": (screenshots.match_font_main, "从截图匹配原厂字形与坐标"),
        }, "对照截图验证菜单和字体"),
        "text": ({
            "render-glyphs": (pcode.render_main, "逐字绘制菜单并比较完整帧"),
            "measure-width": (pcode.measure_main, "测量菜单文字宽度"),
            "render-lines": (pcode.loop_main, "执行固件整行文字绘制循环"),
        }, "验证固件文字测宽与绘制"),
        "update": ({
            "check": (update.main, "模拟 Bank 1 的更新选择与回滚"),
        }, "检查更新选择与回滚"),
    },
    "固件分析": {
        "dat": (dat.main, "查看 DAT 头部、字库、字符串及容器回读"),
        "disasm": (rxdis.main, "反汇编指定的 RX 固件地址范围"),
    },
}


def _command_help(commands: dict) -> str:
    return "\n".join(f"  {name:16} {help_text}" for name, (_, help_text) in commands.items())


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    commands = {name: entry for group in COMMAND_GROUPS.values() for name, entry in group.items()}
    epilog = "\n\n".join(f"{title}\n{_command_help(group)}" for title, group in COMMAND_GROUPS.items())
    prog, description = "id52", __doc__
    while True:
        parser = argparse.ArgumentParser(
            prog=prog, description=description, formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=epilog,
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
        epilog = _command_help(commands)
        prog += " " + name
