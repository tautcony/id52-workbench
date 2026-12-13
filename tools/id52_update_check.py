#!/usr/bin/env python3
"""Offline update selection and recovery checks for the ID-52E 1.27 UI prototype.

This is a static software model based on the local firmware-update reverse-engineering
notes. It does not create or emit firmware images and is not a hardware test.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import id52_dat

ROOT = Path(__file__).resolve().parent.parent
STOCK = ROOT / "52E127.dat"
CANDIDATE = ROOT / "build/zh/52E127-zh-proto-verify-only.dat"
BANKS = ((3, 0x1FFF0, 0, 0x20000), (4, 0xEFFFF0, 0x20000, 0xF00000),
         (5, 0xF9FFF0, 0xF00000, 0xFA0000), (6, 0xFBFFF0, 0xFA0000, 0xFC0000))


def marker(version: str) -> bytes:
    return ("DX3867 V" + version).encode("ascii").ljust(16, b" ")


def bank_dirty(fields: list[str], installed_c4: bytes) -> list[bool]:
    return [fields[i] != installed_c4[off + 8:off + 16].decode("ascii").strip()
            for i, off, _, _ in BANKS]


def stored_blocks(raw: bytes, meta: dict) -> list[bytes]:
    return [raw[c["offset"]:c["offset"] + c["stored_size"]] for c in meta["components"]]


def changed_sectors(before: bytes, after: bytes, start: int, end: int, size: int = 0x20000) -> list[int]:
    return [off // size for off in range(start, end, size)
            if before[off:off + size] != after[off:off + size]]


def apply_update(installed: list[bytes], installed_versions: list[str],
                 incoming: list[bytes], incoming_versions: list[str]) -> tuple[list[bytes], list[str]]:
    """Apply the traced component and NOR-bank version selection rules in memory."""
    result = list(installed)
    if incoming[0][0x24:0x2C] < installed[0][9:17]:
        raise ValueError("incoming minimum-version floor is below the installed floor")
    result[0] = incoming[0]  # Main CPU is staged on each accepted package.
    versions = list(installed_versions)
    if incoming_versions[1] != installed_versions[1]:
        result[1], versions[1] = incoming[1], incoming_versions[1]
    if incoming_versions[2] != installed_versions[2]:
        result[2], versions[2] = incoming[2], incoming_versions[2]
    c4 = bytearray(installed[3])
    for field_i, marker_off, start, end in BANKS:
        installed_bank_version = c4[marker_off + 8:marker_off + 16].decode("ascii").strip()
        if incoming_versions[field_i] != installed_bank_version:
            c4[start:end] = incoming[3][start:end]
            versions[field_i] = incoming_versions[field_i]
    result[3] = bytes(c4)
    return result, versions


def describe(dat_path: Path, stock_images: dict[str, bytes], raw: bytes | None = None,
             parsed: tuple | None = None) -> dict:
    raw = raw if raw is not None else dat_path.read_bytes()
    pairs, meta = parsed if parsed is not None else id52_dat.unpack(raw)
    imgs = dict(pairs)
    fields = meta["header_versions"]
    base_c1, base_c4 = stock_images["component1.bin"], stock_images["component4.bin"]
    c1, c4 = imgs["component1.bin"], imgs["component4.bin"]
    dirty = bank_dirty(fields, base_c4)
    return {
        "file": (str(dat_path.resolve().relative_to(ROOT.resolve()))
                 if dat_path.resolve().is_relative_to(ROOT.resolve()) else str(dat_path)),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "versions": fields,
        "component_data_changed": [i + 1 for i, (n, b) in enumerate(pairs)
                                    if b != stock_images[n]],
        "bank0_selected": dirty[0], "bank1_selected": dirty[1],
        "bank0_payload_changed": c4[:0x1FFF0] != base_c4[:0x1FFF0],
        "bank1_payload_changed": c4[0x20000:0xEFFFF0] != base_c4[0x20000:0xEFFFF0],
        "bank1_payload_diff_bytes": sum(a != b for a, b in zip(c4[0x20000:0xEFFFF0], base_c4[0x20000:0xEFFFF0])),
        "c1_bank1_expected": c1[0x5444F:0x5445F].decode("ascii", "replace"),
        "c4_bank1_marker": c4[0xEFFFF0:0xF00000].decode("ascii", "replace"),
        "boot_block_changed": c1[0x1FE000:] != base_c1[0x1FE000:],
        "sub_unchanged": imgs["component2.bin"] == stock_images["component2.bin"],
        "dsp_unchanged": imgs["component3.bin"] == stock_images["component3.bin"],
    }


def validate_font0_resources(resource_path: Path, stock_c4: bytes, c1: bytes,
                             mapping_path: Path, prototype_mapping_path: Path) -> tuple[bytes, dict]:
    resource = resource_path.read_bytes()
    if len(resource) != len(stock_c4):
        raise ValueError(f"resource C4 size {len(resource):#x} != expected {len(stock_c4):#x}")
    outside_changed = [i for i, (a, b) in enumerate(zip(resource, stock_c4))
                       if a != b and not (0x20000 <= i < 0xF00000)]
    if outside_changed:
        raise ValueError(f"font0 resource changes outside Bank 1 (first offset 0x{outside_changed[0]:x})")
    spec = json.loads(mapping_path.read_text(encoding="utf-8"))
    mapping = spec.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError(f"glyph map missing or empty: {mapping_path}")
    prototype_mapping = json.loads(prototype_mapping_path.read_text(encoding="utf-8")).get("mapping")
    if not isinstance(prototype_mapping, dict):
        raise ValueError(f"prototype glyph map missing: {prototype_mapping_path}")
    normalize = lambda mapping: {char: (int(value, 0) if isinstance(value, str) else int(value))
                                 for char, value in mapping.items()}
    if normalize(mapping) != normalize(prototype_mapping):
        raise ValueError("font0 mapping must exactly match the prototype code map")
    for char, value in mapping.items():
        code = int(value, 0) if isinstance(value, str) else int(value)
        prototype_value = prototype_mapping.get(char)
        if prototype_value is None or (int(prototype_value, 0) if isinstance(prototype_value, str)
                                        else int(prototype_value)) != code:
            raise ValueError(f"font0 mapping for {char!r} does not match prototype code map")
    fonts = id52_dat.read_fonts(c1, resource)
    missing = []
    for char, value in mapping.items():
        code = int(value, 0) if isinstance(value, str) else int(value)
        glyph = id52_dat.glyph_of(fonts[0], resource, code)
        if glyph is None or glyph.get("empty") or not glyph.get("height"):
            missing.append({"char": char, "code": f"0x{code:04x}"})
    if missing:
        raise ValueError(f"font0 resource lacks mapped prototype glyphs: {missing}")
    return resource, {
        "path": str(resource_path), "mapping_path": str(mapping_path),
        "prototype_mapping_path": str(prototype_mapping_path),
        "mapping_count": len(mapping), "mapping_compatible": True,
        "diff_bytes_vs_factory_c4": sum(a != b for a, b in zip(resource, stock_c4)),
        "diff_confined_to_bank1": True,
        "changed_outside_bank1": 0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stock", type=Path, default=STOCK)
    ap.add_argument("--candidate", type=Path, default=CANDIDATE)
    ap.add_argument("--resources", type=Path,
                    default=ROOT / "build/zh/component4.patched.bin",
                    help="complete patched component4.bin (default: main prototype artifact)")
    ap.add_argument("--glyph-map", type=Path, default=ROOT / "build/zh/glyphs.json",
                    help="glyph mapping/metrics JSON used to verify font-0 code compatibility")
    ap.add_argument("--prototype-glyph-map", type=Path, default=ROOT / "build/zh/glyphs.json",
                    help="prototype code map that font-0 mapping must match")
    args = ap.parse_args()
    stock_pairs, stock_meta = id52_dat.unpack(args.stock.read_bytes())
    stock = dict(stock_pairs)
    candidate_raw = args.candidate.read_bytes()
    cand_pairs, candidate_meta = id52_dat.unpack(candidate_raw)
    bad = describe(args.candidate, stock, candidate_raw, (cand_pairs, candidate_meta))

    # Reproduce radio selection: installed Field 5 equals Bank 1 marker, so the
    # candidate's changed glyph bytes are skipped even though component 4 differs.
    # A hypothetical coordinated 3.32 marker/header bump is simulated in RAM only.
    cand_images = dict(cand_pairs)
    fixed_c1 = bytearray(cand_images["component1.bin"])
    fixed_c4 = bytearray(cand_images["component4.bin"])
    fixed_c1[0x5444F:0x5445F] = marker("3.32")
    fixed_c4[0xEFFFF0:0xF00000] = marker("3.32")
    fixed_fields = list(candidate_meta["header_versions"])
    fixed_fields[4] = "3.32"
    # Field 5 participates in Component 4's Autokey feedback. Repack the
    # candidate with the revised field, preserving only unchanged comp2/3 streams.
    candidate_images = [cand_images[f"component{i}.bin"] for i in range(1, 5)]
    candidate_images[0] = bytes(fixed_c1)
    candidate_images[3] = bytes(fixed_c4)
    font0_info = None
    if args.resources:
        resource_c4, font0_info = validate_font0_resources(
            args.resources, stock["component4.bin"], candidate_images[0], args.glyph_map,
            args.prototype_glyph_map)
        candidate_images[3] = resource_c4
        candidate_images[3] = (candidate_images[3][:0xEFFFF0] + marker("3.32")
                               + candidate_images[3][0xF00000:])
    raw_factory = args.stock.read_bytes()
    factory_blocks = stored_blocks(raw_factory, stock_meta)
    candidate_blocks = stored_blocks(candidate_raw, candidate_meta)
    stored = []
    for i in (1, 2):
        stored.append(factory_blocks[i])
    repacked = id52_dat.pack(candidate_images, fixed_fields,
                             preserved=[None, *stored, None])
    roundtrip_pairs, roundtrip_meta = id52_dat.unpack(repacked)
    roundtrip = dict(roundtrip_pairs)
    install_selects_bank1 = bank_dirty(roundtrip_meta["header_versions"], stock["component4.bin"])[1]
    stock_state = [stock[f"component{i}.bin"] for i in range(1, 5)]
    simulated_installed, installed_versions = apply_update(
        stock_state, stock_meta["header_versions"], candidate_images, roundtrip_meta["header_versions"])
    recovered_state, recovered_versions = apply_update(
        simulated_installed, installed_versions, stock_state, stock_meta["header_versions"])
    # Negative control: if an installed Bank 1 marker falsely remains at 3.31,
    # the factory 3.31 recovery package skips that bank and leaves modified bytes.
    false_same_version_state = list(simulated_installed)
    false_same_version_c4 = bytearray(false_same_version_state[3])
    false_same_version_c4[0xEFFFF8:0xF00000] = b"3.31    "
    false_same_version_state[3] = bytes(false_same_version_c4)
    negative_recovery, _ = apply_update(
        false_same_version_state, installed_versions, stock_state, stock_meta["header_versions"])
    install_sectors = changed_sectors(stock_state[3], simulated_installed[3], 0x20000, 0xF00000)
    candidate_sectors = changed_sectors(stock_state[3], candidate_images[3], 0x20000, 0xF00000)
    rollback_sectors = changed_sectors(simulated_installed[3], recovered_state[3], 0x20000, 0xF00000)
    install_boot_audit = (simulated_installed[0][0x5444F:0x5445F] == simulated_installed[3][0xEFFFF0:0xF00000]
                          and simulated_installed[0][0x54460:0x54470] == simulated_installed[3][0x1FFF0:0x20000])
    recovery_boot_audit = (recovered_state[0][0x5444F:0x5445F] == recovered_state[3][0xEFFFF0:0xF00000]
                           and recovered_state[0][0x54460:0x54470] == recovered_state[3][0x1FFF0:0x20000])
    report = {
        "scope": "static offline model; no hardware update/recovery observed",
        "factory": {"versions": stock_meta["header_versions"], "sha256": stock_meta["input_sha256"]},
        "current_verify_only": bad,
        "current_result": {
            "bank1_install_selected": bad["bank1_selected"],
            "changed_bank1_payload_would_be_skipped": (not bad["bank1_selected"] and bad["bank1_payload_changed"]),
            "boot_version_marker_consistent": bad["c1_bank1_expected"].encode() == bad["c4_bank1_marker"].encode(),
            "version_floor_passes": cand_images["component1.bin"][0x24:0x2C] >= stock["component1.bin"][9:17],
        },
        "in_memory_candidate": {
            "field5": fixed_fields[4], "comp1_audit_marker": fixed_c1[0x5444F:0x5445F].decode("ascii"),
            "component4_marker": candidate_images[3][0xEFFFF0:0xF00000].decode("ascii"),
            "codec_roundtrip_exact": all(roundtrip[f"component{i}.bin"] == candidate_images[i - 1]
                                          for i in range(1, 5)),
            "comp2_comp3_stored_streams_preserved": all(candidate_blocks[i] == factory_blocks[i] for i in (1, 2)),
            "new_comp4_feedback": roundtrip_meta["components"][3]["autokey_feedback"],
            "install_selects_bank1": install_selects_bank1,
            "install_state_equals_candidate": simulated_installed == candidate_images,
            "install_boot_bank1_markers_match": simulated_installed[0][0x5444F:0x5445F] == simulated_installed[3][0xEFFFF0:0xF00000],
            "install_bank1_sectors_written": len(install_sectors),
            "install_bank1_sector_indices": install_sectors,
            "install_bank1_sectors_match_candidate": install_sectors == candidate_sectors,
            "candidate_bank1_sector_indices": candidate_sectors,
            "install_static_boot_audit_passes": install_boot_audit,
            "font0_resource": font0_info,
            "sub_cpu_preserved": stock["component2.bin"] == cand_images["component2.bin"],
            "dsp_preserved": stock["component3.bin"] == cand_images["component3.bin"],
            "rollback_selects_bank1": installed_versions[4] != stock_meta["header_versions"][4],
            "rollback_restores_bank1_exactly": recovered_state[3][0x20000:0xF00000] == stock["component4.bin"][0x20000:0xF00000],
            "installed_state_component_hashes": [hashlib.sha256(x).hexdigest() for x in simulated_installed],
            "recovery_restores_all_four_components": recovered_state == stock_state,
            "rollback_floor_passes": stock_state[0][0x24:0x2C] >= simulated_installed[0][9:17],
            "recovery_boot_bank1_markers_match": recovered_state[0][0x5444F:0x5445F] == recovered_state[3][0xEFFFF0:0xF00000],
            "rollback_bank1_sectors_written": len(rollback_sectors),
            "rollback_bank1_sector_indices": rollback_sectors,
            "recovery_static_boot_audit_passes": recovery_boot_audit,
            "recovery_versions": recovered_versions,
            "recovery_component_hashes": [hashlib.sha256(x).hexdigest() for x in recovered_state],
            "negative_same_version_recovery_skips_modified_bank": negative_recovery[3][0x20000:0xF00000] != stock["component4.bin"][0x20000:0xF00000],
            "boot_block_unchanged": roundtrip["component1.bin"][0x1FE000:] == stock["component1.bin"][0x1FE000:],
            "note": "memory-only marker/version proposal; no DAT serialization or flashable output",
        },
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    proposal = report["in_memory_candidate"]
    good = (report["current_result"]["changed_bank1_payload_would_be_skipped"]
            and report["current_result"]["boot_version_marker_consistent"]
            and report["current_result"]["version_floor_passes"]
            and proposal["codec_roundtrip_exact"] and proposal["install_selects_bank1"]
            and proposal["install_state_equals_candidate"] and proposal["install_boot_bank1_markers_match"]
            and proposal["install_bank1_sectors_match_candidate"]
            and (proposal["install_bank1_sectors_written"] > 0 if args.resources
                 else proposal["install_bank1_sectors_written"] == 4)
            and proposal["install_static_boot_audit_passes"]
            and proposal["comp2_comp3_stored_streams_preserved"]
            and proposal["rollback_selects_bank1"] and proposal["recovery_restores_all_four_components"]
            and proposal["rollback_floor_passes"] and proposal["recovery_boot_bank1_markers_match"]
            and proposal["rollback_bank1_sectors_written"] == proposal["install_bank1_sectors_written"]
            and proposal["recovery_static_boot_audit_passes"]
            and proposal["negative_same_version_recovery_skips_modified_bank"]
            and proposal["boot_block_unchanged"])
    if args.resources:
        good = good and proposal["font0_resource"]["mapping_compatible"] and proposal["font0_resource"]["diff_confined_to_bank1"]
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
