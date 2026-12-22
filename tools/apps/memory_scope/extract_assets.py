"""Asset extractor for Memory Scope (ID-52 PLUS code snippets & labels).

Re-extracts snippets from `52PLUSE113.dat`:
    python3 -m tools.apps.memory_scope.extract_assets

`id52 bundle` reads `assets/plus_snippets.json` directly.
"""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path

from tools._id52 import dat
from tools.analysis.paths import ASSET_OUTPUT

PLUS_SHA256 = "6003a147bdc8fc95c595b34febfe57e8b36a5ea663e89ef9429e242f375060bc"
GENERATED = ASSET_OUTPUT / "memory_scope"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"

RX_RANGES = {
    "center": (0xC3D18, 0xC3D51),
    "group": (0xC46E0, 0xC4866),
    "step": (0xD6435, 0xD64B3),
    "linear": (0xF00A7, 0xF01CC),
}


def extract(plus_dat: Path = Path("52PLUSE113.dat"), out_dir: Path = GENERATED) -> None:
    raw = plus_dat.read_bytes()
    if sha256(raw).hexdigest() != PLUS_SHA256:
        raise ValueError(f"Expected unmodified 52PLUSE113.dat at {plus_dat}")
    components, _ = dat.unpack(raw)
    plus_rom = components[0][1]
    plus_rx = dat.word_swap(bytes(0x8000) + plus_rom)

    out_dir.mkdir(parents=True, exist_ok=True)

    en_label = plus_rom[0x626E0 - 0x8000 :].split(b"\0", 1)[0] + b"\0"
    jp_label = plus_rom[0x626F6 - 0x8000 :].split(b"\0", 1)[0] + b"\0"
    quick_label = plus_rom[0x57E55:0x57E75]

    payload = {
        "source": "52PLUSE113.dat",
        "source_sha256": PLUS_SHA256,
        "labels": {
            "en_hex": en_label.hex(),
            "jp_hex": jp_label.hex(),
            "quick_hex": quick_label.hex(),
        },
        "rx_snippets": {
            name: {
                "start": start,
                "end": end,
                "hex": plus_rx[start:end].hex(),
            }
            for name, (start, end) in RX_RANGES.items()
        },
    }
    out_path = out_dir / "plus_snippets.json"
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Extracted Memory Scope snippets & labels -> {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=GENERATED, help="Asset directory (default: %(default)s)")
    extract(out_dir=parser.parse_args().out)
