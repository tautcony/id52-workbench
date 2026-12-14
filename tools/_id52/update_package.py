"""生成并审计 Bank 1 汉化更新候选包。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

from . import build, catalog, dat, menu_tiles, text, update
from .research import radio_update

STOCK_SHA256 = "e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce"
VERIFY_ONLY_DAT = "52E127-zh-full-verify-only.dat"
UPDATE_DAT = "52E127-zh-bank1-update-candidate.dat"
EXPECTED_DIRTY = [1, 0, 0, 0, 1, 0, 0]


def validate_translation_payload(directory: Path, original: list[bytes], patched: list[bytes],
                                 firmware_catalog: dict) -> dict:
    if [len(image) for image in patched] != [len(image) for image in original]:
        raise ValueError("汉化组件长度与原厂固件不一致")
    if patched[1:3] != original[1:3]:
        raise ValueError("汉化包改变了副控或 DSP")

    report = json.loads((directory / "build.json").read_text(encoding="utf-8"))
    glyphs = json.loads((directory / "glyphs.json").read_text(encoding="utf-8"))
    mapping = {char: int(code, 0) for char, code in glyphs["mapping"].items()}
    slots = {(int(slot["text_offset"], 16), slot["slot_bytes"]): source
             for source, records in firmware_catalog["japanese_texts"].items()
             for slot in records if not slot["shared_with_english"]}
    fonts = [font for font in dat.read_fonts(original[0], original[3])
             if font["index"] in build.TARGET_FONTS]
    stock = build.stock_codes(glyphs.get("stock_mapping", {}), fonts, original[3])
    if {c: hex(code) for c, code in stock.items()} != glyphs.get("stock_mapping", {}):
        raise ValueError("复用字形与原厂码位不符")
    extra = build.ui_targets(original[0]) if report["wordlist"].get("ui_slots") else {}
    slots.update({(k, v["size"]): v["refs"][0]["jp"] for k, v in extra.items()})
    targets = {}
    for entry in report["written_entries"]:
        start, size = int(entry["offset"], 16), entry["size"]
        end = start + size
        if (slots.get((start, size)) != entry["jp"] or start < 0x30 or end > 0x1FE000
                or original[0][start:end] != bytes.fromhex(entry["before_hex"])):
            raise ValueError(f"汉化写回记录与原厂文本槽不符：0x{start:x}")
        targets[start] = {"offset": start, "size": size, "string_start": start,
                          "zh": entry["zh"], "refs": [{"jp": entry["jp"], "en": "", "where": "audit"}]}
    for records in firmware_catalog["japanese_texts"].values():
        for slot in records:
            offset = int(slot["text_offset"], 16)
            if offset in targets and slot["icon_prefix_bytes"]:
                targets[offset]["string_start"] = offset - 1
    expected_c1 = bytearray(original[0])
    _, skipped = build.apply_patches(expected_c1, targets, mapping | stock)
    if skipped or expected_c1 != patched[0]:
        raise ValueError("主控组件含有译文槽位以外的差异")

    font_path = build.ROOT / "assets/fonts/NotoSansSC-Regular.otf"
    expected_c4, expected_glyphs = text.inject(sorted(mapping), fonts, original[3], str(font_path))
    if extra:
        font = next(f for f in fonts if f["index"] == 3)
        expected_c4 = menu_tiles.render(expected_c4, font, mapping | stock)
    if expected_c4 != patched[3] or expected_glyphs["mapping"] != glyphs["mapping"]:
        raise ValueError("资源组件与原厂字库及汉字点阵重建结果不一致")
    if (patched[3][:update.BANK1_START] != original[3][:update.BANK1_START]
            or patched[3][update.BANK1_RESOURCE_MARKER:] != original[3][update.BANK1_RESOURCE_MARKER:]):
        raise ValueError("汉化资源差异超出 Bank 1 的有效负载")

    for index in (0, 3):
        name = directory / f"component{index + 1}.patched.bin"
        if name.read_bytes() != patched[index]:
            raise ValueError(f"回读包与本轮构建组件不一致：{name}")
    check = build.verify(directory)
    if not check["checked"] or check["failures"] or check["over_budget"]:
        raise ValueError("汉化回读存在文本、字形或宽度问题")
    return {"checked_strings": check["checked"], "max_advance_px": check["max_advance_px"],
            "hanzi": len(mapping | stock)}


def reference_simulation(checkout: Path, factory: bytes, candidate: bytes,
                         install_report: dict, rollback_report: dict) -> str:
    src = checkout.resolve() / "src"
    model = src / "id52mod/beta_firmware.py"
    if not model.is_file():
        raise ValueError(f"找不到 ID52Mod 更新模拟器：{model}")
    sys.path.insert(0, str(src))
    try:
        from id52mod.beta_firmware import RadioFlashState, simulate_radio_update

        original = RadioFlashState.from_dat(factory)
        installed, forward = simulate_radio_update(candidate, original)
        restored, rollback = simulate_radio_update(factory, installed)
    finally:
        sys.path.remove(str(src))

    if restored != original or (forward, rollback) != (install_report, rollback_report):
        raise ValueError("更新模拟结果与 ID52Mod 不一致")
    return hashlib.sha256(model.read_bytes()).hexdigest()


def simulate(factory: bytes, candidate: bytes, expected: list[bytes],
             checkout: Path | None = None) -> dict:
    original = radio_update.RadioFlashState.from_dat(factory)
    installed, forward = radio_update.simulate_radio_update(candidate, original)
    restored, rollback = radio_update.simulate_radio_update(factory, installed)
    for phase, result in (("安装", forward), ("回滚", rollback)):
        if (result["dirty_flags"] != EXPECTED_DIRTY or not result["boot_block_untouched"]
                or not result["comp4_stream_md5_verified"] or not result["post_boot_version_audit"]["passed"]):
            raise ValueError(f"{phase}模拟未通过：{result}")
    if (installed.component1, installed.component4) != (expected[0], expected[3]):
        raise ValueError("安装模拟后的主控或资源与候选 DAT 不一致")
    if restored != original:
        raise ValueError("回滚模拟结果与原厂状态不一致")
    audit = {"simulator": "tools/_id52/research/radio_update.py", "install": forward, "rollback": rollback}
    if checkout is not None:
        audit["reference_simulator_sha256"] = reference_simulation(checkout, factory, candidate, forward, rollback)
    return audit


def read_stock(stock_path: Path) -> bytes:
    factory = dat.read_source(stock_path)
    if hashlib.sha256(factory).hexdigest() != STOCK_SHA256:
        raise ValueError("更新候选包要求以官方 52E127.dat 为基准")
    return factory


def generate(stock_path: Path, directory: Path, checkout: Path | None, output: Path) -> dict:
    factory = read_stock(stock_path)
    stock_pairs, stock_info = dat.unpack(factory)
    original = [image for _, image in stock_pairs]
    source = directory / VERIFY_ONLY_DAT
    patched_pairs, patched_info = dat.unpack(source.read_bytes())
    patched = [image for _, image in patched_pairs]
    fields = stock_info["header_versions"]
    if patched_info["header_versions"] != fields:
        raise ValueError("输入须为保留原厂版本字段的汉化回读包")
    firmware_catalog = catalog.build_catalog(original[0], stock_path, STOCK_SHA256)
    translation_audit = validate_translation_payload(directory, original, patched, firmware_catalog)

    expected, update_fields = update.with_bank1_version(patched, fields)
    blocks = update.stored_blocks(factory, stock_info)
    candidate = dat.pack(expected, update_fields, preserved=[None, blocks[1], blocks[2], None])
    decoded, info = dat.unpack(candidate)
    if ([image for _, image in decoded] != expected or info["header_versions"] != update_fields
            or update.stored_blocks(candidate, info)[1:3] != blocks[1:3]):
        raise ValueError("更新候选包回读失败，或副控、DSP 的存储流有差异")
    radio_audit = simulate(factory, candidate, expected, checkout)

    report = {
        "stock_sha256": STOCK_SHA256,
        "verify_only_sha256": patched_info["input_sha256"],
        "candidate_sha256": info["input_sha256"],
        "header_versions": update_fields,
        "component2_and_3_stored_blocks_preserved": True,
        "hardware_tested": False,
        "translation": translation_audit,
        **radio_audit,
    }
    report_path = output.with_suffix(".json")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temporary = Path(directory)
        temporary_dat = temporary / output.name
        temporary_report = temporary / report_path.name
        temporary_dat.write_bytes(candidate)
        temporary_report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
        temporary_report.replace(report_path)
        temporary_dat.replace(output)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 update package", description=__doc__)
    parser.add_argument("--id52mod", type=Path, help="可选的 ID52Mod 对照检出目录")
    parser.add_argument("--stock", type=Path, default=update.STOCK)
    parser.add_argument("--build-dir", type=Path, default=build.DEFAULT_OUT)
    parser.add_argument("--out", type=Path, help="默认写入构建目录的更新候选 DAT")
    args = parser.parse_args(argv)
    output = args.out or args.build_dir / UPDATE_DAT
    try:
        if output.suffix.lower() != ".dat":
            raise ValueError("更新候选包的输出路径应以 .dat 结尾")
        if output.resolve() in {args.stock.resolve(), (args.build_dir / VERIFY_ONLY_DAT).resolve()}:
            raise ValueError("更新候选包须保存到独立路径")
        report = generate(args.stock, args.build_dir, args.id52mod, output)
    except (OSError, ValueError, ImportError) as error:
        parser.error(str(error))
    print(f"更新候选包：{output}")
    print(f"SHA-256：{report['candidate_sha256']}")
    print(f"验证报告：{output.with_suffix('.json')}")
    print("安装模拟通过。原厂回滚模拟通过。")
    return 0


def audit_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 update audit", description="复核候选 DAT 的安装与原厂回滚")
    parser.add_argument("candidate", type=Path, help="Bank 1 更新候选 DAT")
    parser.add_argument("--stock", type=Path, default=update.STOCK)
    parser.add_argument("--id52mod", type=Path, help="可选的 ID52Mod 对照检出目录")
    args = parser.parse_args(argv)
    try:
        factory = read_stock(args.stock)
        candidate = args.candidate.read_bytes()
        decoded, info = dat.unpack(candidate)
        _, stock_info = dat.unpack(factory)
        if update.stored_blocks(candidate, info)[1:3] != update.stored_blocks(factory, stock_info)[1:3]:
            raise ValueError("副控或 DSP 存储流与原厂不一致")
        audit = simulate(factory, candidate, [image for _, image in decoded], args.id52mod)
    except (OSError, ValueError, ImportError) as error:
        parser.error(str(error))
    print(json.dumps({"stock_sha256": STOCK_SHA256, "candidate_sha256": info["input_sha256"],
                      "hardware_tested": False, **audit}, ensure_ascii=False, indent=2))
    return 0
