import argparse
from pathlib import Path

from tools.analysis.paths import SD_APPS
from tools.apps.sd_loader.sd_app_tui import verify_app_disassembly

from . import abi, build_nes_app
from .demo import demo_rom


def main():
    parser = argparse.ArgumentParser(description="Build the ID-52 NROM emulator")
    parser.add_argument("--out-dir", type=Path, default=SD_APPS)
    parser.add_argument(
        "--demo", action="store_true", help="also create an original GAME.NES without overwriting an existing ROM"
    )
    args = parser.parse_args()
    app, meta = build_nes_app()
    if abi.validate_app_for_host(app) != abi.ERR_NONE or verify_app_disassembly(
        abi.unpack_sd_app(app)[1], meta["code_len"]
    ):
        parser.error("NES.APP validation failed")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    path = args.out_dir / "NES.APP"
    path.write_bytes(app)
    print(path, len(app), "bytes")
    if args.demo:
        rom = args.out_dir / "GAME.NES"
        if rom.exists():
            parser.error(f"keeping existing {rom}")
        with rom.open("xb") as f:
            f.write(demo_rom())
        print(rom)


if __name__ == "__main__":
    main()
