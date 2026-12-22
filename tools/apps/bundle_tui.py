"""Interactive TUI & formatted table reporter for `id52 bundle`.

Uses Python stdlib only (`curses`, `unicodedata`, ANSI).
Provides:
  - CJK-width-aware Unicode box-drawing tables & memory usage progress bars
  - Interactive module selector TUI (`run_bundle_tui`) with live dependency propagation
  - Numbered prompt fallback when `curses` is unavailable
"""

from __future__ import annotations

import curses
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from tools.analysis.paths import SD_APPS, bundle_output

if TYPE_CHECKING:
    from tools.apps.app_hub import AppDescriptor, ModuleSpec

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# ANSI escape codes
_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_RED = "\x1b[31m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_CYAN = "\x1b[36m"


@dataclass
class TuiSelection:
    """User configuration returned by `run_bundle_tui`."""

    modules: list[str]
    out_path: Path
    base_dat: Path
    bank1_version: str | None
    export_sd_apps_dir: Path | None = None


def supports_color(*, plain: bool = False) -> bool:
    if plain or os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _c(text: str, code: str, *, color: bool) -> str:
    return f"{code}{text}{_RESET}" if color else text


def _display_width(text: str) -> int:
    clean = _ANSI_RE.sub("", text)
    width = 0
    for ch in clean:
        ea = unicodedata.east_asian_width(ch)
        width += 2 if ea in ("W", "F") else 1
    return width


def _pad(text: str, width: int, align: str = "left") -> str:
    pad = max(0, width - _display_width(text))
    if align == "right":
        return " " * pad + text
    if align == "center":
        left = pad // 2
        return " " * left + text + " " * (pad - left)
    return text + " " * pad


def _truncate(text: str, max_width: int) -> str:
    if _display_width(text) <= max_width:
        return text
    if max_width <= 1:
        return "…" if max_width == 1 else ""
    out: list[str] = []
    w = 0
    for ch in text:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > max_width - 1:
            break
        out.append(ch)
        w += cw
    return "".join(out) + "…"


def _fmt_size_compact(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MiB"
    if n >= 1024:
        return f"{n / 1024:.1f} KiB"
    return f"{n} B"


def _fmt_bytes_pair(n: int) -> str:
    if n >= 1024:
        return f"{n:,} B ({n / 1024:.2f} KiB)"
    return f"{n:,} B"


def _fmt_ver(ver: int) -> str:
    return f"{(ver >> 16) & 0xFF}.{(ver >> 8) & 0xFF}.{ver & 0xFF}"


def _draw_table(
    headers: list[str],
    rows: list[list[str]],
    *,
    aligns: list[str] | None = None,
    color: bool = False,
) -> list[str]:
    cols = len(headers)
    col_aligns = aligns or ["left"] * cols
    widths = [_display_width(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], _display_width(cell))

    def border(left: str, mid: str, right: str, fill: str = "─") -> str:
        line = left + mid.join(fill * (w + 2) for w in widths) + right
        return _c(line, _DIM, color=color)

    lines = [border("╭", "┬", "╮")]
    hdr_cells = [
        _c(_pad(h, widths[i], col_aligns[i]), _BOLD + _CYAN, color=color)
        for i, h in enumerate(headers)
    ]
    sep = _c("│", _DIM, color=color)
    lines.append(f"{sep} " + f" {sep} ".join(hdr_cells) + f" {sep}")
    lines.append(border("├", "┼", "┤"))
    for row in rows:
        cells = [_pad(row[i], widths[i], col_aligns[i]) for i in range(cols)]
        lines.append(f"{sep} " + f" {sep} ".join(cells) + f" {sep}")
    lines.append(border("╰", "┴", "╯"))
    return lines


def _progress_bar(used: int, total: int, *, width: int = 22, color: bool = False) -> str:
    if total <= 0:
        return ""
    ratio = max(0.0, min(1.0, used / total))
    filled = int(round(ratio * width))
    pct = ratio * 100.0
    if pct >= 85:
        bar_col = _RED
    elif pct >= 60:
        bar_col = _YELLOW
    else:
        bar_col = _GREEN
    bar = _c("█" * filled, bar_col, color=color) + _c("░" * (width - filled), _DIM, color=color)
    return f"{bar} {_pad(f'{pct:5.1f}%', 6, 'right')}"


def _format_tag(spec: ModuleSpec, *, color: bool) -> str:
    tag = spec.tag or ("必装" if spec.required else "可选")
    if spec.required:
        return _c(tag, _CYAN + _BOLD, color=color)
    if spec.migrating_to_sd:
        return _c(tag, _YELLOW, color=color)
    if tag == "推荐":
        return _c(tag, _GREEN + _BOLD, color=color)
    return tag


def render_modules_table(registry: dict[str, ModuleSpec], *, color: bool = False) -> str:
    specs = list(registry.values())
    headers = ["ID", "模块", "标签", "依赖", "说明"]
    rows = [
        [
            str(s.app_id),
            _c(s.name, _BOLD, color=color),
            _format_tag(s, color=color),
            ", ".join(s.deps) if s.deps else _c("-", _DIM, color=color),
            s.summary,
        ]
        for s in specs
    ]
    lines = [_c("ID-52E App Hub · 模块列表", _BOLD + _CYAN, color=color)]
    lines.extend(_draw_table(headers, rows, aligns=["right", "left", "center", "left", "left"], color=color))
    return "\n".join(lines)


def render_bundle_report(
    *,
    dat_path: Path,
    apps: list[AppDescriptor],
    hub_ver: int,
    stored_crc: int,
    bank1_ver: str,
    pools: list[tuple[str, int, int, str]],
    base_bank1: str | None = None,
    file_size: int | None = None,
    sha256_hex: str | None = None,
    total_modules: int | None = None,
    logs: list[str] | None = None,
    color: bool = False,
) -> str:
    hub_ver_str = f"v{_fmt_ver(hub_ver)}"
    bank1_str = f"{base_bank1} → {bank1_ver}" if base_bank1 else bank1_ver
    mod_str = f"{len(apps)}/{total_modules}" if total_modules else str(len(apps))

    # 1. Summary header card
    meta_rows: list[tuple[str, str]] = [
        ("输出文件", str(dat_path)),
    ]
    if file_size is not None:
        meta_rows.append(("文件大小", _fmt_bytes_pair(file_size)))
    if sha256_hex:
        meta_rows.append(("SHA-256", sha256_hex))
    meta_rows.extend([
        ("模块数量", f"{mod_str}  |  Hub {hub_ver_str}  |  CRC32 {stored_crc:#010x}"),
        ("Bank 1 版本", bank1_str),
    ])

    inner_w = max(56, max(_display_width(f" {k}  {v} ") for k, v in meta_rows) + 4)
    label_w = max(_display_width(k) for k, _ in meta_rows)
    title = " ID-52E App Hub 打包结果 " if base_bank1 is not None else " ID-52E App Hub 镜像检查 "
    top_fill = max(0, inner_w - _display_width(title) - 1)
    lines: list[str] = [
        _c("╭─", _DIM, color=color) + _c(title, _BOLD + _GREEN, color=color) + _c("─" * top_fill + "╮", _DIM, color=color)
    ]
    sep = _c("│", _DIM, color=color)
    for k, v in meta_rows:
        content = f" {_c(_pad(k, label_w), _DIM, color=color)}  {v} "
        lines.append(f"{sep}{_pad(content, inner_w)}{sep}")
    lines.append(_c("╰" + "─" * inner_w + "╯", _DIM, color=color))

    # 2. Installed modules table
    lines.append("")
    lines.append(_c("已安装模块", _BOLD, color=color))
    headers = ["ID", "模块", "版本", "comp1 区域", "comp4 NOR 区域", "RAM 状态"]
    rows: list[list[str]] = []
    for d in apps:
        c1_str = f"{d.code_start:#010x} ({_fmt_size_compact(d.code_size)})" if d.code_size else _c("-", _DIM, color=color)
        c4_str = f"{d.nor_res_addr:#010x} ({_fmt_size_compact(d.nor_res_size)})" if d.nor_res_size else _c("-", _DIM, color=color)
        ram_str = f"{d.ram_state_addr:#x} ({d.ram_state_size} B)" if d.ram_state_size else _c("-", _DIM, color=color)
        rows.append([
            str(d.app_id),
            _c(d.slug, _BOLD, color=color),
            _fmt_ver(d.app_ver),
            c1_str,
            c4_str,
            ram_str,
        ])
    lines.extend(_draw_table(headers, rows, aligns=["right", "left", "left", "left", "left", "left"], color=color))

    # 3. Storage usage bars
    if pools:
        lines.append("")
        lines.append(_c("存储空间占用", _BOLD, color=color))
        name_w = max(_display_width(name) for name, _, _, _ in pools)
        for name, used, total, note in pools:
            free = max(0, total - used)
            bar = _progress_bar(used, total, width=22, color=color)
            detail = f"已用 {_fmt_size_compact(used):>9} / {_fmt_size_compact(total):>9}  ·  剩余 {_fmt_bytes_pair(free)}"
            if note:
                detail += f"  {_c(note, _DIM, color=color)}"
            lines.append(f"  {_pad(name, name_w)}  {bar}  {detail}")

    # 4. Compact module build log (if captured during build)
    if logs:
        lines.append("")
        lines.append(_c("构建详情", _BOLD, color=color))
        for msg in logs:
            for line in msg.splitlines():
                line = line.strip()
                if line:
                    lines.append(f"  {_c('•', _CYAN, color=color)} {line}")

    return "\n".join(lines)


# =============================================================================
# Interactive TUI Selector (curses with graceful numbered-prompt fallback)
# =============================================================================
def _apply_toggle(
    target: str,
    selected: set[str],
    registry: dict[str, ModuleSpec],
) -> str:
    """Toggle module `target` on/off with automatic dependency propagation."""
    if registry[target].required:
        selected.add(target)
        return f"{target} 为必装模块，无法取消"
    if target not in selected:
        added: list[str] = []
        queue = [target]
        while queue:
            cur = queue.pop(0)
            if cur in selected:
                continue
            selected.add(cur)
            added.append(cur)
            for dep in registry[cur].deps:
                if dep not in selected:
                    queue.append(dep)
        extra = [n for n in added if n != target]
        tip = "（正迁移至 SD .APP，建议改用 id52 sd-app -I 制作动态应用）" if registry[target].migrating_to_sd else ""
        if extra:
            return f"已启用 {target}，并自动启用依赖: {', '.join(extra)}{tip}"
        return f"已启用 {target}{tip}"

    removed: list[str] = []
    queue = [target]
    while queue:
        cur = queue.pop(0)
        if cur not in selected or registry[cur].required:
            continue
        selected.remove(cur)
        removed.append(cur)
        for name, spec in registry.items():
            if cur in spec.deps and name in selected:
                queue.append(name)
    extra = [n for n in removed if n != target]
    if extra:
        return f"已取消 {target}，并自动取消依赖项: {', '.join(extra)}"
    return f"已取消 {target}"


def _read_base_bank1(path_str: str) -> tuple[str | None, str | None]:
    """Read Bank 1 version from an ID-52 DAT header and build its auto-hash preview."""
    from tools._id52 import dat as id52_dat
    from tools._id52 import update as update_tool

    try:
        with Path(path_str).open("rb") as f:
            hdr = f.read(id52_dat.HEADER_SIZE)
        if len(hdr) < id52_dat.HEADER_SIZE or not hdr.startswith(id52_dat.MAGIC):
            return None, None
        off = 4 + update_tool.BANK1_FIELD * id52_dat.FIELD_SIZE
        cur = hdr[off : off + id52_dat.FIELD_SIZE].decode("ascii").strip()
        if not cur:
            return None, None
    except (OSError, UnicodeDecodeError):
        return None, None
    match = update_tool.BANK1_NUMERIC_RE.fullmatch(cur)
    if not match:
        return cur, None
    base = match.group(1)
    avail = 8 - len(base) - 1
    if avail >= 2:
        return cur, f"{base}.{'x' * avail}"
    try:
        return cur, update_tool.next_bank1_version(cur)
    except ValueError:
        return cur, None


def _prompt_line(stdscr: curses.window, row: int, label: str, initial: str) -> str | None:
    """Edit a single-line value at the bottom of the curses screen."""
    max_y, max_x = stdscr.getmaxyx()
    if row >= max_y:
        row = max_y - 1
    curses.echo()
    curses.curs_set(1)
    try:
        stdscr.move(row, 0)
        stdscr.clrtoeol()
        prompt = f"{label} [{initial}]: "
        stdscr.addnstr(row, 0, prompt, max_x - 1)
        stdscr.refresh()
        prompt_w = _display_width(prompt)
        raw = stdscr.getstr(row, min(prompt_w, max_x - 2), max(1, max_x - prompt_w - 2))
        text = raw.decode("utf-8", errors="ignore").strip()
        return text if text else None
    except Exception:
        return None
    finally:
        curses.noecho()
        curses.curs_set(0)


def _curses_selector(
    stdscr: curses.window,
    registry: dict[str, ModuleSpec],
    *,
    default_out: Path | None,
    default_base: Path,
    default_selected: set[str],
    default_bank1: str | None,
) -> TuiSelection | None:
    specs = list(registry.values())
    required_names = {s.name for s in specs if s.required}
    optional_names = {s.name for s in specs if not s.required}
    recommended_names = {s.name for s in specs if s.default_selected or s.required}
    selected = set(default_selected) | required_names
    base_dat = str(default_base)
    base_bank1_cur, base_bank1_next = _read_base_bank1(base_dat)
    bank1_ver = default_bank1 or ""
    export_sd_apps = False
    sd_apps_dir = str(SD_APPS)
    cursor = 0
    status = "按 Space 开关模块，r 恢复推荐，s 同步导出 SD .APP，Enter 构建，q 退出"

    curses.curs_set(0)
    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)     # title / header
        curses.init_pair(2, curses.COLOR_GREEN, -1)    # checked / success
        curses.init_pair(3, curses.COLOR_YELLOW, -1)   # warning / migrating
        curses.init_pair(4, curses.COLOR_BLACK, curses.COLOR_CYAN)  # active row
        curses.init_pair(5, curses.COLOR_RED, -1)      # required module

    c_title = curses.color_pair(1) | curses.A_BOLD if curses.has_colors() else curses.A_BOLD
    c_on = curses.color_pair(2) | curses.A_BOLD if curses.has_colors() else curses.A_BOLD
    c_warn = curses.color_pair(3) if curses.has_colors() else curses.A_NORMAL
    c_sel = curses.color_pair(4) | curses.A_BOLD if curses.has_colors() else curses.A_REVERSE
    c_req = curses.color_pair(5) | curses.A_BOLD if curses.has_colors() else curses.A_BOLD
    c_dim = curses.A_DIM

    while True:
        out_path = str(default_out or bundle_output(Path(base_dat)))
        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()

        def safe_add(y: int, x: int, text: str, attr: int = 0) -> None:
            if y < 0 or y >= max_y or x >= max_x - 1:
                return
            try:
                stdscr.addstr(y, x, _truncate(text, max_x - x - 1), attr)
            except curses.error:
                pass

        # Title
        safe_add(0, 1, "ID-52E App Hub · 交互式模块打包", c_title)
        safe_add(1, 1, "─" * max(10, max_x - 3), c_dim)

        # Column header & rows (use display-width padding so CJK and selected rows stay aligned)
        w_status = 4
        w_id = max(2, max((len(str(s.app_id)) for s in specs), default=2))
        w_name = max(12, max((_display_width(s.name) for s in specs), default=12))
        w_tag = 6
        header = (
            f" {_pad('状态', w_status)}  {_pad('ID', w_id, 'right')}  "
            f"{_pad('模块', w_name)}  {_pad('标签', w_tag, 'center')}  说明"
        )
        safe_add(2, 1, header, curses.A_BOLD)
        y = 3
        for idx, spec in enumerate(specs):
            is_on = spec.name in selected
            check = "[✓]" if (spec.required or is_on) else "[ ]"
            tag = spec.tag or ("必装" if spec.required else "可选")
            status_cell = f" {_pad(check, w_status)}"
            id_name = f"  {_pad(str(spec.app_id), w_id, 'right')}  {_pad(spec.name, w_name)}  "
            tag_cell = _pad(tag, w_tag, "center")
            tail = f"  {spec.summary}"
            if idx == cursor:
                safe_add(y, 1, _pad(status_cell + id_name + tag_cell + tail, max(20, max_x - 3)), c_sel)
            else:
                status_attr = c_req if spec.required else (c_on if is_on else c_dim)
                tag_attr = c_req if spec.required else (c_warn if spec.migrating_to_sd else (c_on if tag == "推荐" else c_dim))
                text_attr = c_dim if (spec.migrating_to_sd and not is_on) else 0
                x = 1
                safe_add(y, x, status_cell, status_attr)
                x += _display_width(status_cell)
                safe_add(y, x, id_name, text_attr)
                x += _display_width(id_name)
                safe_add(y, x, tag_cell, tag_attr)
                x += _display_width(tag_cell)
                safe_add(y, x, tail, text_attr)
            y += 1

        # Config section
        y += 1
        safe_add(y, 1, "─" * max(10, max_x - 3), c_dim)
        y += 1
        if bank1_ver:
            ver_disp = f"{bank1_ver} (底包 {base_bank1_cur})" if base_bank1_cur else bank1_ver
        elif base_bank1_cur and base_bank1_next:
            ver_disp = f"自动哈希 (当前 {base_bank1_cur} -> {base_bank1_next})"
        elif base_bank1_cur:
            ver_disp = f"当前 {base_bank1_cur} (无法自动生成，请手动指定)"
        else:
            ver_disp = "自动哈希"
        opt_count = len(selected & optional_names)
        sel_summary = f"{len(selected)}/{len(specs)} (可选 {opt_count}/{len(optional_names)}，必装 {len(required_names)})"
        safe_add(y, 1, f"已选模块 : {sel_summary}", c_on if opt_count else c_warn)
        y += 1
        safe_add(y, 1, f"输出路径 : {out_path}   (按 o 修改)")
        y += 1
        safe_add(y, 1, f"基础底包 : {base_dat}   (按 b 修改)")
        y += 1
        safe_add(y, 1, f"Bank1版本: {ver_disp}   (按 v 修改)")
        y += 1
        if "sd_loader" in selected:
            sd_disp = f"开启 -> {sd_apps_dir}" if export_sd_apps else "关闭（独立制作请运行 uv run id52 sd-app -I）"
            safe_add(y, 1, f"导出.APP : {sd_disp}   (按 s 切换)", c_on if export_sd_apps else c_dim)
        else:
            safe_add(y, 1, "导出.APP : 未启用 sd_loader（启用后可联动导出动态应用）", c_dim)

        # Status & help footer
        footer_y = max(y + 2, max_y - 2)
        if footer_y < max_y:
            safe_add(footer_y - 1, 1, status, c_warn)
            safe_add(
                footer_y,
                1,
                "↑↓ 移动  Space 开关  r 推荐  a 全选  n 清空  o 输出  b 底包  v 版本  s 导出APP  Enter 构建  q 退出",
                c_dim,
            )

        stdscr.refresh()
        ch = stdscr.getch()

        if ch in (ord("q"), ord("Q"), 27):
            return None
        if ch in (curses.KEY_UP, ord("k")):
            cursor = (cursor - 1) % len(specs)
        elif ch in (curses.KEY_DOWN, ord("j")):
            cursor = (cursor + 1) % len(specs)
        elif ch == ord(" "):
            status = _apply_toggle(specs[cursor].name, selected, registry)
        elif ch in (ord("r"), ord("R")):
            selected = set(recommended_names)
            status = f"已恢复默认推荐组合 ({len(selected)} 个模块)"
        elif ch in (ord("a"), ord("A")):
            selected = set(registry)
            status = f"已全选全部 {len(selected)} 个模块"
        elif ch in (ord("n"), ord("N")):
            selected = set(required_names)
            status = "已清空可选模块（除必装模块外，至少选择 1 个模块后再构建）"
        elif ch in (ord("o"), ord("O")):
            val = _prompt_line(stdscr, max_y - 1, "输出 .dat 路径", out_path)
            if val is not None:
                default_out = Path(val)
                status = f"输出路径已设为 {val}"
        elif ch in (ord("b"), ord("B")):
            val = _prompt_line(stdscr, max_y - 1, "基础底包路径", base_dat)
            if val is not None:
                base_dat = val
                base_bank1_cur, base_bank1_next = _read_base_bank1(base_dat)
                status = f"基础底包已设为 {base_dat}"
        elif ch in (ord("s"), ord("S")):
            if "sd_loader" not in selected:
                status = "请先启用 sd_loader 再开启同步导出 SD .APP"
            elif not export_sd_apps:
                export_sd_apps = True
                val = _prompt_line(stdscr, max_y - 1, "SD .APP 导出目录（回车默认）", sd_apps_dir)
                if val is not None:
                    sd_apps_dir = val
                status = f"构建 .dat 后将同步导出就绪 SD .APP 到 {sd_apps_dir}"
            else:
                export_sd_apps = False
                status = "已关闭同步导出 SD .APP"
        elif ch in (ord("v"), ord("V")):
            from tools._id52 import update as update_tool

            prompt_lbl = (
                f"Bank 1 版本（当前 {base_bank1_cur}，输入 auto 恢复自动）"
                if base_bank1_cur
                else "Bank 1 版本（输入 auto 恢复自动）"
            )
            val = _prompt_line(stdscr, max_y - 1, prompt_lbl, bank1_ver or "auto")
            if val is not None:
                if val.lower() == "auto":
                    bank1_ver = ""
                    status = (
                        f"Bank 1 版本已恢复自动哈希 ({base_bank1_cur} -> {base_bank1_next})"
                        if base_bank1_cur and base_bank1_next
                        else "Bank 1 版本已恢复自动哈希"
                    )
                else:
                    try:
                        bank1_ver = update_tool.validate_bank1_version(val)
                        status = f"Bank 1 版本已设为 {bank1_ver}"
                    except ValueError as exc:
                        status = str(exc)
        elif ch in (curses.KEY_ENTER, 10, 13):
            if not (selected & optional_names):
                status = "除必装模块外，请至少选择 1 个可选模块后再按 Enter 构建"
                continue
            ordered = [s.name for s in specs if s.name in selected]
            return TuiSelection(
                modules=ordered,
                out_path=Path(out_path),
                base_dat=Path(base_dat),
                bank1_version=bank1_ver or None,
                export_sd_apps_dir=Path(sd_apps_dir) if (export_sd_apps and "sd_loader" in selected) else None,
            )


def _fallback_prompt(
    registry: dict[str, ModuleSpec],
    *,
    default_out: Path,
    default_base: Path,
    default_selected: set[str],
    default_bank1: str | None,
    color: bool = False,
) -> TuiSelection | None:
    """Simple numbered interactive prompt if curses is unavailable."""
    print(render_modules_table(registry, color=color))
    specs = list(registry.values())
    required_names = {s.name for s in specs if s.required}
    optional_names = {s.name for s in specs if not s.required}
    default_ids = ",".join(str(s.app_id) for s in specs if s.name in default_selected and not s.required)
    raw_sel = input(f"\n输入要安装的可选模块 ID 或名称（逗号分隔，回车默认 [{default_ids}]，q 退出）: ").strip()
    if raw_sel.lower() == "q":
        return None
    if not raw_sel:
        chosen_set = (set(default_selected) & optional_names) | required_names
    else:
        by_id = {str(s.app_id): s.name for s in specs}
        chosen_set = set(required_names)
        for token in raw_sel.split(","):
            tok = token.strip()
            if tok in by_id:
                chosen_set.add(by_id[tok])
            elif tok in registry:
                chosen_set.add(tok)
            elif tok:
                print(f"未知模块: {tok}")
                return None
    if not (chosen_set & optional_names):
        print("除必装模块外，请至少选择 1 个可选模块。")
        return None
    chosen = [s.name for s in specs if s.name in chosen_set]
    out_raw = input(f"输出路径 [{default_out}]: ").strip()
    return TuiSelection(
        modules=chosen,
        out_path=Path(out_raw) if out_raw else default_out,
        base_dat=default_base,
        bank1_version=default_bank1,
    )


def run_bundle_tui(
    registry: dict[str, ModuleSpec],
    *,
    default_out: Path | None,
    default_base: Path,
    default_selected: list[str] | None = None,
    default_bank1: str | None = None,
    plain: bool = False,
) -> TuiSelection | None:
    """Launch interactive curses module selector, falling back to plain prompt if needed."""
    sel = (
        set(default_selected)
        if default_selected is not None
        else {k for k, s in registry.items() if s.default_selected or s.required}
    )
    try:
        return curses.wrapper(
            _curses_selector,
            registry,
            default_out=default_out,
            default_base=default_base,
            default_selected=sel,
            default_bank1=default_bank1,
        )
    except (curses.error, OSError):
        return _fallback_prompt(
            registry,
            default_out=default_out or bundle_output(default_base),
            default_base=default_base,
            default_selected=sel,
            default_bank1=default_bank1,
            color=supports_color(plain=plain),
        )
