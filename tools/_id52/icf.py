"""按输入和输出扩展名互转 ID-52 ICF 和 EEPROM BIN。"""

import argparse
from pathlib import Path

from emu.utils.icf import encode_icf, parse_icf


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 icf", description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    formats = args.source.suffix.lower(), args.output.suffix.lower()
    try:
        if formats == (".icf", ".bin"):
            data = parse_icf(args.source.read_text(encoding="ascii"))
        elif formats == (".bin", ".icf"):
            data = encode_icf(args.source.read_bytes())
        else:
            parser.error("请指定 .icf 和 .bin 各一个，输入文件在前")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("xb") as file:
            file.write(data)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0
