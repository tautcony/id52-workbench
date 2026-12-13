#!/usr/bin/env python3
"""Create review collages from the already-rendered main-flow PNG outputs."""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image


def load_size(path: Path, expected: tuple[int, int]) -> Image.Image:
    image = Image.open(path).convert("RGB")
    if image.size != expected:
        raise ValueError(f"{path}: expected {expected[0]}x{expected[1]}, got {image.size}")
    return image


def join_horizontal(paths: list[Path], output: Path) -> tuple[int, int]:
    images = [load_size(path, (320, 280)) for path in paths]
    result = Image.new("RGB", (sum(image.width for image in images), 280))
    offset = 0
    for image in images:
        result.paste(image, (offset, 0))
        offset += image.width
    result.save(output)
    return result.size


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, default=Path("build/zh"))
    args = parser.parse_args()
    build_dir = args.build_dir

    display_paths = [build_dir / "page_en.png", build_dir / "page_jp.png",
                     build_dir / "page_zh_real.png"]
    display_output = build_dir / "page_en-jp-zh_splice.png"
    display_size = join_horizontal(display_paths, display_output)
    print("Display source images:", *display_paths)
    print("Display splice:", display_output, display_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
