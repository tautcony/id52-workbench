"""Asset extractor for Screen Saver (ID-52 PLUS logos -> local PNGs).

Re-extracts assets from `52PLUSE113.dat`:
    python3 -m tools.apps.screensaver.extract_assets

`id52 bundle` reads `assets/manifest.json` and `assets/*.png` directly.
"""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path
from struct import unpack_from

from PIL import Image

from tools._id52 import dat
from tools.analysis.paths import ASSET_OUTPUT

PLUS_SHA256 = "6003a147bdc8fc95c595b34febfe57e8b36a5ea663e89ef9429e242f375060bc"
GENERATED = ASSET_OUTPUT / "screensaver"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def rgb565_be_to_image(pixels: bytes, w: int, h: int) -> Image.Image:
    """Decode big-endian RGB565 bytes to RGB888 PIL Image (lossless round-trip)."""
    out = bytearray(w * h * 3)
    j = 0
    for i in range(0, len(pixels), 2):
        v = (pixels[i] << 8) | pixels[i + 1]
        r5 = (v >> 11) & 0x1F
        g6 = (v >> 5) & 0x3F
        b5 = v & 0x1F
        out[j] = (r5 << 3) | (r5 >> 2)
        out[j + 1] = (g6 << 2) | (g6 >> 4)
        out[j + 2] = (b5 << 3) | (b5 >> 2)
        j += 3
    return Image.frombytes("RGB", (w, h), bytes(out))


def image_to_rgb565_be(img: Image.Image) -> bytes:
    """Encode an RGB PIL Image to big-endian RGB565 bytes."""
    rgb = img.convert("RGB")
    pixels = rgb.tobytes()
    out = bytearray(rgb.width * rgb.height * 2)
    j = 0
    for i in range(0, len(pixels), 3):
        r, g, b = pixels[i], pixels[i + 1], pixels[i + 2]
        v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        out[j] = v >> 8
        out[j + 1] = v & 0xFF
        j += 2
    return bytes(out)


def extract(plus_dat: Path = Path("52PLUSE113.dat"), out_dir: Path = GENERATED) -> None:
    raw = plus_dat.read_bytes()
    if sha256(raw).hexdigest() != PLUS_SHA256:
        raise ValueError(f"Expected unmodified 52PLUSE113.dat at {plus_dat}")
    components, _ = dat.unpack(raw)
    rom, flash = components[0][1], components[3][1]

    out_dir.mkdir(parents=True, exist_ok=True)
    assets = unpack_from(">I4xI4xI4xI4x", rom, 0x54330 - 0x8000)
    theme_names = ("light", "dark")

    addr_to_file: dict[int, str] = {}
    slots: list[dict[str, object]] = []

    for theme in range(2):
        table = 0x44944 - 0x8000 + theme * 0xC04 + 1228
        for slot, asset in enumerate(assets):
            (index,) = unpack_from(">I", rom, table + 4 * asset)
            w, h, addr = unpack_from(">HHI", flash, 0xD673C0 + (index - 42) * 8)
            if addr not in addr_to_file:
                start = addr - 0x5000000
                pixels = flash[start : start + 2 * w * h]
                if not (0 < w < 320 and 0 < h < 280 and len(pixels) == 2 * w * h):
                    raise ValueError(f"Invalid PLUS logo at {addr:#x}")
                img = rgb565_be_to_image(pixels, w, h)
                # Verify 100% bit-exact RGB565 round-trip
                if image_to_rgb565_be(img) != pixels:
                    raise ValueError(f"RGB565 round-trip mismatch for {theme_names[theme]}_slot{slot}")
                fname = f"logo_{theme_names[theme]}_slot{slot}.png"
                img.save(out_dir / fname, format="PNG")
                addr_to_file[addr] = fname
            slots.append(
                {
                    "theme": theme_names[theme],
                    "slot": slot,
                    "file": addr_to_file[addr],
                    "width": w,
                    "height": h,
                }
            )

    manifest = {
        "source": "52PLUSE113.dat",
        "source_sha256": PLUS_SHA256,
        "slots": slots,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Extracted {len(addr_to_file)} unique PNG logos ({len(slots)} slots) -> {out_dir}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=GENERATED, help="Asset directory (default: %(default)s)")
    extract(out_dir=parser.parse_args().out)
