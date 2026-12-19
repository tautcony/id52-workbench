#!/usr/bin/env python3
"""从 component1 的页面、设置项和选项指针表提取文案。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
from pathlib import Path
from typing import Any

from . import bitmaps
from .dat import COMPONENT1_BASE as BASE
from .dat import read_source, unpack

STOCK_DAT = Path("52E127.dat")
STOCK_CATALOG = Path("wordlists/id52e_127_menu_catalog.json")
BUILD_CATALOG = Path("build/zh/menu_catalog.json")

ITEM_TABLE = 0x2AF84              # 条目表起点（FUN_ffe22823：&UNK_ffe2af84 + idx*0x44 + lang*0xc）
ITEM_STRIDE = 0x44
LANG_STRIDE = 0x0C
NODE_START = 0x26D50              # 页面表起点
NODE_END = 0x28700
GROUP_FLAGS = (0x01000000, 0x02000000)   # 语言三元组标志字：只有最高字节非零
ITEM_FLAG = 0x02000000            # 条目记录 +0x08 的固定标志字
MIN_ICON, MAX_ICON = 0x01, 0x1F   # 列表图标索引范围


class CatalogError(RuntimeError):
    pass


def read_u32(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def read_cstr(data: bytes | bytearray, offset: int, limit: int = 96) -> bytes | None:
    """读取 NUL 结尾字符串；越界或未终止返回 None。"""
    if offset < 0 or offset >= len(data):
        return None
    end = data.find(b"\0", offset, min(offset + limit, len(data)))
    if end < 0:
        return None
    return bytes(data[offset:end])


def to_offset(data: bytes | bytearray, value: int) -> int | None:
    """运行地址 -> 文件偏移；不在 component1 映射范围内返回 None。"""
    offset = value - BASE
    return offset if 0 <= offset < len(data) else None


def pointer_at(data: bytes | bytearray, offset: int) -> int | None:
    if offset < 0 or offset + 4 > len(data):
        return None
    return to_offset(data, read_u32(data, offset))


def decode(raw: bytes | None, encoding: str) -> str | None:
    if raw is None:
        return None
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError:
        return None


def hexs(value: int | None) -> str | None:
    return None if value is None else f"0x{value:x}"


def split_icon(raw: bytes | None) -> tuple[int, bytes | None]:
    """列表标签首字节是图标索引，不属于文本。"""
    if raw is None:
        return 0, None
    if raw and MIN_ICON <= raw[0] <= MAX_ICON:
        return raw[0], raw[1:]
    return 0, raw


def string_slot(data: bytes, slot_word: int) -> dict:
    """指针字 -> 目标字符串的偏移、原文与槽位长度。"""
    target = pointer_at(data, slot_word)
    if target is None:
        raise CatalogError(f"指针字 0x{slot_word:x} 不是有效的 component1 指针")
    raw = read_cstr(data, target)
    if raw is None:
        raise CatalogError(f"指针字 0x{slot_word:x} 指向的字符串没有 NUL 结尾")
    return {"slot_word": slot_word, "offset": target, "raw": raw,
            "slot_size": len(raw) + 1}


def iter_pages(data: bytes) -> tuple[list[dict], list[dict]]:
    """按记录位置配对页面三元组，单独返回未配对的记录。

    第一组三元组是英文，紧接的 0x0C 字节处是日文。两组允许指向同一文本槽。
    """
    triples: dict[int, dict] = {}
    for offset in range(NODE_START, NODE_END, 4):
        flag = read_u32(data, offset)
        if flag not in GROUP_FLAGS:
            continue
        try:
            title = string_slot(data, offset + 4)
            label = string_slot(data, offset + 8)
        except CatalogError:
            continue
        triples[offset] = {"triple_offset": offset, "flag": flag,
                           "title": title, "label": label}

    pages, unpaired = [], []
    used = set()
    for offset, triple in triples.items():
        if offset in used:
            continue
        jp_offset = offset + LANG_STRIDE
        paired = triples.get(jp_offset)
        if paired is not None:
            pages.append(build_page(len(pages), triple, paired))
            used.add(jp_offset)
        else:
            icon, label = split_icon(triple["label"]["raw"])
            unpaired.append({
                "triple": hexs(offset),
                "en_title": decode(triple["title"]["raw"], "ascii"),
                "en_label": decode(label, "ascii"),
                "offsets": {
                    "en_title": hexs(triple["title"]["offset"]),
                    "en_label": hexs(triple["label"]["offset"] + int(bool(icon))),
                },
            })
    return pages, unpaired


def build_page(index: int, en: dict, jp: dict) -> dict:
    en_icon, en_label = split_icon(en["label"]["raw"])
    jp_icon, jp_label = split_icon(jp["label"]["raw"])
    en_icon_len, jp_icon_len = (1 if en_icon else 0), (1 if jp_icon else 0)
    return {
        "index": index,
        "en_triple": hexs(en["triple_offset"]),
        "jp_triple": hexs(jp["triple_offset"]),
        "flag": hexs(jp["flag"]),
        "en_title": decode(en["title"]["raw"], "ascii"),
        "jp_title": decode(jp["title"]["raw"], "cp932"),
        "en_label": decode(en_label, "ascii"),
        "jp_label": decode(jp_label, "cp932"),
        "icon": jp_icon or en_icon,
        "icon_mismatch": bool(en_icon and jp_icon and en_icon != jp_icon),
        "en_pair": hexs(en["triple_offset"]),
        "slots": {
            "en_title": hexs(en["title"]["slot_word"]),
            "en_label": hexs(en["label"]["slot_word"]),
            "jp_title": hexs(jp["title"]["slot_word"]),
            "jp_label": hexs(jp["label"]["slot_word"]),
        },
        "offsets": {
            "en_title": hexs(en["title"]["offset"]),
            "en_label": hexs(en["label"]["offset"] + en_icon_len),
            "jp_title": hexs(jp["title"]["offset"]),
            "jp_label": hexs(jp["label"]["offset"] + jp_icon_len),
        },
        "sizes": {
            "en_title": en["title"]["slot_size"],
            "en_label": en["label"]["slot_size"] - en_icon_len,
            "jp_title": jp["title"]["slot_size"],
            "jp_label": jp["label"]["slot_size"] - jp_icon_len,
        },
    }


def iter_items(data: bytes, limit: int = 400) -> list[dict]:
    """通过记录标志和有效字符串指针确定条目表边界。"""
    items = []
    for index in range(limit):
        record = ITEM_TABLE + index * ITEM_STRIDE
        if record + ITEM_STRIDE > len(data):
            break
        if read_u32(data, record + 0x08) != ITEM_FLAG:
            break
        en_off = pointer_at(data, record)
        jp_off = pointer_at(data, record + LANG_STRIDE)
        if en_off is None or jp_off is None:
            break
        en_raw = read_cstr(data, en_off)
        jp_raw = read_cstr(data, jp_off)
        if en_raw is None or jp_raw is None:
            break
        en_text = decode(en_raw, "ascii")
        jp_text = decode(jp_raw, "cp932")
        if en_text is None and jp_text is None:
            break
        items.append({
            "index": index,
            "record_offset": hexs(record),
            "en": en_text,
            "jp": jp_text,
            "en_slot": hexs(record),
            "jp_slot": hexs(record + LANG_STRIDE),
            "en_offset": hexs(en_off),
            "jp_offset": hexs(jp_off),
            "en_size": len(en_raw) + 1,
            "jp_size": len(jp_raw) + 1,
            "shared_text": en_off == jp_off,
            "option_words": [hexs(read_u32(data, record + delta))
                             for delta in range(0x14, 0x44, 4)],
            "option_table": hexs(pointer_at(data, record + 0x14)),
        })
        for lang, primary in (("en", record), ("jp", record + LANG_STRIDE)):
            if read_u32(data, primary) == read_u32(data, primary + 4):
                items[-1][lang + "_slots"] = [hexs(primary), hexs(primary + 4)]
            else:
                target = pointer_at(data, primary + 4)
                raw = read_cstr(data, target) if target is not None else None
                if raw and decode(raw, "cp932") is not None:
                    items[-1][lang + "_secondary"] = {"slot": hexs(primary + 4), "offset": hexs(target)}
    # 表尾的空标签是占位记录。
    while items and not (items[-1]["en"] or items[-1]["jp"]):
        items.pop()
    return items


def iter_quick_menus(data: bytes) -> tuple[list[dict], list[int]]:
    """提取 0x1c000..0x22000 快捷菜单/上下文菜单的 EN/JP 成对项及子选项表偏移。"""
    entries, sub_tables = [], set()
    seen_slots: set[int] = set()
    for offset in range(0x1C000, 0x22000, 4):
        if offset in seen_slots:
            continue
        en_off = pointer_at(data, offset)
        jp_off = pointer_at(data, offset + 4)
        if en_off is None or jp_off is None:
            continue
        if not (0x52000 <= en_off < 0x54400 and 0x52000 <= jp_off < 0x54400):
            continue
        en_raw = read_cstr(data, en_off, 80)
        jp_raw = read_cstr(data, jp_off, 80)
        if not en_raw or not jp_raw:
            continue
        en_text = decode(en_raw, "ascii")
        jp_text = decode(jp_raw, "cp932")
        if en_text is None or jp_text is None or not en_text.isprintable():
            continue
        seen_slots.update((offset, offset + 4))
        entries.append({
            "en": en_text,
            "jp": jp_text,
            "en_slot": hexs(offset),
            "jp_slot": hexs(offset + 4),
            "en_offset": hexs(en_off),
            "jp_offset": hexs(jp_off),
            "jp_size": len(jp_raw) + 1,
            "shared_text": en_off == jp_off,
        })
        sub = pointer_at(data, offset + 8)
        if sub is not None and 0x3A000 <= sub < 0x3C000:
            sub_tables.add(sub)
    return entries, sorted(sub_tables)


def iter_options(data: bytes, items: list[dict], quick_subs: list[int] | None = None) -> list[dict]:
    """条目 +0x14 与快捷菜单子表指向选项指针表：前半英文、后半日文，两侧条数相同。"""
    tables: dict[int, int] = {}
    item_tables = sorted({int(item["option_table"], 16) for item in items if item["option_table"]})
    for index, offset in enumerate(item_tables):
        limit = item_tables[index + 1] if index + 1 < len(item_tables) else ITEM_TABLE
        count = 0
        while offset + count * 4 < limit:
            target = pointer_at(data, offset + count * 4)
            if target is None or read_cstr(data, target) is None:
                break
            count += 1
        if count >= 2:
            tables[offset] = count

    sorted_subs = sorted(quick_subs or ())
    for idx, sub in enumerate(sorted_subs):
        limit = sorted_subs[idx + 1] if idx + 1 < len(sorted_subs) else sub + 256
        count = 0
        while sub + count * 4 < limit:
            target = pointer_at(data, sub + count * 4)
            if target is None or read_cstr(data, target, 60) is None:
                break
            count += 1
        if count >= 2 and count % 2 == 0:
            tables[sub] = count

    options: list[dict] = []
    by_key: dict[tuple[str, int], dict] = {}
    starts = sorted(tables)
    for index, offset in enumerate(starts):
        count = tables[offset]
        if index + 1 < len(starts):
            count = min(count, (starts[index + 1] - offset) // 4)
        half = count // 2 if count % 2 == 0 else count
        for lang, start, stop in (("en", 0, half), ("jp", half, count)):
            for position in range(start, stop):
                word = offset + position * 4
                target = pointer_at(data, word)
                if target is None:
                    continue
                raw = read_cstr(data, target)
                if not raw:
                    continue
                text = decode(raw, "ascii" if lang == "en" else "cp932")
                if text is None:
                    continue
                key = (lang, target)
                existing = by_key.get(key)
                if existing is not None:
                    slots = existing.setdefault("slots", [existing["slot"]])
                    slot_hex = hexs(word)
                    if slot_hex not in slots:
                        slots.append(slot_hex)
                        existing.setdefault("slot_tables", {existing["slot"]: existing["table"]})[slot_hex] = hexs(offset)
                    continue
                entry = {"lang": lang, "text": text, "offset": hexs(target),
                         "slot": hexs(word), "table": hexs(offset),
                         "size": len(raw) + 1}
                by_key[key] = entry
                options.append(entry)
    return options


def unique_texts(entries: list[dict], key: str) -> list[str]:
    out, seen = [], set()
    for entry in entries:
        text = entry.get(key)
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


# 两种表均为六组 (属性, 正文指针) 和两个按钮指针，语言块尾部长度不同。
DIALOG_TABLES = ((0x43544, 213, 0x3C), (0x49C6C, 114, 0x38))
DIALOG_FIELDS = (4, 12, 20, 28, 36, 44, 48, 52)


def iter_dialogs(data: bytes) -> list[dict]:
    dialogs = []
    for start, count, stride in DIALOG_TABLES:
        for index in range(count):
            base = start + index * (2 * stride + 4)
            if base + stride + 56 > len(data):
                break
            record: dict[str, Any] = {"offset": hexs(base)}
            for lang, block in (("en", base), ("jp", base + stride)):
                slots = {}
                for delta in DIALOG_FIELDS:
                    word = block + delta
                    if not read_u32(data, word) and delta >= 48:
                        slots[hexs(word)] = None
                        continue
                    target = pointer_at(data, word)
                    raw = read_cstr(data, target) if target is not None else None
                    if decode(raw, "ascii" if lang == "en" else "cp932") is None:
                        break
                    slots[hexs(word)] = hexs(target)
                if len(slots) != len(DIALOG_FIELDS):
                    break
                record[lang] = slots
            else:
                dialogs.append(record)
    return dialogs


def text_references(data: bytes, catalog: dict) -> dict:
    """按文本偏移合并物理槽位，结构化表的语言证据优先于扫描。"""
    refs = {}

    def add(offset, lang, slot):
        refs.setdefault(offset, {}).setdefault(lang, set()).add(slot)

    for page in catalog["pages"]:
        for field, slot in page["slots"].items():
            add(page["offsets"][field], field[:2], slot)
    for item in catalog["items"] + catalog["quick_menus"]:
        for lang in ("en", "jp"):
            for slot in item.get(lang + "_slots", [item[lang + "_slot"]]):
                add(item[lang + "_offset"], lang, slot)
            secondary = item.get(lang + "_secondary")
            if secondary:
                add(secondary["offset"], lang, secondary["slot"])
    for option in catalog["options"]:
        for slot in option.get("slots", [option["slot"]]):
            add(option["offset"], option["lang"], slot)
    for dialog in catalog["dialogs"]:
        for lang in ("en", "jp"):
            for slot, offset in dialog[lang].items():
                if offset is not None:
                    add(offset, lang, slot)
    for item in catalog["ui_strings"] + catalog["ascii_strings"]:
        for slot in item.get("pointer_offsets", [item["pointer_offset"]]):
            add(item["offset"], "candidate", slot)

    # 已知菜单文本也可能在表外被复用。保留匹配值，但不据此决定写入。
    offsets = {int(key, 16): key for key in refs}
    for i, (value,) in enumerate(struct.iter_unpack(">I", data[:len(data) // 4 * 4])):
        if value - BASE in offsets:
            add(offsets[value - BASE], "candidate", hexs(i * 4))

    result = {}
    for offset in sorted(refs, key=lambda s: int(s, 16)):
        groups = refs[offset]
        known = groups.get("en", set()) | groups.get("jp", set())
        if "candidate" in groups:
            groups["candidate"] -= known
        raw = read_cstr(data, int(offset, 16), 256)
        entry = {"text": decode(raw, "cp932"), "slot_bytes": (len(raw) + 1) if raw is not None else 0,
                 "pointer_count": len(known | groups.get("candidate", set()))}
        for lang in ("en", "jp", "candidate"):
            if groups.get(lang):
                entry[lang] = sorted(groups[lang], key=lambda s: int(s, 16))
        result[offset] = entry
    return result


def index_japanese_texts(catalog: dict) -> dict[str, list[dict]]:
    english_offsets = {
        page["offsets"][field] for page in catalog["pages"] for field in ("en_title", "en_label")
    }
    english_offsets.update(offset for page in catalog.get("unpaired_pages", ())
                           for offset in page.get("offsets", {}).values())
    english_offsets.update(item["en_offset"] for item in catalog["items"])
    english_offsets.update(qm["en_offset"] for qm in catalog.get("quick_menus", ()))
    english_offsets.update(option["offset"] for option in catalog["options"] if option["lang"] == "en")
    references = catalog.get("text_references", {})
    english_offsets.update(offset for offset, ref in references.items() if ref.get("en"))
    index: dict[str, list[dict]] = {}

    def add(text, where, pointer, offset, size, *, english=None, icon=0,
            pointer_offsets=None):
        if text:
            entry = {
                "where": where,
                "en": english,
                "pointer_offset": pointer,
                "text_offset": offset,
                "text_address": hexs(BASE + int(offset, 16)),
                "slot_bytes": size,
                "icon_prefix_bytes": int(bool(icon)),
                "ascii_only": text.isascii(),
                "shared_with_english": offset in english_offsets,
            }
            if pointer_offsets and len(pointer_offsets) > 1:
                entry["pointer_offsets"] = pointer_offsets
            index.setdefault(text, []).append(entry)

    for page in catalog["pages"]:
        for field in ("title", "label"):
            jp = f"jp_{field}"
            add(page[jp], f"page[{page['index']}].{jp}", page["slots"][jp],
                page["offsets"][jp], page["sizes"][jp], english=page[f"en_{field}"],
                icon=page["icon"] if field == "label" else 0)
    for item in catalog["items"]:
        add(item["jp"], f"item[{item['index']}]", item["jp_slot"], item["jp_offset"],
            item["jp_size"], english=item["en"], pointer_offsets=item.get("jp_slots"))
    for option in catalog["options"]:
        if option["lang"] == "jp":
            add(option["text"], f"option[{option['table']}]", option["slot"], option["offset"], option["size"],
                pointer_offsets=option.get("slots"))
    for qm in catalog.get("quick_menus", ()):
        add(qm["jp"], f"quick[{qm['jp_slot']}]", qm["jp_slot"], qm["jp_offset"], qm["jp_size"], english=qm["en"])
    for section, key in (("ascii_strings", "text"), ("ui_strings", "jp")):
        for item in catalog.get(section, ()):
            if section == "ascii_strings" and item["category"] != "single_lang_ui":
                continue
            ref = references.get(item["offset"], {})
            structured = set(ref.get("en", ())) | set(ref.get("jp", ()))
            slots = [ptr for ptr in item.get("pointer_offsets", [item["pointer_offset"]])
                     if ptr not in structured]
            if slots:
                add(item[key], item.get("category", "ui"), slots[0], item["offset"], item["size"],
                    pointer_offsets=slots)
    indexed = {ptr for entries in index.values() for entry in entries
               for ptr in entry.get("pointer_offsets", [entry["pointer_offset"]])}
    for item in catalog["items"]:
        secondary = item.get("jp_secondary")
        if secondary and secondary["slot"] not in indexed:
            offset = secondary["offset"]
            ref = references[offset]
            add(ref["text"], f"item[{item['index']}].secondary", secondary["slot"], offset, ref["slot_bytes"])
            indexed.add(secondary["slot"])
    for offset, ref in references.items():
        slots = [ptr for ptr in ref.get("jp", ()) if ptr not in indexed]
        if slots and ref["text"]:
            add(ref["text"], "dialog", slots[0], offset, ref["slot_bytes"], pointer_offsets=slots)
    return dict(sorted(index.items()))


def iter_ui_strings(component1: bytes, pages: list[dict], unpaired: list[dict],
                    items: list[dict], options: list[dict],
                    quick_menus: list[dict] | None = None,
                    start: int = 0x10000) -> list[dict]:
    """扫描主菜单表之外被大端指针引用的全部日文界面字符串。"""
    known = set()
    for page in pages:
        for field in ("jp_title", "jp_label", "en_title", "en_label"):
            known.add(int(page["offsets"][field], 16))
            # 图标 0x09、0x0d 也能被解码为文本空白，排除含图标的原始入口。
            known.add(pointer_at(component1, int(page["slots"][field], 16)))
    for page in unpaired:
        for offset in page.get("offsets", {}).values():
            known.add(int(offset, 16))
    for item in items:
        known.add(int(item["jp_offset"], 16))
        known.add(int(item["en_offset"], 16))
    for opt in options:
        known.add(int(opt["offset"], 16))
    for qm in quick_menus or ():
        known.add(int(qm["jp_offset"], 16))
        known.add(int(qm["en_offset"], 16))

    pointers: dict[int, list[int]] = {}
    for i, (value,) in enumerate(struct.iter_unpack(">I", component1[:len(component1) // 4 * 4])):
        offset = value - BASE
        if start <= offset < len(component1):
            pointers.setdefault(offset, []).append(i * 4)

    ui_strings = []
    pos = start
    limit = len(component1)
    while pos < limit:
        if component1[pos] == 0:
            pos += 1
            continue
        nul = component1.find(b"\x00", pos, limit)
        if nul < 0:
            break
        raw = component1[pos:nul]
        if (pos not in known
                and pos in pointers
                and 2 <= len(raw) <= 200
                and any(0x81 <= b <= 0x9F or 0xE0 <= b <= 0xEF for b in raw)):
            try:
                text = raw.decode("shift_jis")
            except UnicodeDecodeError:
                text = ""
            if (text
                    and all(ch.isprintable() or ch in "\r\n\t\x11\x12\x13\x14\x15\x1f" for ch in text)
                    and any(0x3040 <= ord(c) <= 0x30FF or 0x4E00 <= ord(c) <= 0x9FFF for c in text)):
                refs = pointers[pos]
                entry = {
                    "offset": hexs(pos),
                    "pointer_offset": hexs(refs[0]),
                    "size": len(raw) + 1,
                    "jp": text,
                }
                if len(refs) > 1:
                    entry["pointer_offsets"] = [hexs(r) for r in refs]
                ui_strings.append(entry)
        pos = nul + 1
    return ui_strings


_NON_UI_ASCII_RE = re.compile(
    r"^(C:\\|.*%.*|.*ABCD.*|.*abcd.*|DX3867.*|ICOM.*|API52.*|IcomClone.*|\.\w+$)"
)


def iter_ascii_strings(component1: bytes, pages: list[dict], unpaired: list[dict],
                       items: list[dict], options: list[dict],
                       quick_menus: list[dict], ui_strings: list[dict],
                       start: int = 0x10000) -> list[dict]:
    """提取并分类所有其余被大端指针引用的可打印 ASCII 字符串，确保基线不遗漏。"""
    known = set()
    for page in pages:
        for field in ("jp_title", "jp_label", "en_title", "en_label"):
            known.add(int(page["offsets"][field], 16))
            # 图标 0x09、0x0d 也能被解码为文本空白，排除含图标的原始入口。
            known.add(pointer_at(component1, int(page["slots"][field], 16)))
    for page in unpaired:
        for offset in page.get("offsets", {}).values():
            known.add(int(offset, 16))
    for item in items:
        known.add(int(item["jp_offset"], 16))
        known.add(int(item["en_offset"], 16))
    for qm in quick_menus:
        known.add(int(qm["jp_offset"], 16))
        known.add(int(qm["en_offset"], 16))
    for opt in options:
        known.add(int(opt["offset"], 16))
    for ui in ui_strings:
        known.add(int(ui["offset"], 16))

    jp_ptr_words = {
        int(ptr, 16)
        for ui in ui_strings
        for ptr in ui.get("pointer_offsets", (ui["pointer_offset"],))
    }

    pointers: dict[int, list[int]] = {}
    for i, (value,) in enumerate(struct.iter_unpack(">I", component1[:len(component1) // 4 * 4])):
        offset = value - BASE
        if start <= offset < len(component1):
            pointers.setdefault(offset, []).append(i * 4)

    def classify(text: str, refs: list[int]) -> str:
        if _NON_UI_ASCII_RE.match(text):
            return "system"
        if any(0x26390 <= p < 0x26D50 for p in refs):
            return "en_menu_table"
        if any(0x25B70 <= p < 0x26390 for p in refs):
            return "sd_path"
        if any(0x37AC0 <= p < 0x38430 for p in refs):
            return "aprs_symbol_en"
        if any(0x40000 <= p < 0x52000 for p in refs):
            return "en_dialog_or_paired"
        for p in refs:
            if any(abs(p - jp_p) <= 0x18 for jp_p in jp_ptr_words):
                return "en_paired"
        if any(p < 0x52000 for p in refs):
            return "single_lang_ui"
        return "code_or_other"

    ascii_strings = []
    pos = start
    limit = len(component1)
    while pos < limit:
        if component1[pos] == 0:
            pos += 1
            continue
        nul = component1.find(b"\x00", pos, limit)
        if nul < 0:
            break
        raw = component1[pos:nul]
        if pos not in known and pos in pointers and 2 <= len(raw) <= 200 and raw.isascii():
            try:
                text = raw.decode("ascii")
            except UnicodeDecodeError:
                text = ""
            if text and all(ch.isprintable() or ch in "\r\n\t" for ch in text):
                refs = pointers[pos]
                entry = {
                    "offset": hexs(pos),
                    "pointer_offset": hexs(refs[0]),
                    "size": len(raw) + 1,
                    "category": classify(text, refs),
                    "text": text,
                }
                if len(refs) > 1:
                    entry["pointer_offsets"] = [hexs(r) for r in refs]
                ascii_strings.append(entry)
        pos = nul + 1
    # 1.27 的两个静噪表均为 (标志, 文本指针, 字节长度) 三元组。
    by_offset = {int(item["offset"], 16): item for item in ascii_strings}
    labels = ["OPEN", "AUTO", *(f"LEVEL{i}" for i in range(1, 10))]
    for first in (0x3D1A4, 0x4342C):
        records = []
        for index, label in enumerate(labels):
            slot = first + index * 12
            target = pointer_at(component1, slot)
            item = by_offset.get(target) if target is not None else None
            if (not item or item["text"] != label or item["pointer_offset"] != hexs(slot)
                    or read_u32(component1, slot - 4) != 0x01000000
                    or read_u32(component1, slot + 4) != len(label) << 24):
                break
            records.append((item, slot))
        else:
            for item, slot in records:
                item.update(category="single_lang_ui", length_offset=hexs(slot + 4))
    return ascii_strings


def build_catalog(component1: bytes, source: Path, dat_sha256: str | None = None, *,
                  component4: bytes | None = None) -> dict:
    if component4 is None:
        component4 = dict(unpack(read_source(source))[0])["component4.bin"]
    images, groups = bitmaps.inventory(component1, component4)
    pages, unpaired = iter_pages(component1)
    items = iter_items(component1)
    quick_menus, quick_subs = iter_quick_menus(component1)
    options = iter_options(component1, items, quick_subs)
    ui_strings = iter_ui_strings(component1, pages, unpaired, items, options, quick_menus)
    ascii_strings = iter_ascii_strings(component1, pages, unpaired, items, options, quick_menus, ui_strings)

    def stats(entries, key):
        texts = unique_texts(entries, key)
        return {"entries": len(entries), "unique": len(texts)}

    catalog = {
        "schema": "id52-text-catalog-v6",
        "source": {
            "dat": source.name,
            "component4_sha256": bitmaps.STOCK_HASH,
            "dat_sha256": dat_sha256 or hashlib.sha256(read_source(source)).hexdigest(),
            "component1_sha256": hashlib.sha256(component1).hexdigest(),
            "component1_size": len(component1),
            "component1_base": hexs(BASE),
        },
        "tables": {
            "item_table": {"offset": hexs(ITEM_TABLE), "stride": hexs(ITEM_STRIDE),
                           "language_stride": hexs(LANG_STRIDE)},
            "page_table": {"offset": hexs(NODE_START), "end": hexs(NODE_END)},
        },
        "pages": pages,
        "unpaired_pages": unpaired,
        "items": items,
        "quick_menus": quick_menus,
        "options": options,
        "ui_strings": ui_strings,
        "ascii_strings": ascii_strings,
        "bitmaps": images,
        "bitmap_texts": groups,
        "dialogs": iter_dialogs(component1),
        "stats": {
            "pages": stats(pages, "jp_title"),
            "item_labels": stats(items, "jp"),
            "options": {"entries": len(options),
                        "unique_en": len({o["text"] for o in options if o["lang"] == "en"}),
                        "unique_jp": len({o["text"] for o in options if o["lang"] == "jp"})},
            "ui_strings": stats(ui_strings, "jp"),
            "ascii_strings": stats(ascii_strings, "text"),
        },
    }
    catalog["text_references"] = text_references(component1, catalog)
    catalog["japanese_texts"] = index_japanese_texts(catalog)
    return catalog


def print_summary(catalog: dict) -> None:
    stats = catalog["stats"]
    print(f"页面配对  : {stats['pages']['entries']} 组（唯一非空日文标题 {stats['pages']['unique']}）")
    print(f"未配对记录: {len(catalog['unpaired_pages'])}")
    print(f"设置项    : {stats['item_labels']['entries']} 条"
          f"（唯一日文标签 {stats['item_labels']['unique']}）")
    print(f"选项字符串: {stats['options']['entries']} 条"
          f"（英文 {stats['options']['unique_en']} / 日文 {stats['options']['unique_jp']}）")
    if "ui_strings" in stats:
        print(f"独立界面串: {stats['ui_strings']['entries']} 条"
              f"（唯一日文 {stats['ui_strings']['unique']}）")
    print(f"双语弹窗  : {len(catalog['dialogs'])} 组")
    shared = [i for i in catalog["items"] if i["shared_text"]]
    print(f"英文/日文共用同一字符串的条目: {len(shared)}")
    for item in shared[:5]:
        print(f"   idx {item['index']:3d} {item['en']!r}")


def write_catalog(path: Path, catalog: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sections = []
    for key, value in catalog.items():
        if key in ("dialogs", "bitmaps"):
            rows = [json.dumps(row, ensure_ascii=False) for row in value]
            body = "[\n    " + ",\n    ".join(rows) + "\n  ]"
        elif key in ("text_references", "bitmap_texts"):
            rows = [f'"{offset}": ' + json.dumps(row, ensure_ascii=False)
                    for offset, row in value.items()]
            body = "{\n    " + ",\n    ".join(rows) + "\n  }"
        else:
            body = json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\n  ")
        sections.append(f'  "{key}": {body}')
    path.write_text("{\n" + ",\n".join(sections) + "\n}\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="id52 catalog", description="ID-52 固件文案清单提取")
    parser.add_argument("--dat", type=Path, default=STOCK_DAT)
    parser.add_argument("--components", type=Path, help="核对已有目录中的原厂 component1.bin 和 component4.bin")
    parser.add_argument("--out", type=Path, help=f"默认输出 {STOCK_CATALOG}")
    parser.add_argument("--bitmap-dir", type=Path, help="导出带图像 ID 的 component4 原图总览")
    args = parser.parse_args(argv)

    images, report = unpack(read_source(args.dat))
    component1 = dict(images)["component1.bin"]
    if args.components is not None:
        path = args.components / "component1.bin"
        if path.read_bytes() != component1:
            parser.error(f"{path} 与原厂固件 {args.dat} 的 component1 不一致")
    component4 = dict(images)["component4.bin"]
    if args.components is not None and (args.components / "component4.bin").read_bytes() != component4:
        parser.error("component4 与原厂固件不一致")
    catalog = build_catalog(component1, args.dat, report["input_sha256"], component4=component4)
    if args.bitmap_dir:
        bitmaps.atlas(component4, catalog["bitmaps"], args.bitmap_dir)
    print(f"位图资源  : {len(catalog['bitmaps'])} 张，双语标签 {len(catalog['bitmap_texts'])} 组")
    out = args.out or (STOCK_CATALOG if args.dat.resolve() == STOCK_DAT.resolve() else BUILD_CATALOG)
    write_catalog(out, catalog)
    print_summary(catalog)
    print(f"输出: {out}")
    return 0
