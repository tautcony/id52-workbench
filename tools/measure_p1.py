#!/usr/bin/env python3
"""Prepare real patched P1 labels for Ghidra's PCode measurement run."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import id52_dat as core
import id52_zh_proto as proto

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--c1", type=Path, default=ROOT / "build/zh/component1.patched.bin")
    ap.add_argument("--c4", type=Path, default=ROOT / "build/zh/component4.patched.bin")
    ap.add_argument("--row-font", type=int, default=0, help="font index for the title and menu rows")
    ap.add_argument(
        "--ghidra",
        type=Path,
        default=Path(
            os.environ.get(
                "GHIDRA",
                "/Users/tautcony/Tools/ghidra_12.0_PUBLIC/support/analyzeHeadless",
            )
        ),
    )
    args = ap.parse_args()
    c1 = args.c1.read_bytes()
    patch = json.loads((ROOT / "build/zh/patch.json").read_text())
    entries = [x for x in patch["entries"]
               if not x.get("synthetic") and x["key"] != "set.display.item"]
    entries.sort(key=lambda x: (x["key"] != "title", x["slot_offset"]))
    if not entries or entries[0]["key"] != "title":
        raise SystemExit("patch has no page title")
    rows = []
    expected = []
    c4 = args.c4.read_bytes()
    fonts = core.read_fonts(c1, c4)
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
        expected.append(proto.run_text(raw, fonts[fi], c4, mode=1)["advance_px"])
    out = ROOT / "build/zh/p1-measure-input.bin"
    out.write_bytes(b"".join(rows))
    print("expected advances via id52_dat.read_fonts/id52_zh_proto.run_text:", expected)
    print("patched c1 bytes:", len(c1), "c4 glyph image:", len(c4))
    print("input bytes written:", out)
    ghidra = Path(args.ghidra)
    with tempfile.TemporaryDirectory(prefix="p1-measure-") as td:
        td = Path(td)
        (td / "proj").mkdir()
        (td / "scripts").mkdir()
        shutil.copy2(
            ROOT / "tools/ghidra/MeasureP1.java", td / "scripts/MeasureP1.java"
        )
        cmd = [
            str(ghidra),
            str(td / "proj"),
            "p1measure",
            "-import",
            str(ROOT / "build/127/component1.elf"),
            "-noanalysis",
            "-scriptPath",
            str(td / "scripts"),
            "-postScript",
            "MeasureP1.java",
            str(args.c1),
            str(out),
            str(args.c4),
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
    runpath = ROOT / f"build/zh/p1-measure-run-font{args.row_font}.txt"
    runpath.write_text(
        "\n".join(
            f"line={i} bytes={b} ok={ok} stop={pc} consumed={n} advance={w}"
            for i, b, ok, pc, n, w in matches
        )
        + "\n"
    )
    actual = [int(x[5]) for x in matches]
    print("Ghidra PCode advances:", actual)
    if (
        run.returncode
        or len(matches) != len(entries)
        or actual != expected
        or any(x[2] != "true" or x[3] != "fff122ee" or x[1] != x[4] for x in matches)
    ):
        print(run.stdout[-5000:], file=sys.stderr)
        raise SystemExit("PCode and Python expected results differ")
    print(f"PASS: all {len(entries)} PCode advances match (title plus real menu rows)")


if __name__ == "__main__":
    main()
