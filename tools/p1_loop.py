#!/usr/bin/env python3
"""Run patched P1 strings through Ghidra PCode and render one framebuffer."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import id52_dat
import id52_zh_proto


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--c1", type=Path, default=ROOT / "build/zh/component1.patched.bin")
    parser.add_argument("--c4", type=Path, default=ROOT / "build/zh/component4.patched.bin")
    parser.add_argument("--font", type=int, default=0, help="font index for title and menu rows")
    parser.add_argument("--selected-ramp", type=lambda x: int(x, 0), default=0x0C)
    parser.add_argument("--normal-ramp", type=lambda x: int(x, 0), default=0x0A)
    parser.add_argument("--ghidra", type=Path, default=Path(os.environ.get(
        "GHIDRA", "/Users/tautcony/Tools/ghidra_12.0_PUBLIC/support/analyzeHeadless")))
    args = parser.parse_args()

    c1 = args.c1.read_bytes()
    c4 = args.c4.read_bytes()
    patch = json.loads((ROOT / "build/zh/patch.json").read_text(encoding="utf-8"))
    # The parent "Display" list item opens this page; it is not one of its rows.
    entries = [entry for entry in patch["entries"]
               if not entry.get("synthetic") and entry["key"] != "set.display.item"]
    entries.sort(key=lambda entry: (entry["key"] != "title", entry["slot_offset"]))
    if not entries or entries[0]["key"] != "title":
        raise SystemExit("patch has no page title")
    fonts = id52_dat.read_fonts(c1, c4)
    if not 0 <= args.font < len(fonts):
        raise SystemExit(f"font index out of range: {args.font}")

    glyph_map_path = ROOT / "build/zh/glyphs.json"
    glyph_data = json.loads(glyph_map_path.read_text(encoding="utf-8"))
    mapping = {char: int(code, 0) for char, code in glyph_data["mapping"].items()}
    all_hanzi = {ch for entry in entries for ch in entry["zh"]
                 if id52_zh_proto.is_hanzi(ch)}
    absent = sorted(all_hanzi - mapping.keys())
    if absent:
        raise SystemExit(f"glyph mapping is missing Chinese characters: {''.join(absent)}")
    for entry in entries:
        font_index = args.font
        for char in sorted({ch for ch in entry["zh"] if id52_zh_proto.is_hanzi(ch)}):
            glyph = id52_dat.glyph_of(fonts[font_index], c4, mapping[char])
            if glyph is None or glyph.get("empty") or glyph.get("advance", 0) <= 0:
                raise SystemExit(f"font {font_index} has no nonempty glyph for {char!r} "
                                 f"at 0x{mapping[char]:04x}")

    label_data = bytearray()
    expected = []
    positions = []
    for entry in entries:
        if entry["key"] == "title":
            positions.append((id52_zh_proto.TITLE_X, id52_zh_proto.TITLE_Y))
        else:
            row_index = len(positions) - 1
            parent_x = id52_zh_proto.ROW_PARENT_X
            parent_y = id52_zh_proto.ROW_TOP + row_index * id52_zh_proto.ROW_PITCH
            row_x, row_y, _, _ = id52_zh_proto.row_text_rect(c1, parent_x, parent_y)
            positions.append((row_x, row_y))
    for entry in entries:
        raw = c1[entry["slot_offset"]:entry["slot_offset"] + entry["slot_size"]]
        patched = bytes.fromhex(entry["after_hex"])
        if raw != patched:
            raise ValueError(f"{entry['key']}: C1 slot does not match patch.json after_hex")
        text = raw.split(b"\0", 1)[0]
        expected_text, missing = id52_zh_proto.encode_zh(entry["zh"], mapping)
        if missing:
            raise SystemExit(f"{entry['key']}: unmapped Chinese characters: {''.join(missing)}")
        if text != expected_text:
            raise SystemExit(f"{entry['key']}: patched string does not match the current "
                             "Chinese text and glyph mapping")
        if len(text) > 64:
            raise ValueError(f"{entry['key']}: string exceeds 64-byte staging buffer")
        label_data.extend(text.ljust(64, b"\0"))
        font_index = args.font
        expected.append(id52_zh_proto.run_text(text, fonts[font_index], c4, mode=1)["advance_px"])

    out_dir = ROOT / "build/p1_loop"
    out_dir.mkdir(parents=True, exist_ok=True)
    labels_path = out_dir / "labels.bin"
    labels_path.write_bytes(label_data)
    frame_path = out_dir / f"font{args.font}.fb"
    png_path = out_dir / f"font{args.font}.png"
    frame_path.unlink(missing_ok=True)
    png_path.unlink(missing_ok=True)
    script = ROOT / "tools/ghidra/P1Loop.java"

    with tempfile.TemporaryDirectory(prefix="id52-p1-loop-") as tmp:
        temp = Path(tmp)
        scripts = temp / "scripts"
        scripts.mkdir()
        project = temp / "project"
        project.mkdir()
        shutil.copy2(script, scripts / script.name)
        cmd = [str(args.ghidra), str(project), "p1loop",
               "-import", str(ROOT / "build/127/component1.elf"), "-noanalysis",
               "-scriptPath", str(scripts), "-postScript", script.name,
               str(args.c1.resolve()), str(args.c4.resolve()), str(labels_path.resolve()),
               hex(args.selected_ramp), hex(args.normal_ramp), ",".join(map(str, expected)),
               ";".join(f"{x},{y}" for x,y in positions),
               str(args.font), str(frame_path.resolve()), str(len(entries))]
        run = subprocess.run(cmd, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
        print(run.stdout)
        if run.returncode:
            raise SystemExit(f"Ghidra PCode run failed with status {run.returncode}")
        import re
        results = re.findall(r"item=(\d+) bytes=(\d+) ok=(\w+) pc=([0-9a-f]+) width=(\d+) expected=(\d+)", run.stdout)
        if len(results) != len(entries):
            raise SystemExit(f"expected {len(entries)} PCode results, found {len(results)}")
        for index, (item, byte_count, ok, pc, width, want) in enumerate(results):
            if int(item) != index or ok != "true" or int(pc, 16) != 0xB000 or width != want or width != str(expected[index]):
                raise SystemExit(f"invalid PCode result for row {index}: {results[index]}")
        if not frame_path.is_file() or frame_path.stat().st_size != 0x280 * 280:
            raise SystemExit("PCode did not produce a complete fresh framebuffer")

    subprocess.run([sys.executable, str(ROOT / "tools/id52_fb2png.py"),
                    str(frame_path), str(png_path)], cwd=ROOT, check=True)
    print(f"expected advances: {expected}")
    print(f"framebuffer: {frame_path}")
    print(f"image: {png_path}")


if __name__ == "__main__":
    main()
