#!/usr/bin/env python3
"""Run the firmware text renderer and validate PCode measurements and frames."""

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from tools._id52 import dat, preview
from tools.analysis.paths import PREVIEW

ROOT = Path(__file__).resolve().parents[3]
GHIDRA_SCRIPTS = ROOT / "tools/analysis"

PATCH = PREVIEW / "patch.json"
GLYPH_DIR = PREVIEW / "p1_render"
FB_WIDTH, FB_HEIGHT, FB_STRIDE = 320, 280, 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT


def prepare(c1, c4, row_font=0, *, patch=PATCH, glyph_dir=GLYPH_DIR):
    data = json.loads(patch.read_text())
    fonts = dat.read_fonts(c1, c4)
    # The Display entry belongs to the parent menu.
    entries = [x for x in data["entries"]
               if not x.get("synthetic") and x["key"] != "set.display.item"]
    entries.sort(key=lambda x: (x["key"] != "title", x["slot_offset"]))
    if not entries or entries[0]["key"] != "title":
        raise ValueError("patch has no page title")
    specs = []
    row_index = 0
    for item in entries:
        is_title = item["key"] == "title"
        font = fonts[preview.TITLE_FONT] if is_title else fonts[row_font]
        raw = c1[item["slot_offset"] : item["slot_offset"] + item["slot_size"]]
        assert raw.hex() == item["after_hex"], f"patched slot mismatch: {item['key']}"
        raw = raw.split(b"\0", 1)[0]
        measured = preview.run_text(raw, font, c4, mode=1)
        if is_title:
            x, y = preview.TITLE_X, preview.TITLE_Y
            row_x = x
            ramp = 0x0A
            bottom = preview.HEADER_H
            budget = preview.PAGE_W - 24
        else:
            parent_x = preview.ROW_PARENT_X
            parent_y = preview.ROW_TOP + row_index * preview.ROW_PITCH
            row_x, row_y, row_width, row_height = preview.row_text_rect(c1, parent_x, parent_y)
            x = row_x
            y = row_y
            ramp = 0x0C if row_index == 0 else 0x0A
            bottom = row_y + row_height
            budget = row_width
        for event in measured["events"]:
            code = int(event["code"], 16)
            g = dat.glyph_of(font, c4, code)
            if g is None:
                raise ValueError(f"font lookup miss {code:04x} in font {font['index']}")
            advance = g["advance"]
            if event["width_px"] != advance:
                raise ValueError(f"measure/descriptor width mismatch: {code:04x}")
            if not g.get("empty"):
                glyph_x = x
                draw_width = max(0, min(advance, budget - (glyph_x - (5 if is_title else row_x))))
                draw_height = max(0, min(g["height"], bottom - y - g["top"]))
                if draw_width and draw_height:
                    specs.append(
                        f"{g['offset']},{draw_width},{draw_height},{(advance + 1) // 2},{y + g['top']},{glyph_x},{ramp}"
                    )
            x += advance
        if not is_title:
            row_index += 1
    glyph_dir.mkdir(parents=True, exist_ok=True)
    (glyph_dir / "spec.txt").write_text(";".join(specs) + "\n")
    print(
        f"prepared {len(entries)} strings, {len(specs)} glyphs from patched c1/c4; real advances summed from descriptors"
    )


def render_expected(c1, c4, *, glyph_dir=GLYPH_DIR):
    specs = (glyph_dir / "spec.txt").read_text().strip().split(";")
    expected = bytearray(FB_SIZE)
    for spec in specs:
        off, width, height, stride, top, x, ramp = map(int, spec.split(","))
        palette = struct.unpack_from(">16H", c1, 0x41790 + 0x6A + ramp * 32)
        for row in range(height):
            source = off + row * stride
            y = top + row
            if y < 0 or y >= FB_HEIGHT:
                continue
            for col in range(width):
                packed = c4[source + col // 2]
                level = (packed >> (4 if col % 2 == 0 else 0)) & 0xF
                if level == 15:
                    continue
                pixel = palette[level]
                target = y * FB_STRIDE + (x + col) * 2
                expected[target : target + 2] = struct.pack("<H", pixel)
    return bytes(expected)


def verify_frame(frame, c1, c4, *, glyph_dir=GLYPH_DIR):
    if len(frame) != FB_SIZE:
        raise AssertionError(f"frame size {len(frame)} != {FB_SIZE}")
    expected = render_expected(c1, c4, glyph_dir=glyph_dir)
    if frame != expected:
        mismatch = next(i for i, (a, b) in enumerate(zip(frame, expected)) if a != b)
        raise AssertionError(
            f"frame mismatch at byte 0x{mismatch:x}: got {frame[mismatch : mismatch + 2].hex()} expected {expected[mismatch : mismatch + 2].hex()}"
        )
    return sum(expected[i : i + 2] != b"\0\0" for i in range(0, FB_SIZE, 2))


def _work_paths(parser, argv):
    parser.add_argument("--work-dir", type=Path, default=PREVIEW, help="预览工作目录（默认 %(default)s）")
    args = parser.parse_args(argv)
    args.work_dir = args.work_dir.resolve()
    args.c1 = args.c1 or args.work_dir / "component1.patched.bin"
    args.c4 = args.c4 or args.work_dir / "component4.patched.bin"
    return args


def render_main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(prog="id52 text render-glyphs", description="生成字形清单，逐字绘制菜单并核对参考帧")
    parser.add_argument("--backend", choices=("emu", "ghidra"), default="ghidra",
                        help="使用 RX 模拟器或 Ghidra PCode（默认 ghidra）")
    parser.add_argument("--component1", dest="c1", type=Path)
    parser.add_argument("--component4", "--ext", dest="c4", type=Path)
    parser.add_argument("--row-font", type=int, default=0)
    parser.add_argument("--prepare-only", action="store_true", help="仅根据中文组件生成字形清单")
    ghidra = parser.add_argument_group("Ghidra")
    ghidra.add_argument("--verify", type=Path, help="验证已有的小端 RGB565 帧，跳过 Ghidra 执行")
    ghidra.add_argument("--ghidra", help="analyzeHeadless 路径")
    emu = parser.add_argument_group("RX 模拟器")
    emu.add_argument("--rom", type=Path, help="执行绘制函数的 ROM，默认使用原厂 component1")
    emu.add_argument("--spec", type=Path, help="使用已有字形清单，跳过清单生成")
    emu.add_argument("--out", type=Path, help="大端 RGB565 输出路径")
    emu.add_argument("--compare", type=Path, help="小端参考帧，默认在 text.bin 存在时比对")
    args = _work_paths(parser, argv)
    glyph_dir = args.work_dir / "p1_render"
    if args.backend == "ghidra" and any((args.rom, args.spec, args.out, args.compare)):
        parser.error("--rom、--spec、--out 和 --compare 仅用于 --backend emu")
    if args.backend == "emu" and (args.verify or args.ghidra):
        parser.error("--verify 和 --ghidra 仅用于 --backend ghidra")
    if args.prepare_only and (args.spec or args.verify or args.out or args.compare):
        parser.error("--prepare-only 不能同时指定清单输入、渲染输出或参考帧")
    if args.compare and not args.compare.is_file():
        parser.error(f"找不到参考帧 {args.compare}")

    c4 = args.c4.read_bytes()
    c1 = args.c1.read_bytes()
    if not args.spec:
        prepare(c1, c4, args.row_font, patch=args.work_dir / "patch.json", glyph_dir=glyph_dir)
    if args.prepare_only:
        return 0
    if args.backend == "emu":
        from .glyphs import render_frame

        reference = glyph_dir / "text.bin"
        return render_frame(
            args.rom or args.work_dir / "components/component1.bin", c4,
            args.spec or glyph_dir / "spec.txt", args.out or glyph_dir / "emu_text.bin",
            args.compare or (reference if reference.is_file() else None),
        )

    if args.verify:
        frame = args.verify.read_bytes()
    else:
        ghidra = args.ghidra or os.environ.get("GHIDRA", "analyzeHeadless")
        if not shutil.which(ghidra):
            parser.error("找不到 analyzeHeadless，请指定 --ghidra 或使用 --backend emu")
        specs = (glyph_dir / "spec.txt").read_text().strip()
        log_path = glyph_dir / "text.log"
        with tempfile.TemporaryDirectory(prefix="id52-glyphs-") as project:
            frame_path = Path(project) / "text.bin"
            with log_path.open("w") as log:
                run = subprocess.run(
                    [ghidra, project, "glyphs", "-import", str(args.work_dir / "components/component1.elf"),
                     "-noanalysis", "-scriptPath", str(GHIDRA_SCRIPTS / "pcode"),
                     "-postScript", "PcodeRunLine.java", "0", str(frame_path), specs,
                     str(Path(args.c4).resolve())],
                    cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                )
            if run.returncode or not frame_path.is_file():
                raise SystemExit(f"PCode rendering failed. See {log_path}")
            frame = frame_path.read_bytes()

    count = verify_frame(frame, c1, c4, glyph_dir=glyph_dir)
    if args.verify is None:
        (glyph_dir / "text.bin").write_bytes(frame)
        write_frame_png(frame, glyph_dir / "text.png")
    print(f"pixel verification passed: original per-state ramps, "
          f"{FB_WIDTH}x{FB_HEIGHT}, ink_pixels={count}, text pixels match")
    return 0


def write_frame_png(raw: bytes, out: Path) -> None:
    canvas = preview.Canvas(FB_WIDTH, FB_HEIGHT, "#000000")
    for index, (value,) in enumerate(struct.iter_unpack("<H", raw[:FB_SIZE])):
        y, x = divmod(index, FB_WIDTH)
        canvas.set_rgb(x, y, preview.rgb565_to_rgb888(value))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(canvas.png())


def frame_png_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 frame-png", description="将 320×280 RGB565 帧缓冲转成 PNG")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    raw = args.source.read_bytes()
    if len(raw) < FB_SIZE:
        parser.error(f"帧缓冲过短：{len(raw)} < {FB_SIZE}")
    write_frame_png(raw, args.output)
    print(f"写出 {args.output}")
    return 0


def measure_main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(prog="id52 text measure-width", description="测量菜单标题和各行文字的像素宽度")
    ap.add_argument("--c1", type=Path)
    ap.add_argument("--c4", type=Path)
    ap.add_argument("--row-font", type=int, default=0, help="font index for the title and menu rows")
    ap.add_argument(
        "--ghidra",
        type=Path,
        default=Path(
            os.environ.get(
                "GHIDRA",
                "analyzeHeadless",
            )
        ),
    )
    args = _work_paths(ap, argv)
    c1 = args.c1.read_bytes()
    patch = json.loads((args.work_dir / "patch.json").read_text())
    entries = [x for x in patch["entries"]
               if not x.get("synthetic") and x["key"] != "set.display.item"]
    entries.sort(key=lambda x: (x["key"] != "title", x["slot_offset"]))
    if not entries or entries[0]["key"] != "title":
        raise SystemExit("patch has no page title")
    rows = []
    expected = []
    c4 = args.c4.read_bytes()
    fonts = dat.read_fonts(c1, c4)
    for x in entries:
        raw = c1[x["slot_offset"] : x["slot_offset"] + x["slot_size"]].split(b"\0", 1)[
            0
        ]
        patch_raw = bytes.fromhex(x["after_hex"]).split(b"\0", 1)[0]
        if raw != patch_raw:
            raise ValueError(
                f"{x['key']}: c1 slot bytes do not match patch.json after_hex"
            )
        if len(raw) > 64:
            raise SystemExit("label exceeds staging buffer")
        rows.append(raw + b"\0" * (64 - len(raw)))
        fi = args.row_font
        expected.append(preview.run_text(raw, fonts[fi], c4, mode=1)["advance_px"])
    out = args.work_dir / "p1-measure-input.bin"
    out.write_bytes(b"".join(rows))
    print("expected advances via dat.read_fonts/preview.run_text:", expected)
    print("patched c1 bytes:", len(c1), "c4 glyph image:", len(c4))
    print("input bytes written:", out)
    ghidra = Path(args.ghidra)
    with tempfile.TemporaryDirectory(prefix="p1-measure-") as td:
        td = Path(td)
        (td / "proj").mkdir()
        (td / "scripts").mkdir()
        shutil.copy2(
            GHIDRA_SCRIPTS / "pcode/MeasureP1.java", td / "scripts/MeasureP1.java"
        )
        cmd = [
            str(ghidra),
            str(td / "proj"),
            "p1measure",
            "-import",
            str(args.work_dir / "components/component1.elf"),
            "-noanalysis",
            "-scriptPath",
            str(td / "scripts"),
            "-postScript",
            "MeasureP1.java",
            str(args.c1.resolve()),
            str(out),
            str(args.c4.resolve()),
            str(args.row_font),
            str(len(entries)),
        ]
        run = subprocess.run(
            cmd, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
    matches = re.findall(
        r"line=(\d+) bytes=(\d+) measure_ok=(\w+) stop=([0-9a-f]+) consumed=(\d+) advance=(\d+)",
        run.stdout,
    )
    runpath = args.work_dir / f"p1-measure-run-font{args.row_font}.txt"
    runpath.write_text(
        "\n".join(
            f"line={i} bytes={b} ok={ok} stop={pc} consumed={n} advance={w}"
            for i, b, ok, pc, n, w in matches
        )
        + "\n"
    )
    actual = [int(x[5]) for x in matches]
    print("PCode advances:", actual)
    if (
        run.returncode
        or len(matches) != len(entries)
        or actual != expected
        or any(x[2] != "true" or x[3] != "fff122ee" or x[1] != x[4] for x in matches)
    ):
        print(run.stdout[-5000:], file=sys.stderr)
        raise SystemExit("PCode and Python expected results differ")
    print(f"PASS: all {len(entries)} PCode advances match (title plus real menu rows)")


def loop_main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(prog="id52 text render-lines", description="执行固件的整行文字绘制循环")
    parser.add_argument("--c1", type=Path)
    parser.add_argument("--c4", type=Path)
    parser.add_argument("--font", type=int, default=0, help="font index for title and menu rows")
    parser.add_argument("--selected-ramp", type=lambda x: int(x, 0), default=0x0C)
    parser.add_argument("--normal-ramp", type=lambda x: int(x, 0), default=0x0A)
    parser.add_argument("--ghidra", type=Path, default=Path(os.environ.get(
        "GHIDRA", "analyzeHeadless")))
    args = _work_paths(parser, argv)

    c1 = args.c1.read_bytes()
    c4 = args.c4.read_bytes()
    patch = json.loads((args.work_dir / "patch.json").read_text(encoding="utf-8"))
    # The Display entry belongs to the parent menu.
    entries = [entry for entry in patch["entries"]
               if not entry.get("synthetic") and entry["key"] != "set.display.item"]
    entries.sort(key=lambda entry: (entry["key"] != "title", entry["slot_offset"]))
    if not entries or entries[0]["key"] != "title":
        raise SystemExit("patch has no page title")
    fonts = dat.read_fonts(c1, c4)
    if not 0 <= args.font < len(fonts):
        raise SystemExit(f"font index out of range: {args.font}")

    glyph_map_path = args.work_dir / "glyphs.json"
    glyph_data = json.loads(glyph_map_path.read_text(encoding="utf-8"))
    mapping = {char: int(code, 0) for char, code in glyph_data["mapping"].items()}
    all_hanzi = {ch for entry in entries for ch in entry["zh"]
                 if preview.is_hanzi(ch)}
    absent = sorted(all_hanzi - mapping.keys())
    if absent:
        raise SystemExit(f"glyph mapping is missing Chinese characters: {''.join(absent)}")
    for entry in entries:
        font_index = args.font
        for char in sorted({ch for ch in entry["zh"] if preview.is_hanzi(ch)}):
            glyph = dat.glyph_of(fonts[font_index], c4, mapping[char])
            if glyph is None or glyph.get("empty") or glyph.get("advance", 0) <= 0:
                raise SystemExit(f"font {font_index} has no nonempty glyph for {char!r} "
                                 f"at 0x{mapping[char]:04x}")

    label_data = bytearray()
    expected = []
    positions = []
    for entry in entries:
        if entry["key"] == "title":
            positions.append((preview.TITLE_X, preview.TITLE_Y))
        else:
            row_index = len(positions) - 1
            parent_x = preview.ROW_PARENT_X
            parent_y = preview.ROW_TOP + row_index * preview.ROW_PITCH
            row_x, row_y, _, _ = preview.row_text_rect(c1, parent_x, parent_y)
            positions.append((row_x, row_y))
    for entry in entries:
        raw = c1[entry["slot_offset"]:entry["slot_offset"] + entry["slot_size"]]
        patched = bytes.fromhex(entry["after_hex"])
        if raw != patched:
            raise ValueError(f"{entry['key']}: C1 slot does not match patch.json after_hex")
        text = raw.split(b"\0", 1)[0]
        expected_text, missing = preview.encode_zh(entry["zh"], mapping)
        if missing:
            raise SystemExit(f"{entry['key']}: unmapped Chinese characters: {''.join(missing)}")
        if text != expected_text:
            raise SystemExit(f"{entry['key']}: patched string does not match the current "
                             "Chinese text and glyph mapping")
        if len(text) > 64:
            raise ValueError(f"{entry['key']}: string exceeds 64-byte staging buffer")
        label_data.extend(text.ljust(64, b"\0"))
        font_index = args.font
        expected.append(preview.run_text(text, fonts[font_index], c4, mode=1)["advance_px"])

    out_dir = args.work_dir / "p1_loop"
    out_dir.mkdir(parents=True, exist_ok=True)
    labels_path = out_dir / "labels.bin"
    labels_path.write_bytes(label_data)
    frame_path = out_dir / f"font{args.font}.fb"
    png_path = out_dir / f"font{args.font}.png"
    frame_path.unlink(missing_ok=True)
    png_path.unlink(missing_ok=True)
    script = GHIDRA_SCRIPTS / "pcode/P1Loop.java"

    with tempfile.TemporaryDirectory(prefix="id52-p1-loop-") as tmp:
        temp = Path(tmp)
        scripts = temp / "scripts"
        scripts.mkdir()
        project = temp / "project"
        project.mkdir()
        shutil.copy2(script, scripts / script.name)
        cmd = [str(args.ghidra), str(project), "p1loop",
               "-import", str(args.work_dir / "components/component1.elf"), "-noanalysis",
               "-scriptPath", str(scripts), "-postScript", script.name,
               str(args.c1.resolve()), str(args.c4.resolve()), str(labels_path.resolve()),
               hex(args.selected_ramp), hex(args.normal_ramp), ",".join(map(str, expected)),
               ";".join(f"{x},{y}" for x,y in positions),
               str(args.font), str(frame_path.resolve()), str(len(entries))]
        run = subprocess.run(cmd, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
        print(run.stdout)
        if run.returncode:
            raise SystemExit(f"PCode run failed with status {run.returncode}")
        results = re.findall(r"item=(\d+) bytes=(\d+) ok=(\w+) pc=([0-9a-f]+) width=(\d+) expected=(\d+)", run.stdout)
        if len(results) != len(entries):
            raise SystemExit(f"expected {len(entries)} PCode results, found {len(results)}")
        for index, (item, _byte_count, ok, pc, width, want) in enumerate(results):
            if int(item) != index or ok != "true" or int(pc, 16) != 0xB000 or width != want or width != str(expected[index]):
                raise SystemExit(f"invalid PCode result for row {index}: {results[index]}")
        if not frame_path.is_file() or frame_path.stat().st_size != 0x280 * 280:
            raise SystemExit("PCode did not produce a complete fresh framebuffer")

    write_frame_png(frame_path.read_bytes(), png_path)
    print(f"expected advances: {expected}")
    print(f"framebuffer: {frame_path}")
    print(f"image: {png_path}")
