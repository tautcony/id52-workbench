#!/usr/bin/env python3
"""从 ID-52E 1.27 原厂 DAT 构建简体中文离线回读包。"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

from . import catalog as catalog_tool
from . import dat as core
from . import menu_tiles
from . import text as firmware_text
from .display.layout import TEXT_BUDGET

TARGET_FONTS = (0, 3, 4)         # 菜单正文所用字体；三套共用同一组外字码位
C1_ALLOC_START = 0x18FDCC         # component1 末段 0xFF 空洞起点
C1_ALLOC_END = 0x1FD800           # component1 末段 0xFF 空洞终点
EMPTY_STRING_OFFSET = 0x5B9AB     # 原厂空字符串 "" 所在偏移
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = Path("build/zh/menu")


class BuildError(RuntimeError):
    pass


def load_translations(path: Path) -> dict[str, str | tuple[str, str]]:
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise BuildError(f"{path} 含重复键：{key!r}")
            result[key] = value
        return result

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    table = data.get("translations") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        raise BuildError(f"{path} 缺少 translations 字典")
    parsed: dict[str, str | tuple[str, str]] = {}
    for key, value in table.items():
        if not isinstance(key, str):
            raise BuildError(f"{path} 的 translations 键必须是字符串")
        if isinstance(value, str):
            parsed[key] = value
        elif isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value):
            parsed[key] = (value[0], value[1])
        else:
            raise BuildError(f"{path} 的 translations 值必须是译文字符串或 [原文, 译文]：{key!r}")
    return parsed


def collect_targets(catalog: dict,
                    translations: dict[str, str | tuple[str, str]]) -> dict[int, dict]:
    """按偏移合并写回目标，支持按地址 [原文, 译文] 与按原文键两种格式。"""
    sources = catalog.get("japanese_texts")
    if sources is None:
        sources = catalog_tool.index_japanese_texts(catalog)
    by_offset: dict[int, tuple[str, dict]] = {}
    for source, slots in sources.items():
        for slot in slots:
            by_offset[int(slot["text_offset"], 16)] = (source, slot)

    targets: dict[int, dict] = {}

    def add(offset: int, size: int, zh: str, ref: dict, icon: int) -> None:
        record = targets.get(offset)
        if record is None:
            targets[offset] = {"offset": offset, "size": size, "zh": zh,
                               "string_start": offset - (1 if icon else 0),
                               "refs": [ref]}
            return
        if record["zh"] != zh:
            raise BuildError(
                f"同一字符串被译成两种文本：0x{offset:x} "
                f"{record['zh']!r} / {zh!r}（{record['refs'][0]['where']} 与 {ref['where']}）")
        record["refs"].append(ref)

    for key, value in translations.items():
        if isinstance(value, tuple):
            expected_jp, zh = value
            offset = int(key, 16)
            entry = by_offset.get(offset)
            if entry is None or entry[0] != expected_jp:
                raise BuildError(f"原厂清单未收录或原文不符：{key} ({expected_jp!r})")
            source, slot = entry
            if slot["shared_with_english"] or not zh or zh == source:
                continue
            add(offset, slot["slot_bytes"], zh,
                {"where": slot["where"], "jp": source, "en": slot["en"]}, slot["icon_prefix_bytes"])
            continue

        source, zh = key, value
        if source not in sources:
            raise BuildError(f"原厂清单未收录的译文键：{source!r}")
        if not zh or zh == source:
            continue
        for slot in sources[source]:
            if slot["shared_with_english"]:
                continue
            add(int(slot["text_offset"], 16), slot["slot_bytes"], zh,
                {"where": slot["where"], "jp": source, "en": slot["en"]}, slot["icon_prefix_bytes"])

    return targets


def stock_codes(chars, fonts, component4):
    """仅复用三套字体都有字形且能原样解码的汉字。"""
    result = {}
    for char in chars:
        code = core.encode_sjis(char)
        if code and all(firmware_text.zh_descriptor_pointer(f, component4, code) for f in fonts):
            result[char] = code
    return result


def pointer_index(component1: bytes | bytearray) -> dict[int, list[int]]:
    index = {}
    for i, (value,) in enumerate(struct.iter_unpack(">I", component1[:len(component1) // 4 * 4])):
        offset = value - core.COMPONENT1_BASE
        if 0 <= offset < len(component1):
            index.setdefault(offset, []).append(i * 4)
    return index


def pointer_table_words(catalog: dict) -> set[int]:
    """返回清单中确实作为文本指针使用的 32 位字位置。

    代码区里随机出现的四字节值也可能恰好等于某个字符串地址，这些字不能
    当作共享后缀引用，否则会误判中段指针并阻止完整译文写入。
    """
    words: set[int] = set()
    for page in catalog.get("pages", ()):
        for slot in page.get("slots", {}).values():
            words.add(int(slot, 16))
    for item in catalog.get("items", ()):
        record = int(item["record_offset"], 16)
        words.update({record, record + 0x04, record + 0x0C, record + 0x10})
    for option in catalog.get("options", ()):
        for slot in option.get("slots", (option["slot"],)):
            words.add(int(slot, 16))
    for qm in catalog.get("quick_menus", ()):
        words.update({int(qm["en_slot"], 16), int(qm["jp_slot"], 16)})
    for ui in catalog.get("ui_strings", ()):
        for ptr in ui.get("pointer_offsets", (ui["pointer_offset"],)):
            words.add(int(ptr, 16))
    return words


def collect_shared_targets(catalog: dict,
                           translations: dict[str, str | tuple[str, str]]) -> dict[int, dict]:
    """为与英文共用文本的日文指针槽位生成重定位目标，避免直接改写英文字符串。"""
    sources = catalog.get("japanese_texts")
    if sources is None:
        sources = catalog_tool.index_japanese_texts(catalog)
    by_offset: dict[int, list[tuple[str, dict]]] = {}
    for source, slots in sources.items():
        for slot in slots:
            if slot["shared_with_english"]:
                by_offset.setdefault(int(slot["text_offset"], 16), []).append((source, slot))

    overrides: dict[int, dict] = {}

    def add_slots(slot: dict, source: str, zh: str) -> None:
        for ptr_hex in slot.get("pointer_offsets", (slot["pointer_offset"],)):
            ptr = int(ptr_hex, 16)
            overrides[ptr] = {
                "pointer_offset": ptr,
                "source": f"{slot['where']} (与英文共用文本 {slot['text_offset']})",
                "jp": source,
                "zh": zh,
            }

    for key, value in translations.items():
        if isinstance(value, tuple):
            expected_jp, zh = value
            offset = int(key, 16)
            for source, slot in by_offset.get(offset, ()):
                if source == expected_jp and zh and zh != source:
                    add_slots(slot, source, zh)
            continue
        source, zh = key, value
        if not zh or zh == source:
            continue
        for slot in sources.get(source, ()):
            if slot["shared_with_english"]:
                add_slots(slot, source, zh)
    return overrides


def load_pointer_overrides(path: Path, catalog: dict) -> dict[int, dict]:
    """从词表读取 pointer_overrides（按指针槽位重定位，带 source 来源说明）。"""
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise BuildError(f"{path} 的 pointer_overrides 含重复键：{key!r}")
            result[key] = value
        return result

    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    raw = data.get("pointer_overrides")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise BuildError(f"{path} 的 pointer_overrides 必须是字典")
    size = catalog["source"]["component1_size"]
    overrides: dict[int, dict] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or key.startswith("@"):
            raise BuildError(f"{path} 的 pointer_overrides 键必须是十六进制偏移：{key!r}")
        if not isinstance(value, dict) or not all(isinstance(value.get(f), str) for f in ("source", "jp", "zh")):
            raise BuildError(f"{path} 的 pointer_overrides[{key!r}] 必须包含 source/jp/zh 字符串")
        pointer_offset = int(key, 16)
        if pointer_offset % 4 != 0 or not (0 <= pointer_offset + 4 <= size):
            raise BuildError(f"指针槽位越界或未四字节对齐：{key}")
        overrides[pointer_offset] = {
            "pointer_offset": pointer_offset,
            "source": value["source"],
            "jp": value["jp"],
            "zh": value["zh"],
        }
    return overrides


def apply_pointer_overrides(component1: bytearray, overrides: dict[int, dict],
                            mapping: dict[str, int],
                            alloc_start: int = C1_ALLOC_START,
                            alloc_end: int = C1_ALLOC_END) -> tuple[list[dict], list[dict]]:
    """在 component1 空闲 0xFF 区域写入重定位译文（相同译文自动去重复用）并改写指针槽位。"""
    written, skipped = [], []
    cursor = alloc_start
    allocated: dict[bytes, int] = {}
    for pointer_offset in sorted(overrides):
        record = overrides[pointer_offset]
        expected_jp, zh = record["jp"], record["zh"]
        source = record.get("source", f"0x{pointer_offset:x}")
        target = int.from_bytes(component1[pointer_offset:pointer_offset + 4], "big") - core.COMPONENT1_BASE
        if target < 0 or target >= len(component1):
            raise BuildError(f"指针槽位 0x{pointer_offset:x} 未指向 component1")
        end = component1.find(b"\0", target)
        if end < 0 or bytes(component1[target:end]) != expected_jp.encode("cp932"):
            raise BuildError(f"指针槽位 0x{pointer_offset:x} 原文不符：期望 {expected_jp!r}")
        if zh == "":
            if component1[EMPTY_STRING_OFFSET] != 0:
                raise BuildError(f"空串偏移 0x{EMPTY_STRING_OFFSET:x} 不是 NUL")
            component1[pointer_offset:pointer_offset + 4] = (core.COMPONENT1_BASE + EMPTY_STRING_OFFSET).to_bytes(4, "big")
            written.append({
                "offset": f"0x{EMPTY_STRING_OFFSET:x}",
                "pointer_offset": f"0x{pointer_offset:x}",
                "size": 1,
                "zh": "",
                "jp": expected_jp,
                "en": None,
                "refs": [source],
                "bytes_written": 1,
                "spare": 0,
                "relocated": True,
            })
            continue
        buffer, missing = firmware_text.encode_zh(zh, mapping)
        need = len(buffer) + 1
        entry = {
            "offset": f"0x{cursor:x}",
            "pointer_offset": f"0x{pointer_offset:x}",
            "size": need,
            "zh": zh,
            "jp": expected_jp,
            "en": None,
            "refs": [source],
            "bytes_written": need,
            "spare": 0,
            "relocated": True,
        }
        if missing:
            entry["skip"] = "无法编码：" + "".join(missing)
            skipped.append(entry)
            continue
        payload = buffer + b"\0"
        if payload in allocated:
            addr_off = allocated[payload]
            entry["offset"] = f"0x{addr_off:x}"
        else:
            if cursor + need > alloc_end or any(b != 0xFF for b in component1[cursor:cursor + need]):
                raise BuildError(f"component1 空闲区 0x{cursor:x} 空间不足或非 0xFF")
            component1[cursor:cursor + need] = payload
            allocated[payload] = cursor
            addr_off = cursor
            cursor += need
        component1[pointer_offset:pointer_offset + 4] = (core.COMPONENT1_BASE + addr_off).to_bytes(4, "big")
        written.append(entry)
    return written, skipped


def is_text_boundary(raw: bytes, delta: int) -> bool:
    """delta 是否落在 CP932 的字符边界上（0 表示串首）。"""
    index = 0
    while index < len(raw):
        if index == delta:
            return True
        index += 2 if firmware_text.is_lead_byte(raw[index]) else 1
    return index == delta


def stray_owners(component1: bytes | bytearray, record: dict, owners: list[int]) -> list[int]:
    """筛出共用后缀的引用。后缀起点必须位于原始文本的字符边界。"""
    offset, span = record["offset"], record["size"]
    raw = bytes(component1[offset:offset + span - 1])
    allowed = {core.COMPONENT1_BASE + record["string_start"], core.COMPONENT1_BASE + offset}
    risky = []
    for word in owners:
        value = int.from_bytes(component1[word:word + 4], "big")
        if value in allowed:
            continue
        delta = value - (core.COMPONENT1_BASE + offset)
        if delta < 0 or delta > len(raw):
            continue
        if is_text_boundary(raw, delta):
            risky.append(word)
    return risky


def apply_patches(component1: bytearray, targets: dict[int, dict],
                  mapping: dict[str, int],
                  text_pointer_words: set[int] | None = None) -> tuple[list[dict], list[dict]]:
    """在原槽位内写入译文并返回写入与跳过记录。保留指针引用的原始后缀。"""
    written, skipped = [], []
    pointers = pointer_index(component1)
    for offset in sorted(targets):
        record = targets[offset]
        zh = record["zh"]
        buffer, missing = firmware_text.encode_zh(zh, mapping)
        need = len(buffer) + 1
        span = record["size"]
        owners = [word for pos in range(record["string_start"], offset + span)
                  for word in pointers.get(pos, ())
                  if text_pointer_words is None or word in text_pointer_words]
        entry = {"offset": f"0x{offset:x}", "size": span, "zh": zh,
                 "jp": record["refs"][0]["jp"], "en": record["refs"][0]["en"],
                 "refs": [ref["where"] for ref in record["refs"]],
                 "bytes_written": need, "spare": span - need,
                 "pointer_owners": len(owners)}
        if missing:
            entry["skip"] = "无法编码：" + "".join(missing)
            skipped.append(entry)
            continue
        if need > span:
            entry["skip"] = f"超出槽位（需 {need} 字节，槽位 {span} 字节）"
            skipped.append(entry)
            continue
        stray = stray_owners(component1, record, owners)
        writable = min((int.from_bytes(component1[word:word + 4], "big")
                        - core.COMPONENT1_BASE - offset for word in stray), default=span)
        entry["spare"] = writable - need
        if need > writable:
            entry["skip"] = f"存在指向文本中段的字符边界指针（{len(stray)} 处）"
            skipped.append(entry)
            continue
        if not pointers.get(record["string_start"]) and not pointers.get(offset):
            entry["skip"] = "没有任何指针指向该字符串"
            skipped.append(entry)
            continue
        before = bytes(component1[offset:offset + span])
        component1[offset:offset + writable] = buffer + b"\0" * (writable - need + 1)
        entry["before_hex"] = before.hex()
        entry["after_hex"] = bytes(component1[offset:offset + span]).hex()
        written.append(entry)
    return written, skipped


def write_review_list(out: Path, catalog: dict, translations: dict[str, str | tuple[str, str]],
                      build_report: dict) -> Path:
    """生成人工复核用的《文案清单》：原文 + 译文 + 处理状态。"""
    written = {int(entry["offset"], 16) for entry in build_report["written_entries"]}
    skipped = {int(entry["offset"], 16): entry["skip"]
               for entry in build_report["skipped_entries"]}
    shared = {int(slot["text_offset"], 16) for slots in catalog["japanese_texts"].values()
              for slot in slots if slot["shared_with_english"]}

    def status(offset: int, jp: str) -> str:
        if offset in skipped:
            return "跳过：" + skipped[offset]
        if offset in shared:
            return "保留原文（英文分支共用该字符串）"
        if offset in written:
            return "已写入"
        return "保留原文（未收录）" if jp not in translations else "保留原文"

    def table_row(*cells: object) -> str:
        escaped = [str(cell).replace("|", r"\|") if cell is not None else "" for cell in cells]
        return "| " + " | ".join(escaped) + " |"

    def address(offset: int) -> str:
        return f"`0x{core.COMPONENT1_BASE + offset:x}`"

    source = catalog["source"]
    lines = ["# ID-52E 1.27 界面文案清单", "",
             f"来源固件 `{source['dat']}`（SHA-256 `{source['dat_sha256']}`），",
             f"component1 SHA-256 `{source['component1_sha256']}`。", "",
             "日文列是固件日文显示分支的原文（CP932），中文列是本轮译文，状态列说明写回结果。"
             "「保留原文」包含未收录的数字/方位/格式模板等条目。", ""]

    lines += [f"## 页面标题与入口标签（{len(catalog['pages'])} 页）", "",
              "| # | 类型 | 文本地址 | 英文 | 日文原文 | 中文 | 状态 |", "|---:|---|---|---|---|---|---|"]
    for page in catalog["pages"]:
        for field, label in (("title", "标题"), ("label", "入口")):
            jp = page[f"jp_{field}"]
            offset = int(page["offsets"][f"jp_{field}"], 16)
            lines.append(table_row(page["index"], label, address(offset), page[f"en_{field}"], jp,
                                   translations.get(jp, ""), status(offset, jp)))

    lines += ["", f"## 设置项标签（{len(catalog['items'])} 条）", "",
              "| # | 文本地址 | 英文 | 日文原文 | 中文 | 状态 |", "|---:|---|---|---|---|---|"]
    for item in catalog["items"]:
        jp = item["jp"]
        offset = int(item["jp_offset"], 16)
        lines.append(table_row(item["index"], address(offset), item["en"], jp,
                               translations.get(jp, ""), status(offset, jp)))

    options = [option for option in catalog["options"] if option["lang"] == "jp"]
    lines += ["", f"## 选项字符串（{len(options)} 个文本槽）", "",
              "| 文本地址 | 日文原文 | 中文 | 状态 |", "|---|---|---|---|"]
    for option in options:
        jp = option["text"]
        offset = int(option["offset"], 16)
        lines.append(table_row(address(offset), jp, translations.get(jp, ""), status(offset, jp)))

    lines += ["", "## 独立菜单与弹窗", "", "| 地址 | 原文 | 译文 | 状态 |", "|---|---|---|---|"]
    for entry in build_report["written_entries"] + build_report["skipped_entries"]:
        if "ui" in entry["refs"]:
            offset = int(entry["offset"], 16)
            lines.append(table_row(address(offset), entry["jp"], entry["zh"], status(offset, entry["jp"])))

    path = out / "wordlist.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def verify(out: Path) -> dict:
    """回读校验：改后字节能否按固件路径解码回目标译文、字形是否齐全、宽度是否超预算。"""
    component1 = (out / "component1.patched.bin").read_bytes()
    component4 = (out / "component4.patched.bin").read_bytes()
    glyphs = json.loads((out / "glyphs.json").read_text(encoding="utf-8"))
    mapping = {char: int(code, 0) for char, code in glyphs["mapping"].items()}
    mapping.update({c: int(v, 0) for c, v in glyphs.get("stock_mapping", {}).items()})
    build_report = json.loads((out / "build.json").read_text(encoding="utf-8"))
    fonts = core.read_fonts(component1, component4)
    menu_font = fonts[0]

    failures, over_budget, rows = [], [], []
    injected = set(mapping.values())
    for entry in build_report["written_entries"]:
        offset = int(entry["offset"], 16)
        span = entry["size"]
        raw = component1[offset:offset + span]
        encoded = raw.split(b"\0")[0]
        decoded = firmware_text.decode_text(encoded, mapping)
        run = firmware_text.run_text(encoded, menu_font, component4)
        # 原厂码位可以没有字形描述符，零宽空格就是一例。
        invisible = [event["code"] for event in run["events"]
                     if not event["has_glyph"] and int(event["code"], 16) in injected]
        row = {"offset": entry["offset"], "zh": entry["zh"], "decoded": decoded,
               "advance_px": run["advance_px"], "invisible": invisible,
               "refs": entry["refs"][:2]}
        rows.append(row)
        if decoded != entry["zh"]:
            failures.append({"offset": entry["offset"], "expected": entry["zh"],
                             "decoded": decoded, "reason": "回读文本不符"})
        if invisible:
            failures.append({"offset": entry["offset"], "expected": entry["zh"],
                             "reason": "缺字形", "codes": invisible})
        if run["advance_px"] > TEXT_BUDGET:
            over_budget.append({"offset": entry["offset"], "zh": entry["zh"],
                                "advance_px": run["advance_px"],
                                "budget_px": TEXT_BUDGET})

    kept = [entry for entry in build_report["skipped_entries"]]
    report = {
        "schema": "id52-zh-full-verify-v1",
        "checked": len(rows),
        "failures": failures,
        "over_budget": over_budget,
        "kept_original": len(kept),
        "max_advance_px": max((row["advance_px"] for row in rows), default=0),
        "font": {"index": menu_font["index"], "line_height": menu_font["line_height"]},
        "rows": rows,
    }
    (out / "verify.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8")
    return report


def check_catalog(path: Path, generated: dict, dat: Path) -> None:
    saved = json.loads(path.read_text(encoding="utf-8"))
    source = {**generated["source"], "dat": saved.get("source", {}).get("dat")}
    expected = {**generated, "source": source}
    if saved != expected:
        raise BuildError(f"{path} 与原厂固件 {dat} 的文案清单不一致。"
                         f"请用 id52 catalog --dat {dat} --out {path} 重建。")


def build(dat: Path, components: Path | None, catalog_path: Path | None, words: Path,
          out: Path, pack: bool) -> dict:
    raw = core.read_source(dat)
    pairs, stock = core.unpack(raw)
    images = dict(pairs)
    if components is not None:
        for name, original in images.items():
            if (components / name).read_bytes() != original:
                raise BuildError(f"{components / name} 与基准固件 {dat} 不一致")

    component1 = images["component1.bin"]
    component4 = images["component4.bin"]
    dat_sha256 = stock["input_sha256"]
    component1_sha256 = stock["components"][0]["decoded_sha256"]
    catalog = catalog_tool.build_catalog(component1, dat, dat_sha256)
    if catalog_path is not None:
        check_catalog(catalog_path, catalog, dat)
    elif dat.resolve() == ROOT / catalog_tool.STOCK_DAT:
        check_catalog(ROOT / catalog_tool.STOCK_CATALOG, catalog, dat)
    translations = load_translations(words)
    targets = collect_targets(catalog, translations)
    overrides = collect_shared_targets(catalog, translations)
    overrides.update(load_pointer_overrides(words, catalog))
    render_tiles = words.resolve() == ROOT / "wordlists/zh_cn_menu.json"
    if catalog_path is None:
        generated_catalog = catalog_tool.BUILD_CATALOG if out == DEFAULT_OUT else out / "menu_catalog.json"
        catalog_tool.write_catalog(generated_catalog, catalog)
        print(f"原厂文案清单：{generated_catalog}")
    texts = sorted({record["zh"] for record in targets.values()}
                   | {record["zh"] for record in overrides.values() if record["zh"]})
    if render_tiles:
        texts.extend(label for label in menu_tiles.LABELS if label)
    hanzi = sorted({char for translation in texts for char in translation if firmware_text.is_hanzi(char)})

    fonts = [font for font in core.read_fonts(component1, component4)
             if font["index"] in TARGET_FONTS]
    if len(fonts) != len(TARGET_FONTS):
        raise BuildError("字库目录里找不到字体 0/3/4")
    stock_mapping = stock_codes(hanzi, fonts, component4)
    injected = sorted(set(hanzi) - stock_mapping.keys())
    patched_c4, glyphs = firmware_text.inject(injected, fonts, component4,
                                      str(ROOT / "assets/fonts/NotoSansSC-Regular.otf"))
    mapping = {char: int(code, 0) for char, code in glyphs["mapping"].items()}

    glyphs["stock_mapping"] = {c: hex(code) for c, code in stock_mapping.items()}
    mapping.update(stock_mapping)
    if render_tiles:
        patched_c4 = menu_tiles.render(patched_c4, next(f for f in fonts if f["index"] == 3), mapping)
    patched_c1 = bytearray(component1)
    ptr_words = pointer_table_words(catalog)
    ov_written, ov_skipped = apply_pointer_overrides(patched_c1, overrides, mapping)
    written, skipped = apply_patches(patched_c1, targets, mapping, ptr_words)
    written = ov_written + written
    skipped = ov_skipped + skipped

    out.mkdir(parents=True, exist_ok=True)
    (out / "component1.patched.bin").write_bytes(bytes(patched_c1))
    (out / "component4.patched.bin").write_bytes(patched_c4)
    (out / "glyphs.json").write_text(json.dumps(glyphs, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8")
    pack_input = out / "pack_input"
    pack_input.mkdir(exist_ok=True)
    (pack_input / "component1.bin").write_bytes(bytes(patched_c1))
    for name in ("component2.bin", "component3.bin"):
        (pack_input / name).write_bytes(images[name])
    (pack_input / "component4.bin").write_bytes(patched_c4)

    english_untouched = True
    for page in catalog["pages"]:
        for field in ("en_title", "en_label"):
            offset = int(page["offsets"][field], 16)
            size = page["sizes"][field]
            if component1[offset:offset + size] != bytes(patched_c1[offset:offset + size]):
                english_untouched = False
    for item in catalog["items"]:
        offset, size = int(item["en_offset"], 16), item["en_size"]
        if component1[offset:offset + size] != bytes(patched_c1[offset:offset + size]):
            english_untouched = False

    report = {
        "schema": "id52-zh-full-build-v1",
        "source": catalog["source"],
        "wordlist": {"file": str(words), "entries": len(translations)},
        "targets": len(targets),
        "written": len(written),
        "skipped": len(skipped),
        "hanzi": {"count": len(hanzi), "characters": "".join(hanzi)},
        "glyphs": {"fonts": list(TARGET_FONTS), "bytes_added": glyphs["bytes_added"],
                   "alloc_base": f"0x{glyphs['alloc_base']:x}",
                   "alloc_end": f"0x{glyphs.get('alloc_end', 0):x}"},
        "component1_sha256": {
            "before": component1_sha256,
            "after": hashlib.sha256(bytes(patched_c1)).hexdigest()},
        "component4_sha256": {
            "before": hashlib.sha256(component4).hexdigest(),
            "after": hashlib.sha256(patched_c4).hexdigest()},
        "english_branch_untouched": english_untouched,
        "written_entries": written,
        "skipped_entries": skipped,
    }

    if pack:
        dat_out = out / "52E127-zh-full-verify-only.dat"
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/id52.py"), "pack", "--base", str(dat),
             "--src", str(pack_input), "--out", str(dat_out), "--prefer", "bin"],
            capture_output=True, text=True)
        report["pack"] = {"command": result.args, "returncode": result.returncode,
                          "stdout": result.stdout, "stderr": result.stderr,
                          "output": str(dat_out) if result.returncode == 0 else None}
        if result.returncode != 0:
            raise BuildError(f"装包失败：\n{result.stdout}\n{result.stderr}")

    (out / "build.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
    print(f"译文复核清单：{write_review_list(out, catalog, translations, report)}")
    return report


def print_summary(report: dict) -> None:
    print(f"清单条目 : {report['targets']} 个可写目标")
    print(f"已写入   : {report['written']} 条")
    print(f"跳过     : {report['skipped']} 条")
    print(f"汉字     : {report['hanzi']['count']} 个")
    print(f"字形字节 : {report['glyphs']['bytes_added']:,} B "
          f"(0x{int(report['glyphs']['alloc_base'], 16):x} 起)")
    if report["skipped_entries"]:
        print("\n跳过明细：")
        for entry in report["skipped_entries"]:
            print(f"  {entry['jp']!r:24s} -> {entry['zh']!r:20s} {entry['skip']}")
    if "pack" in report:
        tail = [line for line in report["pack"]["stdout"].splitlines()
                if line.startswith(("输出", "回读", "结论", "component"))]
        print("\n装包：")
        for line in tail:
            print("  " + line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 build", description="ID-52 全量界面汉化构建")
    parser.add_argument("--dat", type=Path, default=Path("52E127.dat"))
    parser.add_argument("--components", type=Path, help="核对已有的原厂组件目录")
    parser.add_argument("--catalog", type=Path, help="使用已有的原厂文案清单")
    parser.add_argument("--words", type=Path, default=Path("wordlists/zh_cn_menu.json"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--no-pack", action="store_true", help="只生成组件，不装包")
    parser.add_argument("--verify", action="store_true", help="构建后回读校验")
    args = parser.parse_args(argv)

    try:
        report = build(args.dat, args.components, args.catalog, args.words,
                       args.out, not args.no_pack)
    except (BuildError, FileNotFoundError, json.JSONDecodeError) as error:
        parser.error(str(error))
    print_summary(report)
    if args.verify:
        check = verify(args.out)
        print("\n回读校验：")
        print(f"  检查条目 : {check['checked']} 条")
        print(f"  文本不符 : {len(check['failures'])} 条")
        print(f"  缺字形   : {sum(1 for f in check['failures'] if f['reason'] == '缺字形')} 条")
        print(f"  超宽条目 : {len(check['over_budget'])} 条（正文区 {TEXT_BUDGET} px）")
        print(f"  最宽一行 : {check['max_advance_px']} px")
        print(f"  保留原文 : {check['kept_original']} 条")
        for failure in check["failures"]:
            print(f"    {failure}")
        for entry in check["over_budget"]:
            print(f"    超宽 {entry['zh']!r} {entry['advance_px']}px")
        return 0 if not check["failures"] else 1
    return 0
