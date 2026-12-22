#!/usr/bin/env python3
"""从 ID-52E 1.27 原厂 DAT 构建简体中文离线回读包。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

from emu.utils import glyph_map

from . import bitmaps, menu_tiles
from . import catalog as catalog_tool
from . import dat as core
from . import text as firmware_text
from . import update as update_tool
from .display.layout import TEXT_BUDGET
from .progress import Progress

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
    for dialog in catalog.get("dialogs", ()):
        for lang in ("en", "jp"):
            words.update(int(slot, 16) for slot, offset in dialog[lang].items() if offset)
    for ui in catalog.get("ui_strings", ()):
        for ptr in ui.get("pointer_offsets", (ui["pointer_offset"],)):
            words.add(int(ptr, 16))
    for item in catalog.get("ascii_strings", ()):
        if item.get("category") == "single_lang_ui":
            for ptr in item.get("pointer_offsets", (item["pointer_offset"],)):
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


def split_display_language(component1: bytearray, catalog: dict, labels: dict,
                           overrides: dict[int, dict],
                           dest: int = C1_ALLOC_START) -> dict:
    """复制四个语言选项，仅重定向显示设置，不改变语言枚举或默认值。"""
    if not isinstance(labels, dict) or not all(isinstance(labels.get(k), str) and labels[k]
                                               for k in ("en", "zh")):
        raise BuildError("display_language 必须指定 en 和 zh 两个标签")
    names = ("SPEECH Language", "Display Language", "System Language")
    items = {item["en"]: item for item in catalog["items"] if item["en"] in names}
    if set(items) != set(names):
        raise BuildError("未识别三项语言设置")
    table = int(items["Display Language"]["option_table"], 16)
    slots = {name: int(items[name]["record_offset"], 16) + 0x14 for name in names}
    if any(catalog_tool.pointer_at(component1, ptr) != table for ptr in slots.values()):
        raise BuildError("语言选项表不一致")
    for i, expected in enumerate(("English", "Japanese", "英語", "日本語")):
        ptr = table + 4 * i
        off = catalog_tool.pointer_at(component1, ptr)
        if off is None or catalog_tool.read_cstr(component1, off) != expected.encode("cp932") or ptr in overrides:
            raise BuildError(f"语言选项槽位 {ptr:#x} 原文不符或存在冲突覆盖")
    if component1[dest:dest + 16] != b"\xff" * 16:
        raise BuildError("显示语言选项表分配区非空")
    component1[dest:dest + 16] = component1[table:table + 16]
    struct.pack_into(">I", component1, slots["Display Language"], core.COMPONENT1_BASE + dest)
    for delta, key, original in ((4, "en", "Japanese"), (12, "zh", "日本語")):
        ptr = dest + delta
        overrides[ptr] = {"pointer_offset": ptr, "source": "Display Language " + key,
                          "jp": original, "zh": labels[key]}
    return {"original": hex(table), "display": hex(dest),
            "slots": {name: hex(ptr) for name, ptr in slots.items()}}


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


def write_reference_review(out: Path, catalog: dict, report: dict) -> Path:
    """逐物理槽位复核写入结果。重定位优先于原址写入，空译文也是有效结果。"""
    refs = catalog["text_references"]
    direct, redirected = {}, {}
    for entry in report["written_entries"]:
        if "pointer_offset" in entry:
            redirected[entry["pointer_offset"]] = entry
        else:
            direct[entry["offset"]] = entry
    skipped = {e.get("pointer_offset", e["offset"]): e["skip"] for e in report["skipped_entries"]}

    def effective(slot, offset):
        if slot in redirected:
            return redirected[slot]["zh"]
        return direct[offset]["zh"] if offset in direct else refs[offset]["text"]

    contexts = {}
    for dialog in catalog["dialogs"]:
        groups = {}
        for lang in ("en", "jp"):
            fields = sorted(dialog[lang].items(), key=lambda pair: int(pair[0], 16))
            groups[lang] = fields
        en = " ".join(refs[o]["text"] for _, o in groups["en"][:6] if refs[o]["text"])
        jp = "".join(refs[o]["text"] for _, o in groups["jp"][:6])
        zh = "".join(effective(p, o) for p, o in groups["jp"][:6])
        for fields in groups.values():
            for i, (slot, _) in enumerate(fields):
                role = f"line_{i + 1}" if i < 6 else f"button_{i - 5}"
                contexts[slot] = (dialog["offset"], role, en, jp, zh)

    categories = {item["offset"]: item["category"] for item in catalog["ascii_strings"]}
    sections = {}
    for slots in catalog["japanese_texts"].values():
        for item in slots:
            for ptr in item.get("pointer_offsets", [item["pointer_offset"]]):
                sections[ptr] = item["where"]
    for page in catalog["pages"]:
        for field, ptr in page["slots"].items():
            sections[ptr] = f"page[{page['index']}].{field}"
    for quick in catalog["quick_menus"]:
        for lang in ("en", "jp"):
            sections[quick[lang + "_slot"]] = f"quick[{quick['jp_slot']}]"
    for item in catalog["items"]:
        for lang in ("en", "jp"):
            for ptr in item.get(lang + "_slots", [item[lang + "_slot"]]):
                sections[ptr] = f"item[{item['index']}]"
            secondary = item.get(lang + "_secondary")
            if secondary:
                sections[secondary["slot"]] = f"item[{item['index']}].secondary"
    for option in catalog["options"]:
        for ptr, table in option.get("slot_tables", {option["slot"]: option["table"]}).items():
            sections[ptr] = f"option[{table}]"
    path = out / "references.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("text_offset", "pointer_offset", "section", "category", "lang", "original",
                         "slot_bytes", "pointer_count", "shared_with_english", "zh", "effective",
                         "status", "dialog", "role", "context_en", "context_jp", "context_zh"))
        for offset, ref in refs.items():
            if not ref["text"]:
                continue
            for lang in ("en", "jp", "candidate"):
                for slot in ref.get(lang, ()):
                    context = contexts.get(slot, ("",) * 5)
                    section = "dialog" if slot in contexts else sections.get(slot, "ascii_strings" if offset in categories else "candidate")
                    change = redirected.get(slot, direct.get(offset))
                    status = "重定位" if slot in redirected else "原址写入" if change else "保留"
                    writer.writerow((offset, slot, section, categories.get(offset, ""), lang,
                                     ref["text"], ref["slot_bytes"], ref["pointer_count"],
                                     bool(ref.get("en") and ref.get("jp")), change["zh"] if change else "",
                                     effective(slot, offset), skipped.get(slot, skipped.get(offset, status)),
                                     *context))
        if language := report.get("language_tables"):
            for delta in (4, 12):
                ptr = hex(int(language["display"], 16) + delta)
                entry = redirected[ptr]
                writer.writerow((entry["offset"], ptr, "Display Language", "option",
                                 "en" if delta == 4 else "jp", entry["jp"], entry["size"], 1,
                                 False, entry["zh"], entry["zh"], "独立选项表", "", "", "", "", ""))
    return path


def write_review_list(out: Path, catalog: dict, build_report: dict) -> Path:
    """生成人工复核用的《文案清单》：原文 + 译文 + 处理状态。"""
    entries = build_report["written_entries"] + build_report["skipped_entries"]
    direct = {entry["offset"]: entry for entry in entries if "pointer_offset" not in entry}
    redirected = {entry["pointer_offset"]: entry for entry in entries if "pointer_offset" in entry}

    def result(offset, pointers):
        values = []
        for ptr in pointers:
            entry = redirected.get(ptr, direct.get(hex(offset)))
            if not entry:
                values.append(("", "保留原文"))
            elif "skip" in entry:
                values.append((entry["zh"], "跳过：" + entry["skip"]))
            else:
                values.append((entry["zh"], "重定位" if ptr in redirected else "已写入"))
        if len(set(values)) > 1:
            return "", "各引用不同，见 references.csv"
        return values[0]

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

    if build_report.get("bitmap_texts"):
        lines += ["## component4 位图文字", "",
                  "[全部位图对照](bitmaps/index.html) · [仅看改动](bitmaps/changes.png)", "", "| 图像 ID | 英文 | 原文 | 译文 |",
                  "|---|---|---|---|"]
        for group in build_report["bitmap_texts"].values():
            lines.append(table_row(", ".join(map(str, group["ids"])), group["en"],
                                   group["jp"], group["zh"] or "保留原图"))
        lines += ["", "![其他位图标签，左原图右构建结果](bitmap_labels.png)", ""]
    if build_report.get("menu_tiles"):
        lines += ["## 九宫格位图标签（component4）", "",
                  "每行对应一个图标。下表列出标签图像 ID。", "",
                  "| 标签 | 浅色 | 浅色选中 | 深色 | 深色选中 |", "|---|---:|---:|---:|---:|"]
        for tile in build_report["menu_tiles"]:
            lines.append(table_row(tile["label"], *tile["ids"]))
        lines += ["", "![主菜单位图核对](menu_tiles.png)", ""]

    lines += [f"## 页面标题与入口标签（{len(catalog['pages'])} 页）", "",
              "| # | 类型 | 文本地址 | 英文 | 日文原文 | 中文 | 状态 |", "|---:|---|---|---|---|---|---|"]
    for page in catalog["pages"]:
        for field, label in (("title", "标题"), ("label", "入口")):
            jp = page[f"jp_{field}"]
            offset = int(page["offsets"][f"jp_{field}"], 16)
            lines.append(table_row(page["index"], label, address(offset), page[f"en_{field}"], jp,
                                   *result(offset, [page["slots"][f"jp_{field}"]])))

    lines += ["", f"## 设置项标签（{len(catalog['items'])} 条）", "",
              "| # | 文本地址 | 英文 | 日文原文 | 中文 | 状态 |", "|---:|---|---|---|---|---|"]
    for item in catalog["items"]:
        jp = item["jp"]
        offset = int(item["jp_offset"], 16)
        lines.append(table_row(item["index"], address(offset), item["en"], jp,
                               *result(offset, item.get("jp_slots", [item["jp_slot"]]))))

    options = [option for option in catalog["options"] if option["lang"] == "jp"]
    lines += ["", f"## 选项字符串（{len(options)} 个文本槽）", "",
              "| 文本地址 | 日文原文 | 中文 | 状态 |", "|---|---|---|---|"]
    for option in options:
        jp = option["text"]
        offset = int(option["offset"], 16)
        lines.append(table_row(address(offset), jp, *result(offset, option.get("slots", [option["slot"]]))))

    lines += ["", "## 独立菜单与弹窗", "", "| 地址 | 原文 | 译文 | 状态 |", "|---|---|---|---|"]
    for entry in build_report["written_entries"] + build_report["skipped_entries"]:
        if entry.get("relocated") or any(ref in ("ui", "dialog", "single_lang_ui") or ref.endswith(".secondary") for ref in entry["refs"]):
            offset = int(entry["offset"], 16)
            lines.append(table_row(address(offset), entry["jp"], entry["zh"], entry.get("skip", "重定位" if entry.get("relocated") else "已写入")))

    path = out / "wordlist.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def verify(out: Path) -> dict:
    """回读校验：改后字节能否按固件路径解码回目标译文、字形是否齐全、宽度是否超预算。"""
    component1 = (out / "component1.patched.bin").read_bytes()
    component4 = (out / "component4.patched.bin").read_bytes()
    glyphs = json.loads((out / "glyphs.json").read_text(encoding="utf-8"))
    mapping = {char: int(code, 0) for char, code in glyphs["mapping"].items()}
    if glyphs.get("unicode_map") and glyph_map.read(component4) != {v: k for k, v in mapping.items()}:
        raise BuildError("component4 内嵌 Unicode 映射表与构建字形不一致")
    mapping.update({c: int(v, 0) for c, v in glyphs.get("stock_mapping", {}).items()})
    build_report = json.loads((out / "build.json").read_text(encoding="utf-8"))
    fonts = core.read_fonts(component1, component4)
    menu_font = fonts[0]

    failures, over_budget, rows = [], [], []
    if hashlib.sha256(component4).hexdigest() != build_report["component4_sha256"]["after"]:
        failures.append({"offset": "component4", "reason": "字形或位图资源回读哈希不符"})
    if bank1_info := build_report.get("bank1_version"):
        expected_marker = update_tool.marker(bank1_info["after"])
        main_offset = update_tool.bank1_main_offset(component1)
        if component1[main_offset:main_offset + 16] != expected_marker:
            failures.append({"offset": hex(main_offset),
                             "reason": f"component1 Bank 1 版本标记不符（期望 {bank1_info['after']}）"})
        if component4[update_tool.BANK1_RESOURCE_MARKER:update_tool.BANK1_RESOURCE_MARKER + 16] != expected_marker:
            failures.append({"offset": hex(update_tool.BANK1_RESOURCE_MARKER),
                             "reason": f"component4 Bank 1 版本标记不符（期望 {bank1_info['after']}）"})
    language = build_report.get("language_tables")
    if language:
        original = int(language["original"], 16)
        display = int(language["display"], 16)
        for name, slot in language["slots"].items():
            expected = display if name == "Display Language" else original
            if catalog_tool.pointer_at(component1, int(slot, 16)) != expected:
                failures.append({"offset": slot, "reason": name + " 选项表指针错误"})
        for delta in (0, 8):
            if catalog_tool.pointer_at(component1, display + delta) != catalog_tool.pointer_at(component1, original + delta):
                failures.append({"offset": hex(display + delta), "reason": "英语选项指针错误"})
    injected = set(mapping.values())
    for entry in build_report["written_entries"]:
        offset = int(entry["offset"], 16)
        if "pointer_offset" in entry:
            slot = int(entry["pointer_offset"], 16)
            if catalog_tool.pointer_at(component1, slot) != offset:
                failures.append({"offset": entry["offset"], "pointer_offset": entry["pointer_offset"],
                                 "reason": "重定位指针回读不符"})
        span = entry["size"]
        raw = component1[offset:offset + span]
        encoded = raw.split(b"\0")[0]
        if "length_offset" in entry and component1[int(entry["length_offset"], 16)] != len(encoded):
            failures.append({"offset": entry["offset"], "reason": "静噪标签长度不符"})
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
          out: Path, pack: bool, *, progress: Progress | None = None,
          bank1_version: str | None = None) -> dict:
    progress = progress or Progress()
    progress.stage(f"解包原厂固件 {dat.name}")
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
    progress.stage("提取并核对原厂文案清单")
    catalog = catalog_tool.build_catalog(component1, dat, dat_sha256, component4=component4)
    if catalog_path is not None:
        check_catalog(catalog_path, catalog, dat)
    elif dat.resolve() == ROOT / catalog_tool.STOCK_DAT:
        check_catalog(ROOT / catalog_tool.STOCK_CATALOG, catalog, dat)
    progress.stage(f"匹配译文与指针引用 {words.name}")
    translations = load_translations(words)
    targets = collect_targets(catalog, translations)
    overrides = collect_shared_targets(catalog, translations)
    overrides.update(load_pointer_overrides(words, catalog))
    patched_c1 = bytearray(component1)
    word_data = json.loads(words.read_text(encoding="utf-8"))
    labels = word_data.get("display_language")
    language = split_display_language(patched_c1, catalog, labels, overrides) if labels is not None else None
    bitmap_labels = menu_tiles.translations(catalog, word_data)
    tiles = [bitmap_labels.get(str(i)) for i in range(347, 357)]
    render_tiles = any(tiles)
    if catalog_path is None:
        generated_catalog = catalog_tool.BUILD_CATALOG if out == DEFAULT_OUT else out / "menu_catalog.json"
        catalog_tool.write_catalog(generated_catalog, catalog)
        print(f"原厂文案清单：{generated_catalog}")
    texts = sorted({value[1] if isinstance(value, tuple) else value for value in translations.values()}
                   | {record["zh"] for record in overrides.values() if record["zh"]})
    if render_tiles:
        texts.extend(label for label in tiles if label)
    apps = app_translations(word_data)
    texts.extend(text for labels in apps.values() for text in labels.values())
    hanzi = sorted({char for translation in texts for char in translation if firmware_text.is_hanzi(char)})

    fonts = [font for font in core.read_fonts(component1, component4)
             if font["index"] in TARGET_FONTS]
    if len(fonts) != len(TARGET_FONTS):
        raise BuildError("字库目录里找不到字体 0/3/4")
    progress.stage(f"重绘 {len(hanzi)} 个汉字 · {len(fonts)} 套字体")
    patched_c4, glyphs = firmware_text.inject(
        hanzi, fonts, component4, str(ROOT / "assets/fonts/NotoSansSC-Regular.otf"), redraw_hanzi=True,
        progress=progress.count if progress.enabled else None)
    mapping = {char: int(code, 0) for char, code in glyphs["mapping"].items()}
    progress.stage("写入译文、菜单资源与组件文件")
    if render_tiles:
        patched_c4 = menu_tiles.render(patched_c4, next(f for f in fonts if f["index"] == 3), mapping, tiles)
    if bitmap_labels:
        patched_c4 = menu_tiles.render_badges(patched_c4, catalog, bitmap_labels,
                                              ROOT / "assets/fonts/NotoSansSC-Regular.otf")
    changed_images = bitmaps.changed_ids(component4, patched_c4, catalog, bitmap_labels)
    ptr_words = pointer_table_words(catalog)
    alloc_start = C1_ALLOC_START + (16 if language else 0)
    ov_written, ov_skipped = apply_pointer_overrides(patched_c1, overrides, mapping, alloc_start)
    if language and any(int(row["pointer_offset"], 16) < alloc_start and
                        int(row["pointer_offset"], 16) >= C1_ALLOC_START for row in ov_skipped):
        raise BuildError("无法写入显示语言标签")
    written, skipped = apply_patches(patched_c1, targets, mapping, ptr_words)
    lengths = {item["offset"]: item["length_offset"] for item in catalog["ascii_strings"]
               if "length_offset" in item}
    for entry in written:
        if entry["offset"] in lengths:
            entry["length_offset"] = lengths[entry["offset"]]
            patched_c1[int(entry["length_offset"], 16)] = entry["bytes_written"] - 1
    written = ov_written + written
    skipped = ov_skipped + skipped

    base_bank1 = stock["header_versions"][update_tool.BANK1_FIELD]
    bank1_payload = patched_c4[update_tool.BANK1_START:update_tool.BANK1_RESOURCE_MARKER]
    bank1_changed = bank1_payload != component4[update_tool.BANK1_START:update_tool.BANK1_RESOURCE_MARKER]
    target_bank1 = update_tool.resolve_bank1_version(
        base_bank1, bank1_version, bank1_changed, bank1_payload=bank1_payload)
    if target_bank1 != base_bank1 or bank1_version is not None:
        [patched_c1_bytes, _, _, patched_c4], _ = update_tool.with_bank1_version(
            [bytes(patched_c1), images["component2.bin"], images["component3.bin"], patched_c4],
            stock["header_versions"], version=target_bank1)
        patched_c1 = bytearray(patched_c1_bytes)
        progress.line(f"  Bank 1 版本号：{base_bank1} -> {target_bank1}"
                      + ("（显式指定）" if bank1_version is not None else "（自动哈希）"))
    if bank1_changed and target_bank1 == base_bank1:
        progress.line(f"  警告：Bank 1 内容已变更但版本号仍为 {target_bank1}，同版本升级可能跳过写入")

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
        "changed_bitmap_ids": changed_images,
        "bank1_version": {
            "before": base_bank1,
            "after": target_bank1,
            "explicit": bank1_version is not None,
            "changed": bank1_changed,
        },
        "english_branch_untouched": english_untouched,
        "language_tables": language,
        "written_entries": written,
        "skipped_entries": skipped,
    }

    if render_tiles:
        report["menu_tiles"] = [
            {"label": label or catalog["bitmap_texts"][str(347 + i)]["jp"], "redrawn": bool(label),
             "ids": catalog["bitmap_texts"][str(347 + i)]["ids"]}
            for i, label in enumerate(tiles)
        ]
        menu_tiles.review_image(patched_c4).save(out / "menu_tiles.png")
    progress.line("  导出全部位图原图、译图与逐图对照")
    bitmaps.export_review(component4, patched_c4, catalog, changed_images, out / "bitmaps")
    menu_tiles.badge_review(component4, patched_c4, catalog).save(out / "bitmap_labels.png")
    bitmap_texts = {
        key: dict(group, zh=bitmap_labels.get(key)) for key, group in catalog["bitmap_texts"].items()
    }
    report["bitmap_texts"] = bitmap_texts
    progress.line(f"  位图标签 · 重绘 {len(bitmap_labels)} 组，共 "
                  f"{sum(len(catalog['bitmap_texts'][k]['ids']) for k in bitmap_labels)} 张")

    if pack:
        progress.stage("装包并回读 DAT")
        dat_out = out / f"{dat.stem}ZH.DAT"
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/id52.py"), "pack", "--base", str(dat),
             "--src", str(pack_input), "--out", str(dat_out), "--prefer", "bin",
             *(["--bank1-version", target_bank1] if target_bank1 != base_bank1 else []),
             *(["--progress"] if progress.enabled else [])],
            stdout=subprocess.PIPE, stderr=None if progress.enabled else subprocess.PIPE, text=True)
        report["pack"] = {"command": result.args, "returncode": result.returncode,
                          "stdout": result.stdout, "stderr": result.stderr or "",
                          "output": str(dat_out) if result.returncode == 0 else None}
        if result.returncode != 0:
            raise BuildError(f"装包失败：\n{result.stdout}\n{result.stderr or ''}")

    progress.stage("生成构建报告与审校清单")
    (out / "build.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
    print(f"引用复核清单：{write_reference_review(out, catalog, report)}")
    print(f"译文复核清单：{write_review_list(out, catalog, report)}")
    return report


def print_summary(report: dict) -> None:
    print(f"清单条目 : {report['targets']} 个可写目标")
    print(f"已写入   : {report['written']} 条")
    print(f"跳过     : {report['skipped']} 条")
    print(f"汉字     : {report['hanzi']['count']} 个")
    print(f"字形字节 : {report['glyphs']['bytes_added']:,} B "
          f"(0x{int(report['glyphs']['alloc_base'], 16):x} 起)")
    if bank1_info := report.get("bank1_version"):
        mode = "显式指定" if bank1_info["explicit"] else ("自动哈希" if bank1_info["after"] != bank1_info["before"] else "未变更")
        print(f"Bank 1   : {bank1_info['before']} -> {bank1_info['after']}（{mode}）")
        if bank1_info["changed"] and bank1_info["after"] == bank1_info["before"]:
            print("警告     : Bank 1 内容已变更但版本号未提高，同版本升级时可能跳过写入")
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


def app_translations(word_data: dict) -> dict[str, dict[bytes, str]]:
    """Plugin labels have stable source strings but no stock ROM offsets."""
    apps = word_data.get("app_translations", {})
    if not isinstance(apps, dict):
        raise BuildError("app_translations 须为按模块名分组的字典")
    result = {}
    for slug, labels in apps.items():
        if not isinstance(labels, dict):
            raise BuildError(f"app_translations.{slug} 须为原文到译文的字典")
        result[slug] = {}
        for source, target in labels.items():
            if not source or not isinstance(target, str) or "\0" in source + target:
                raise BuildError(f"无效的模块译文 {slug}: {source!r}")
            if target:
                try:
                    result[slug][source.encode("shift_jis")] = target
                except UnicodeEncodeError as exc:
                    raise BuildError(f"模块原文无法编码 {slug}: {source!r}") from exc
    return result


def encode_app_labels(apps, mapping):
    result = {}
    for slug, labels in apps.items():
        result[slug] = {}
        for source, target in labels.items():
            encoded, missing = firmware_text.encode_zh(target, mapping)
            if missing:
                raise BuildError(f"模块译文缺字 {slug}: {''.join(missing)}")
            result[slug][source] = encoded
    return result


def patch_in_memory(
    comp1: bytearray,
    comp4: bytearray,
    *,
    dat_path: Path = Path("52E127.dat"),
    dat_sha256: str,
    words_path: Path = ROOT / "wordlists/zh_cn_menu.json",
    c1_alloc_start: int = C1_ALLOC_START,
    c1_alloc_end: int = C1_ALLOC_END,
) -> dict:
    """Apply full Simplified Chinese localization directly to in-memory comp1/comp4 buffers.

    Returns exact allocation bounds so App Hub can record & guard both regions.
    """
    orig_c1 = bytes(comp1)
    orig_c4 = bytes(comp4)
    catalog = catalog_tool.build_catalog(orig_c1, dat_path, dat_sha256, component4=orig_c4)
    translations = load_translations(words_path)
    targets = collect_targets(catalog, translations)
    overrides = collect_shared_targets(catalog, translations)
    overrides.update(load_pointer_overrides(words_path, catalog))

    word_data = json.loads(words_path.read_text(encoding="utf-8"))
    labels = word_data.get("display_language")
    language = (
        split_display_language(comp1, catalog, labels, overrides, dest=c1_alloc_start)
        if labels is not None
        else None
    )
    bitmap_labels = menu_tiles.translations(catalog, word_data)
    tiles = [bitmap_labels.get(str(i)) for i in range(347, 357)]
    render_tiles = any(tiles)

    texts = sorted(
        {value[1] if isinstance(value, tuple) else value for value in translations.values()}
        | {record["zh"] for record in overrides.values() if record["zh"]}
    )
    if render_tiles:
        texts.extend(label for label in tiles if label)
    apps = app_translations(word_data)
    texts.extend(text for labels in apps.values() for text in labels.values())
    hanzi = sorted({ch for t in texts for ch in t if firmware_text.is_hanzi(ch)})

    fonts = [f for f in core.read_fonts(orig_c1, orig_c4) if f["index"] in TARGET_FONTS]
    if len(fonts) != len(TARGET_FONTS):
        raise BuildError("字库目录里找不到字体 0/3/4")

    patched_c4, glyphs = firmware_text.inject(
        hanzi, fonts, orig_c4, str(ROOT / "assets/fonts/NotoSansSC-Regular.otf"), redraw_hanzi=True
    )
    mapping = {char: int(code, 0) for char, code in glyphs["mapping"].items()}
    if render_tiles:
        patched_c4 = menu_tiles.render(patched_c4, next(f for f in fonts if f["index"] == 3), mapping, tiles)
    if bitmap_labels:
        patched_c4 = menu_tiles.render_badges(
            patched_c4, catalog, bitmap_labels, ROOT / "assets/fonts/NotoSansSC-Regular.otf"
        )
    if glyph_map.read(patched_c4) != {v: k for k, v in mapping.items()}:
        raise BuildError("component4 内嵌 Unicode 映射表回读失败")
    comp4[:] = patched_c4

    ptr_words = pointer_table_words(catalog)
    str_start = c1_alloc_start + (16 if language else 0)
    ov_written, ov_skipped = apply_pointer_overrides(comp1, overrides, mapping, str_start, c1_alloc_end)
    if language and any(
        c1_alloc_start <= int(row["pointer_offset"], 16) < str_start for row in ov_skipped
    ):
        raise BuildError("无法写入显示语言标签")
    written, skipped = apply_patches(comp1, targets, mapping, ptr_words)
    lengths = {
        item["offset"]: item["length_offset"]
        for item in catalog["ascii_strings"]
        if "length_offset" in item
    }
    for entry in written:
        if entry["offset"] in lengths:
            entry["length_offset"] = lengths[entry["offset"]]
            comp1[int(entry["length_offset"], 16)] = entry["bytes_written"] - 1

    reloc_end = str_start
    for entry in ov_written:
        off = int(entry["offset"], 16)
        if c1_alloc_start <= off < c1_alloc_end:
            reloc_end = max(reloc_end, off + entry["size"])

    return {
        "comp1_start": c1_alloc_start,
        "comp1_end": reloc_end,
        "comp4_font_start": glyphs["alloc_base"],
        "comp4_font_end": glyphs["alloc_end"],
        "comp4_font_bytes": glyphs["bytes_added"],
        "hanzi_count": len(hanzi),
        "written": len(ov_written) + len(written),
        "skipped": len(ov_skipped) + len(skipped),
        "tiles_redrawn": sum(1 for t in tiles if t),
        "badges_redrawn": len(bitmap_labels),
        "zh_mapping": mapping,
        "app_labels": encode_app_labels(apps, mapping),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 build", description="ID-52 全量界面汉化构建")
    parser.add_argument("--dat", type=Path, default=Path("52E127.dat"))
    parser.add_argument("--components", type=Path, help="核对已有的原厂组件目录")
    parser.add_argument("--catalog", type=Path, help="使用已有的原厂文案清单")
    parser.add_argument("--words", type=Path, default=Path("wordlists/zh_cn_menu.json"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--bank1-version", help="显式指定 Bank 1 版本号（ASCII，最多 8 字符；默认按 Bank 1 内容自动哈希，如 3.31.xxx）")
    parser.add_argument("--no-pack", action="store_true", help="只生成组件，不装包")
    parser.add_argument("--verify", action="store_true", help="构建后回读校验")
    parser.add_argument("--no-progress", action="store_true", help="关闭进度输出，保留构建摘要")
    args = parser.parse_args(argv)
    progress = Progress(not args.no_progress, 6 + int(not args.no_pack) + int(args.verify))

    check: dict | None = None
    try:
        report = build(args.dat, args.components, args.catalog, args.words,
                       args.out, not args.no_pack, progress=progress,
                       bank1_version=args.bank1_version)
        if args.verify:
            progress.stage(f"校验 {report['written']:,} 条译文、字形与宽度")
            check = verify(args.out)
    except (BuildError, OSError, ValueError) as error:
        progress.finish(f"构建失败（第 {progress.index} 步）")
        parser.error(str(error))
    print_summary(report)
    if check is not None:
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
        if check["failures"]:
            progress.finish("回读校验失败")
            return 1
    progress.finish("构建完成")
    return 0
