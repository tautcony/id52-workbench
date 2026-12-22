"""Prepare independent firmware fixtures from factory inputs, never from a running device."""

import argparse
import json
import shutil
from pathlib import Path

from emu.utils.icf import load_eeprom_file
from tools._id52 import dat, pack, preview
from tools.analysis.paths import DEFAULT_EEPROM, FIXTURES
from tools.analysis.research import pcode


def prepare_display() -> None:
    zh = FIXTURES / "zh"
    common = ["--components", str(FIXTURES / "127"), "--out", str(zh)]
    if preview.main(["inject", *common]):
        raise RuntimeError("Glyph injection failed")
    if preview.main(
        ["patch", *common, "--patched", str(zh / "component4.patched.bin"), "--mapping", str(zh / "glyphs.json")]
    ):
        raise RuntimeError("Display patch failed")
    if pack.main(
        ["--base", "52E127.dat", "--src", str(zh / "pack_input"), "--out", str(zh / "52E127-zh-proto-verify-only.dat")]
    ):
        raise RuntimeError("Candidate verification failed")
    c1 = (zh / "component1.patched.bin").read_bytes()
    c4 = (zh / "component4.patched.bin").read_bytes()
    patch = zh / "patch.json"
    pcode.prepare(c1, c4, patch=patch, glyph_dir=FIXTURES / "p1_render")
    entries = json.loads(patch.read_text(encoding="utf-8"))["entries"]
    rows = sorted(
        (e for e in entries if e["key"] != "set.display.item"), key=lambda e: (e["key"] != "title", e["slot_offset"])
    )
    labels = FIXTURES / "p1_loop"
    labels.mkdir(exist_ok=True)
    (labels / "labels.bin").write_bytes(
        b"".join(bytes.fromhex(e["after_hex"]).split(b"\0", 1)[0].ljust(64, b"\0") for e in rows)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, help="Import the two independent manual screenshots")
    parser.add_argument("--pcode-frame", type=Path, help="Import an independent Ghidra reference frame")
    args = parser.parse_args()
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for version in ("122", "123", "125", "126", "127"):
        source = Path(f"52E{version}.dat")
        if version != "127" and not source.is_file():
            print(f"Skipping unavailable {source}")
            continue
        target = FIXTURES / version
        target.mkdir(exist_ok=True)
        images, _ = dat.unpack(source.read_bytes())
        for name, data in images:
            (target / name).write_bytes(data)
    icf = Path("52_JPN_250909.icf")
    if icf.is_file():
        shutil.copyfile(icf, FIXTURES / icf.name)
        DEFAULT_EEPROM.write_bytes(load_eeprom_file(icf))
    if args.inventory:
        target = FIXTURES / "inventory"
        target.mkdir(exist_ok=True)
        for name in ("basic-ui-001.png", "ui-002.png"):
            shutil.copyfile(args.inventory / name, target / name)
    prepare_display()
    if args.pcode_frame:
        if args.pcode_frame.stat().st_size != pcode.FB_SIZE:
            parser.error("Unexpected P-code frame size")
        shutil.copyfile(args.pcode_frame, FIXTURES / "p1_render/text.bin")
    print(FIXTURES)


if __name__ == "__main__":
    main()
