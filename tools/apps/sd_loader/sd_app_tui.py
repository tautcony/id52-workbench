"""Interactive TUI, CLI builder, and verifier for ID-52E microSD dynamic apps (.APP / ABI v1).

Provides:
  - Central SD .APP registry (`get_sd_app_registry`) tracking ready and migrating apps
  - Container & RxDisassembler verification (`inspect_sd_app`, `verify_app_disassembly`)
  - Optional FAT16 test SD image packer (`write_fat16_apps_image`) placing files in `ID-52/Apps/`
  - Interactive curses TUI (`run_sd_app_tui`) with graceful numbered-prompt fallback
  - CLI entry point wired to `id52 sd-app` (supports `-i`, `-I`, `--tui`, `--list`, `--build`, `--inspect`)
"""

from __future__ import annotations

import argparse
import curses
import struct
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from emu.core.memory import MemoryBus
from tools._id52.rxdis import RxDisassembler
from tools.analysis import sd_image
from tools.analysis.paths import SD_APPS
from tools.apps import bundle_tui, nes, sd_files, storage_dump
from tools.apps.sd_loader import demo_app
from tools.apps.sd_loader import format as app_fmt

DEFAULT_SD_APPS_DIR = SD_APPS
DEFAULT_FAT16_IMG = SD_APPS / "id52-sd-apps.img"


@dataclass(frozen=True)
class SdAppSpec:
    """Descriptor for a registered microSD .APP target."""

    slug: str
    filename: str
    title: str
    summary: str
    status: str  # "ready" | "migrating"
    builder: Callable[[], tuple[bytes, dict[str, int]]] | None = None
    source_module: str = ""

    @property
    def ready(self) -> bool:
        return self.status == "ready" and self.builder is not None


@dataclass(frozen=True)
class SdAppReport:
    """Verification & size report for a built or inspected .APP file."""

    slug: str
    path: Path
    title: str
    abi_major: int
    file_size: int
    code_size: int
    code_len: int | None
    bss_size: int
    asset_size: int
    crc32: int
    disasm_checked: bool
    app_ver: int = 0
    required_caps: int = 0
    min_api_size: int = 0
    unknown_opcodes: tuple[tuple[str, str], ...] = ()

    @property
    def abi_ver(self) -> int:
        return self.abi_major

    @property
    def version_str(self) -> str:
        return app_fmt.format_app_ver(self.app_ver)

    @property
    def arena_used(self) -> int:
        return self.code_size + self.bss_size

    @property
    def disasm_ok(self) -> bool:
        return (not self.disasm_checked) or (len(self.unknown_opcodes) == 0)


@dataclass
class SdAppTuiSelection:
    """User configuration returned by `run_sd_app_tui`."""

    slugs: list[str]
    out_dir: Path
    check_disasm: bool = True
    fat16_img: Path | None = None


def get_sd_app_registry() -> dict[str, SdAppSpec]:
    """Return all registered SD .APP targets (ready + migrating)."""
    specs = [
        SdAppSpec(
            slug="hello",
            filename="HELLO.APP",
            title="Hello RAM App",
            summary="示例计数器与调色交互应用（ABI v1 参考模板）",
            status="ready",
            builder=demo_app.build_hello_app,
            source_module="tools/apps/sd_loader/demo_app.py",
        ),
        SdAppSpec(
            slug="sd_files",
            filename="SD_FILES.APP",
            title=getattr(sd_files, "APP_TITLE", "SD_FILES"),
            summary="SD 卡文件管理器（目录浏览、HEX/TEXT 查看与删除）",
            status="ready" if hasattr(sd_files, "build_sd_files_app_with_info") else "migrating",
            builder=getattr(sd_files, "build_sd_files_app_with_info", None),
            source_module="tools/apps/sd_files",
        ),
        SdAppSpec(
            slug="sd_dump",
            filename="SD_DUMP.APP",
            title=getattr(storage_dump, "APP_TITLE", "SD_DUMP"),
            summary="全存储空间转储至 TF 卡（NVM/RAM + DIAG/SPCC/OSIS）",
            status="ready" if hasattr(storage_dump, "build_sd_dump_app_with_info") else "migrating",
            builder=getattr(storage_dump, "build_sd_dump_app_with_info", None),
            source_module="tools/apps/storage_dump",
        ),
        SdAppSpec(
            slug="nes",
            filename="NES.APP",
            title=nes.APP_TITLE,
            summary="NES 模拟器（NROM，同目录 GAME.NES）",
            status="ready",
            builder=nes.build_nes_app,
            source_module="tools/apps/nes",
        ),
    ]
    return {s.slug: s for s in specs}


def verify_app_disassembly(payload: bytes, code_len: int | None = None) -> list[tuple[str, str]]:
    """Disassemble RX71M code inside a .APP payload at APP_LOAD_BASE and return unknown opcodes."""
    mem = MemoryBus(bytes(0x200000), b"")
    for i, b in enumerate(payload):
        mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
    dis = RxDisassembler(mem)
    pc = app_fmt.APP_LOAD_BASE
    end = app_fmt.APP_LOAD_BASE + (code_len if code_len is not None else len(payload))
    unknown: list[tuple[str, str]] = []
    while pc < end:
        txt, length = dis.disasm(pc)
        if "???" in txt or txt.startswith(".byte"):
            unknown.append((hex(pc), txt))
        pc += max(1, length)
    return unknown


def inspect_sd_app(
    app_path: Path,
    *,
    slug: str = "",
    code_len: int | None = None,
    check_disasm: bool = True,
) -> SdAppReport:
    """Read, validate, and optionally disassemble an existing .APP binary."""
    raw = app_path.read_bytes()
    hdr, payload, _ = app_fmt.unpack_sd_app(raw)
    unknown: list[tuple[str, str]] = []
    if check_disasm:
        # When code_len is unknown (standalone --inspect), disassemble only up to rodata if known,
        # otherwise disassemble from entry points or skip trailing ASCII rodata.
        if code_len is not None:
            unknown = verify_app_disassembly(payload, code_len=code_len)
        else:
            # Verify entry points are decodable instructions without failing on trailing ASCII rodata
            mem = MemoryBus(bytes(0x200000), b"")
            for i, b in enumerate(payload):
                mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
            dis = RxDisassembler(mem)
            for off in (hdr.off_on_enter, hdr.off_on_key, hdr.off_on_render, hdr.off_on_exit):
                pc = app_fmt.APP_LOAD_BASE + off
                txt, _ = dis.disasm(pc)
                if "???" in txt or txt.startswith(".byte"):
                    unknown.append((hex(pc), txt))
    return SdAppReport(
        slug=slug or app_path.stem.lower(),
        path=app_path,
        title=hdr.title,
        abi_major=hdr.abi_major,
        file_size=len(raw),
        code_size=hdr.code_size,
        code_len=code_len,
        bss_size=hdr.bss_size,
        asset_size=hdr.asset_size,
        crc32=hdr.crc32,
        disasm_checked=check_disasm,
        app_ver=hdr.app_ver,
        required_caps=hdr.required_caps,
        min_api_size=hdr.min_api_size,
        unknown_opcodes=tuple(unknown),
    )


def _to_fat83(name: str) -> bytes:
    """Convert an 8.3 filename (e.g. 'HELLO.APP' or 'ID-52') into an 11-byte FAT directory name."""
    upper = name.upper()
    if "." in upper:
        stem, ext = upper.split(".", 1)
    else:
        stem, ext = upper, ""
    if not stem or len(stem) > 8 or len(ext) > 3:
        raise ValueError(f"FAT16 8.3 filename required for test image, got {name!r}")
    return stem.ljust(8).encode("ascii") + ext.ljust(3).encode("ascii")


def write_fat16_apps_image(app_files: list[tuple[str, bytes]], out_img: Path) -> Path:
    """Create a 16 MiB FAT16 SD image containing ``ID-52/Apps/<filename>`` for EmuSession tests."""
    img = sd_image.make_fat16_image(16 * 1024 * 1024, b"ID52APPS")
    sector = sd_image.SECTOR
    start_lba = struct.unpack_from("<I", img, 446 + 8)[0]
    base = start_lba * sector
    spc = img[base + 13]
    reserved = struct.unpack_from("<H", img, base + 14)[0]
    nfats = img[base + 16]
    root_entries = struct.unpack_from("<H", img, base + 17)[0]
    fat_sectors = struct.unpack_from("<H", img, base + 22)[0]
    root_sectors = (root_entries * 32 + sector - 1) // sector

    fat_off = base + reserved * sector
    root_off = base + (reserved + nfats * fat_sectors) * sector
    data_off = root_off + root_sectors * sector
    cluster_bytes = spc * sector

    next_cluster = 2

    def alloc_clusters(n: int) -> int:
        nonlocal next_cluster
        first = next_cluster
        for i in range(n):
            val = (first + i + 1) if (i + 1 < n) else 0xFFFF
            for f in range(nfats):
                struct.pack_into("<H", img, fat_off + f * fat_sectors * sector + (first + i) * 2, val)
        next_cluster += n
        return first

    def cluster_offset(cl: int) -> int:
        return data_off + (cl - 2) * cluster_bytes

    def init_dir_cluster(cl: int, parent_cl: int) -> None:
        off = cluster_offset(cl)
        img[off : off + 11] = b".          "
        img[off + 11] = 0x10
        struct.pack_into("<H", img, off + 26, cl)
        img[off + 32 : off + 43] = b"..         "
        img[off + 43] = 0x10
        struct.pack_into("<H", img, off + 58, parent_cl)

    # Create /ID-52 directory (cluster 2) and /ID-52/APPS directory (cluster 3)
    id52_cl = alloc_clusters(1)
    init_dir_cluster(id52_cl, 0)
    # Root entry 0 is volume label; write ID-52 at entry 1
    img[root_off + 32 : root_off + 43] = _to_fat83("ID-52")
    img[root_off + 43] = 0x10
    struct.pack_into("<H", img, root_off + 58, id52_cl)

    apps_cl = alloc_clusters(1)
    init_dir_cluster(apps_cl, id52_cl)
    id52_off = cluster_offset(id52_cl)
    img[id52_off + 64 : id52_off + 75] = _to_fat83("APPS")
    img[id52_off + 75] = 0x10
    struct.pack_into("<H", img, id52_off + 90, apps_cl)

    # Populate /ID-52/APPS/<filename>
    apps_dir_off = cluster_offset(apps_cl)
    entry_off = apps_dir_off + 64  # after '.' and '..'
    for fname, content in app_files:
        need = max(1, (len(content) + cluster_bytes - 1) // cluster_bytes)
        first_cl = alloc_clusters(need)
        file_off = cluster_offset(first_cl)
        img[file_off : file_off + len(content)] = content
        img[entry_off : entry_off + 11] = _to_fat83(fname)
        img[entry_off + 11] = 0x20
        struct.pack_into("<HI", img, entry_off + 26, first_cl, len(content))
        entry_off += 32

    out_img.parent.mkdir(parents=True, exist_ok=True)
    out_img.write_bytes(img)
    return out_img


def build_sd_apps(
    slugs: list[str],
    *,
    out_dir: Path = DEFAULT_SD_APPS_DIR,
    check_disasm: bool = True,
    fat16_img: Path | None = None,
) -> list[SdAppReport]:
    """Build and verify the requested ready SD .APP targets."""
    registry = get_sd_app_registry()
    if not slugs:
        raise ValueError("No SD .APP targets selected")

    out_dir.mkdir(parents=True, exist_ok=True)
    reports: list[SdAppReport] = []
    packed_files: list[tuple[str, bytes]] = []

    for slug in slugs:
        if slug not in registry:
            raise ValueError(f"Unknown SD .APP {slug!r}; available: {', '.join(registry)}")
        spec = registry[slug]
        if not spec.ready or spec.builder is None:
            raise ValueError(f"SD .APP {slug!r} ({spec.filename}) is still migrating and not buildable yet")
        app_bytes, meta = spec.builder()
        out_path = out_dir / spec.filename
        out_path.write_bytes(app_bytes)
        code_len = meta.get("code_len") if "code_len" in meta else meta.get("code_bytes")
        rep = inspect_sd_app(
            out_path,
            slug=spec.slug,
            code_len=code_len,
            check_disasm=check_disasm,
        )
        if not rep.disasm_ok:
            raise ValueError(f"Disassembly check failed for {spec.filename}: {rep.unknown_opcodes[:5]}")
        reports.append(rep)
        packed_files.append((spec.filename, app_bytes))

    if fat16_img is not None:
        write_fat16_apps_image(packed_files, fat16_img)

    return reports


def render_sd_apps_table(registry: dict[str, SdAppSpec], *, color: bool = False) -> str:
    headers = ["应用", "输出文件名", "状态", "说明"]
    rows: list[list[str]] = []
    for s in registry.values():
        if s.ready:
            badge = bundle_tui._c("就绪", bundle_tui._GREEN + bundle_tui._BOLD, color=color)
        else:
            badge = bundle_tui._c("迁移中", bundle_tui._YELLOW, color=color)
        rows.append([
            bundle_tui._c(s.slug, bundle_tui._BOLD, color=color),
            s.filename,
            badge,
            s.summary,
        ])
    lines = [bundle_tui._c("ID-52E microSD 动态应用（ABI v1）列表", bundle_tui._BOLD + bundle_tui._CYAN, color=color)]
    lines.extend(
        bundle_tui._draw_table(headers, rows, aligns=["left", "left", "center", "left"], color=color)
    )
    return "\n".join(lines)


def render_sd_app_report(
    reports: list[SdAppReport],
    *,
    out_dir: Path | None = None,
    fat16_img: Path | None = None,
    inspect_only: bool = False,
    color: bool = False,
) -> str:
    title = " ID-52E SD .APP 镜像校验 " if inspect_only else " ID-52E SD .APP 构建结果 "
    meta_rows: list[tuple[str, str]] = []
    if out_dir is not None:
        meta_rows.append(("输出目录", str(out_dir)))
    elif len(reports) == 1:
        meta_rows.append(("目标文件", str(reports[0].path)))
    meta_rows.append(("应用数量", f"{len(reports)} 个  |  ABI v{app_fmt.APP_ABI_MAJOR}  |  Arena {app_fmt.APP_ARENA_SIZE // 1024} KiB @ {app_fmt.APP_LOAD_BASE:#010x}"))
    if fat16_img is not None:
        meta_rows.append(("FAT16 镜像", f"{fat16_img} (ID-52/Apps/)"))
    meta_rows.append(("电台部署路径", "microSD 根目录 ID-52/Apps/  (机内 C:\\ID-52\\Apps\\)"))

    inner_w = max(58, max(bundle_tui._display_width(f" {k}  {v} ") for k, v in meta_rows) + 4)
    label_w = max(bundle_tui._display_width(k) for k, _ in meta_rows)
    top_fill = max(0, inner_w - bundle_tui._display_width(title) - 1)
    lines: list[str] = [
        bundle_tui._c("╭─", bundle_tui._DIM, color=color)
        + bundle_tui._c(title, bundle_tui._BOLD + bundle_tui._GREEN, color=color)
        + bundle_tui._c("─" * top_fill + "╮", bundle_tui._DIM, color=color)
    ]
    sep = bundle_tui._c("│", bundle_tui._DIM, color=color)
    for k, v in meta_rows:
        content = f" {bundle_tui._c(bundle_tui._pad(k, label_w), bundle_tui._DIM, color=color)}  {v} "
        lines.append(f"{sep}{bundle_tui._pad(content, inner_w)}{sep}")
    lines.append(bundle_tui._c("╰" + "─" * inner_w + "╯", bundle_tui._DIM, color=color))

    lines.append("")
    lines.append(bundle_tui._c("产物明细", bundle_tui._BOLD, color=color))
    headers = ["文件", "标题", "版本", "总大小", "Code+RO", ".bss", "CRC32", "反汇编"]
    rows: list[list[str]] = []
    for r in reports:
        if not r.disasm_checked:
            dis_str = bundle_tui._c("跳过", bundle_tui._DIM, color=color)
        elif r.disasm_ok:
            dis_str = bundle_tui._c("0 未知", bundle_tui._GREEN, color=color)
        else:
            dis_str = bundle_tui._c(f"{len(r.unknown_opcodes)} 异常", bundle_tui._RED, color=color)
        rows.append([
            bundle_tui._c(r.path.name, bundle_tui._BOLD, color=color),
            r.title,
            r.version_str,
            f"{r.file_size} B",
            f"{r.code_size} B",
            f"{r.bss_size} B",
            f"{r.crc32:#010x}",
            dis_str,
        ])
    lines.extend(
        bundle_tui._draw_table(
            headers,
            rows,
            aligns=["left", "left", "left", "right", "right", "right", "left", "center"],
            color=color,
        )
    )

    lines.append("")
    lines.append(bundle_tui._c(f"SRAM Arena 占用（上限 {app_fmt.APP_ARENA_SIZE // 1024} KiB）", bundle_tui._BOLD, color=color))
    name_w = max(bundle_tui._display_width(r.path.name) for r in reports)
    for r in reports:
        free = max(0, app_fmt.APP_ARENA_SIZE - r.arena_used)
        bar = bundle_tui._progress_bar(r.arena_used, app_fmt.APP_ARENA_SIZE, width=22, color=color)
        detail = (
            f"已用 {bundle_tui._fmt_size_compact(r.arena_used):>8} / {app_fmt.APP_ARENA_SIZE / 1024:.1f} KiB  ·  "
            f"剩余 {bundle_tui._fmt_bytes_pair(free)}"
        )
        lines.append(f"  {bundle_tui._pad(r.path.name, name_w)}  {bar}  {detail}")

    return "\n".join(lines)


def _curses_sd_app_selector(
    stdscr: curses.window,
    registry: dict[str, SdAppSpec],
    *,
    default_out_dir: Path,
    default_selected: set[str],
    default_check_disasm: bool,
    default_fat16_img: Path | None,
) -> SdAppTuiSelection | None:
    specs = list(registry.values())
    ready_slugs = {s.slug for s in specs if s.ready}
    selected = set(default_selected) & ready_slugs
    out_dir = str(default_out_dir)
    check_disasm = default_check_disasm
    fat16_enabled = default_fat16_img is not None
    cursor = 0
    status = "按 Space 勾选就绪应用，Enter 构建并校验，q 退出"

    curses.curs_set(0)
    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)
        curses.init_pair(2, curses.COLOR_GREEN, -1)
        curses.init_pair(3, curses.COLOR_YELLOW, -1)
        curses.init_pair(4, curses.COLOR_BLACK, curses.COLOR_CYAN)
        curses.init_pair(5, curses.COLOR_RED, -1)

    c_title = curses.color_pair(1) | curses.A_BOLD if curses.has_colors() else curses.A_BOLD
    c_on = curses.color_pair(2) | curses.A_BOLD if curses.has_colors() else curses.A_BOLD
    c_warn = curses.color_pair(3) if curses.has_colors() else curses.A_NORMAL
    c_sel = curses.color_pair(4) | curses.A_BOLD if curses.has_colors() else curses.A_REVERSE
    c_dim = curses.A_DIM

    while True:
        fat16_path = str(default_fat16_img or Path(out_dir) / DEFAULT_FAT16_IMG.name)
        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()

        def safe_add(y: int, x: int, text: str, attr: int = 0) -> None:
            if y < 0 or y >= max_y or x >= max_x - 1:
                return
            try:
                stdscr.addstr(y, x, bundle_tui._truncate(text, max_x - x - 1), attr)
            except curses.error:
                pass

        safe_add(0, 1, "ID-52E microSD 动态应用（.APP / ABI v1）· 交互式制作工具", c_title)
        safe_add(1, 1, "─" * max(10, max_x - 3), c_dim)

        w_chk = 4
        w_slug = max(10, max((bundle_tui._display_width(s.slug) for s in specs), default=10))
        w_file = max(12, max((bundle_tui._display_width(s.filename) for s in specs), default=12))
        w_stat = 6
        header = (
            f" {bundle_tui._pad('选择', w_chk)}  {bundle_tui._pad('应用', w_slug)}  "
            f"{bundle_tui._pad('输出文件', w_file)}  {bundle_tui._pad('状态', w_stat, 'center')}  说明"
        )
        safe_add(2, 1, header, curses.A_BOLD)

        y = 3
        for idx, spec in enumerate(specs):
            is_on = spec.slug in selected
            if not spec.ready:
                chk = "[-]"
                stat_txt = "迁移中"
            else:
                chk = "[✓]" if is_on else "[ ]"
                stat_txt = "就绪"
            prefix = f" {bundle_tui._pad(chk, w_chk)}"
            mid = f"  {bundle_tui._pad(spec.slug, w_slug)}  {bundle_tui._pad(spec.filename, w_file)}  "
            stat_cell = bundle_tui._pad(stat_txt, w_stat, "center")
            tail = f"  {spec.summary}"
            if idx == cursor:
                safe_add(y, 1, bundle_tui._pad(prefix + mid + stat_cell + tail, max(20, max_x - 3)), c_sel)
            else:
                chk_attr = c_warn if not spec.ready else (c_on if is_on else c_dim)
                stat_attr = c_on if spec.ready else c_warn
                x = 1
                safe_add(y, x, prefix, chk_attr)
                x += bundle_tui._display_width(prefix)
                safe_add(y, x, mid, 0 if spec.ready else c_dim)
                x += bundle_tui._display_width(mid)
                safe_add(y, x, stat_cell, stat_attr)
                x += bundle_tui._display_width(stat_cell)
                safe_add(y, x, tail, 0 if spec.ready else c_dim)
            y += 1

        y += 1
        safe_add(y, 1, "─" * max(10, max_x - 3), c_dim)
        y += 1
        safe_add(
            y,
            1,
            f"已选应用 : {len(selected)}/{len(ready_slugs)} 个就绪（迁移中 {len(specs) - len(ready_slugs)} 个）",
            c_on if selected else c_warn,
        )
        y += 1
        safe_add(y, 1, f"输出目录 : {out_dir}   (按 o 修改，可直接指向 SD 卡 ID-52/Apps)")
        y += 1
        safe_add(
            y,
            1,
            f"反汇编门禁: {'开启 (0 未知指令校验)' if check_disasm else '关闭'}   (按 d 切换)",
            c_on if check_disasm else c_dim,
        )
        y += 1
        fat_disp = f"开启 -> {fat16_path}" if fat16_enabled else "关闭 (仅输出 .APP 文件)"
        safe_add(y, 1, f"FAT16 镜像: {fat_disp}   (按 m 切换/修改)")

        footer_y = max(y + 2, max_y - 2)
        if footer_y < max_y:
            safe_add(footer_y - 1, 1, status, c_warn)
            safe_add(
                footer_y,
                1,
                "↑↓ 移动  Space 开关  a 全选就绪  n 清空  o 输出目录  d 反汇编  m FAT16镜像  Enter 构建  q 退出",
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
            spec = specs[cursor]
            if not spec.ready:
                status = f"{spec.slug} ({spec.filename}) 仍在从 {spec.source_module} 迁移至 SD .APP，暂不可构建"
            elif spec.slug in selected:
                selected.remove(spec.slug)
                status = f"已取消 {spec.filename}"
            else:
                selected.add(spec.slug)
                status = f"已勾选 {spec.filename}"
        elif ch in (ord("a"), ord("A")):
            selected = set(ready_slugs)
            status = f"已全选 {len(selected)} 个就绪应用"
        elif ch in (ord("n"), ord("N")):
            selected.clear()
            status = "已清空选择"
        elif ch in (ord("o"), ord("O")):
            val = bundle_tui._prompt_line(stdscr, max_y - 1, "输出目录", out_dir)
            if val is not None:
                out_dir = val
                status = f"输出目录已设为 {out_dir}"
        elif ch in (ord("d"), ord("D")):
            check_disasm = not check_disasm
            status = f"反汇编门禁已{'开启' if check_disasm else '关闭'}"
        elif ch in (ord("m"), ord("M")):
            if not fat16_enabled:
                fat16_enabled = True
                val = bundle_tui._prompt_line(stdscr, max_y - 1, "FAT16 测试镜像路径（回车默认）", fat16_path)
                if val is not None:
                    default_fat16_img = Path(val)
                    fat16_path = val
                status = f"将同时打包 FAT16 测试镜像: {fat16_path}"
            else:
                fat16_enabled = False
                status = "已关闭 FAT16 测试镜像输出"
        elif ch in (curses.KEY_ENTER, 10, 13):
            if not selected:
                status = "请至少勾选 1 个就绪的 SD .APP 再按 Enter 构建"
                continue
            ordered = [s.slug for s in specs if s.slug in selected]
            return SdAppTuiSelection(
                slugs=ordered,
                out_dir=Path(out_dir),
                check_disasm=check_disasm,
                fat16_img=Path(fat16_path) if fat16_enabled else None,
            )


def _fallback_sd_app_prompt(
    registry: dict[str, SdAppSpec],
    *,
    default_out_dir: Path,
    default_selected: set[str],
    default_check_disasm: bool,
    default_fat16_img: Path | None,
    color: bool = False,
) -> SdAppTuiSelection | None:
    print(render_sd_apps_table(registry, color=color))
    ready_specs = [s for s in registry.values() if s.ready]
    default_csv = ",".join(s.slug for s in ready_specs if s.slug in default_selected)
    raw = input(f"\n输入要构建的 SD .APP 名称（逗号分隔，回车默认 [{default_csv}]，q 退出）: ").strip()
    if raw.lower() == "q":
        return None
    if not raw:
        chosen = [s.slug for s in ready_specs if s.slug in default_selected]
    else:
        chosen = []
        for tok in raw.split(","):
            slug = tok.strip()
            if not slug:
                continue
            if slug not in registry:
                print(f"未知应用: {slug}")
                return None
            if not registry[slug].ready:
                print(f"{slug} 仍在迁移中，暂不可构建")
                return None
            if slug not in chosen:
                chosen.append(slug)
    if not chosen:
        print("请至少选择 1 个就绪应用。")
        return None
    out_raw = input(f"输出目录 [{default_out_dir}]: ").strip()
    return SdAppTuiSelection(
        slugs=chosen,
        out_dir=Path(out_raw) if out_raw else default_out_dir,
        check_disasm=default_check_disasm,
        fat16_img=default_fat16_img,
    )


def run_sd_app_tui(
    registry: dict[str, SdAppSpec] | None = None,
    *,
    default_out_dir: Path = DEFAULT_SD_APPS_DIR,
    default_selected: list[str] | None = None,
    default_check_disasm: bool = True,
    default_fat16_img: Path | None = None,
    plain: bool = False,
) -> SdAppTuiSelection | None:
    """Launch interactive curses selector for SD .APP building, with plain prompt fallback."""
    reg = registry if registry is not None else get_sd_app_registry()
    sel = (
        set(default_selected)
        if default_selected is not None
        else {k for k, s in reg.items() if s.ready}
    )
    try:
        return curses.wrapper(
            _curses_sd_app_selector,
            reg,
            default_out_dir=default_out_dir,
            default_selected=sel,
            default_check_disasm=default_check_disasm,
            default_fat16_img=default_fat16_img,
        )
    except (curses.error, OSError):
        return _fallback_sd_app_prompt(
            reg,
            default_out_dir=default_out_dir,
            default_selected=sel,
            default_check_disasm=default_check_disasm,
            default_fat16_img=default_fat16_img,
            color=bundle_tui.supports_color(plain=plain),
        )


def _parse_csv(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or ():
        for part in v.split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="id52 sd-app",
        description="ID-52E microSD 动态应用（.APP / ABI v1）制作、校验与打包工具",
    )
    ap.add_argument("-i", "-I", "--tui", action="store_true", help="启动交互式 TUI 选择并制作 .APP")
    ap.add_argument("--list", dest="list_apps", action="store_true", help="列出全部已注册的 SD .APP 及迁移状态")
    ap.add_argument("--build", action="append", help="构建指定 .APP（逗号分隔，可重复）")
    ap.add_argument("--all", action="store_true", help="构建全部已就绪的 SD .APP")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_SD_APPS_DIR, help="输出 .APP 目录（默认 build/sd_apps）")
    ap.add_argument("--fat16-img", type=Path, help="同时生成包含 ID-52/Apps/*.APP 的 16 MiB FAT16 测试 SD 镜像")
    ap.add_argument("--inspect", type=Path, help="校验已有 .APP 的头部、ABI、CRC32 与反汇编入口")
    ap.add_argument("--no-disasm", action="store_true", help="跳过 RX71M 反汇编门禁校验")
    ap.add_argument("--plain", "--no-color", dest="plain", action="store_true", help="禁用 ANSI 颜色输出")
    args = ap.parse_args(argv)

    color = bundle_tui.supports_color(plain=args.plain)
    registry = get_sd_app_registry()

    if args.list_apps:
        print(render_sd_apps_table(registry, color=color))
        return 0

    if args.inspect:
        rep = inspect_sd_app(args.inspect, check_disasm=not args.no_disasm)
        print(render_sd_app_report([rep], inspect_only=True, color=color))
        return 0 if rep.disasm_ok else 1

    build_list = _parse_csv(args.build)
    no_explicit = not (args.all or build_list)
    use_tui = args.tui or (no_explicit and sys.stdin.isatty() and sys.stdout.isatty())

    if use_tui:
        choice = run_sd_app_tui(
            registry,
            default_out_dir=args.out_dir,
            default_selected=build_list or None,
            default_check_disasm=not args.no_disasm,
            default_fat16_img=args.fat16_img,
            plain=args.plain,
        )
        if choice is None:
            print("已取消 SD .APP 构建。")
            return 0
        slugs = choice.slugs
        out_dir = choice.out_dir
        check_disasm = choice.check_disasm
        fat16_img = choice.fat16_img
    else:
        slugs = [k for k, s in registry.items() if s.ready] if (args.all or not build_list) else build_list
        out_dir = args.out_dir
        check_disasm = not args.no_disasm
        fat16_img = args.fat16_img

    reports = build_sd_apps(
        slugs,
        out_dir=out_dir,
        check_disasm=check_disasm,
        fat16_img=fat16_img,
    )
    print(render_sd_app_report(reports, out_dir=out_dir, fat16_img=fat16_img, color=color))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
