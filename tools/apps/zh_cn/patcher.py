"""ID-52 简体中文译文加载、字符串重定位与字形注入核心逻辑。"""

from __future__ import annotations

import json
import struct
from pathlib import Path

from emu.utils import glyph_map
from tools._id52 import catalog as catalog_tool
from tools._id52 import dat as core
from tools._id52 import menu_tiles
from tools._id52 import text as firmware_text

TARGET_FONTS = (0, 3, 4)          # 菜单正文所用字体；三套共用同一组外字码位
C1_ALLOC_START = 0x18FDCC         # component1 末段 0xFF 空洞起点
C1_ALLOC_END = 0x1FD800           # component1 末段 0xFF 空洞终点
EMPTY_STRING_OFFSET = 0x5B9AB     # 原厂空字符串 "" 所在偏移
ROOT = Path(__file__).resolve().parents[3]
DEFAULT_WORDS = ROOT / "wordlists/zh_cn_menu.json"
DEFAULT_FONT = ROOT / "assets/fonts/NotoSansSC-Regular.otf"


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


def _dialog_empty_offset(catalog: dict, component1: bytes) -> int:
    refs = catalog["text_references"]
    offsets = {
        int(offset, 16)
        for dialog in catalog["dialogs"]
        for offset in dialog["jp"].values()
        if offset is not None and refs[offset]["text"] == ""
    }
    if len(offsets) != 1:
        raise BuildError(f"日文弹窗空串无法唯一定位：{len(offsets)} 个候选")
    offset = offsets.pop()
    if component1[offset:offset + 1] != b"\0":
        raise BuildError(f"弹窗空串偏移 {offset:#x} 不是 NUL")
    return offset


def _rx_mov_index(component1: bytes) -> dict[int, list[int]]:
    """索引 MOV.L #imm32,Rd 的指令偏移。立即数可跨字，不能用作可重定位的数据指针。"""
    code = core.word_swap(component1)
    index: dict[int, list[int]] = {}
    pc = code.find(b"\xfb")
    while 0 <= pc <= len(code) - 6:
        if code[pc + 1] & 0x0F == 2:
            offset = struct.unpack_from("<I", code, pc + 2)[0] - core.COMPONENT1_BASE
            if 0 <= offset < len(code):
                index.setdefault(offset, []).append(pc)
        pc = code.find(b"\xfb", pc + 1)
    return index


def rx_mov_points_to(component1: bytes | bytearray, pc: int, offset: int) -> bool:
    """按 RX 取指顺序复核指令和文本地址，pc 为 component1 内偏移。"""
    if pc < 0 or pc + 6 > len(component1):
        return False
    insn = bytes(component1[i ^ 3] for i in range(pc, pc + 6))
    return (insn[0] == 0xFB and insn[1] & 0x0F == 2
            and int.from_bytes(insn[2:], "little") == core.COMPONENT1_BASE + offset)


def _remap_translations(
    baseline: dict, catalog: dict, component1: bytes, translations: dict[str, str | tuple[str, str]],
) -> tuple[dict[str, str | tuple[str, str]], dict[int, dict], list[dict]]:
    """以完整的日文指针组认定同一条文案。结构化表优先于扫描得到的引用。"""
    refs = catalog["text_references"]
    by_slots = {
        tuple(ref.get("jp") or ref["candidate"]): offset
        for offset, ref in refs.items()
        if ref.get("jp") or ref.get("candidate")
    }
    resolved: dict[str, str | tuple[str, str]] = {}
    rx_index = None
    rx_targets: dict[int, dict] = {}
    skipped = []
    for key, value in translations.items():
        if isinstance(value, tuple):
            jp, zh = value
            key = hex(int(key, 16))
            source = baseline["text_references"].get(key)
            entries = baseline["japanese_texts"].get(jp, ())
            if not source or source["text"] != jp or not any(e["text_offset"] == key for e in entries):
                raise BuildError(f"基准清单未收录或原文不符：{key} ({jp!r})")
            slots = source.get("jp") or source["candidate"]
            target = by_slots.get(tuple(slots))
            if target is None:
                # 欧版恰好对齐的指令立即数，在日版可能跨字。只接受原址、独占的表外文本。
                offset = int(key, 16)
                raw = jp.encode("cp932") + b"\0"
                if (
                    source.get("jp") or source.get("en") or len(slots) != 1 or key in refs
                    or catalog_tool.pointer_at(component1, int(slots[0], 16)) is not None
                    or not any(e["text_offset"] == key and e["where"] == "ui" for e in entries)
                    or source["slot_bytes"] != len(raw) or component1[offset - 1:offset + len(raw)] != b"\0" + raw
                ):
                    raise BuildError(f"日版指针组不符：{key} ({jp!r})")
                if rx_index is None:
                    rx_index = _rx_mov_index(component1)
                pcs = rx_index.get(offset, ())
                if not pcs:
                    skipped.append({"offset": key, "jp": jp, "zh": zh, "refs": ["ui"], "skip": "未找到 RX 文本引用"})
                    continue
                if len(pcs) != 1 or any(pos in rx_index for pos in range(offset + 1, offset + len(raw))):
                    raise BuildError(f"日版 RX 文本引用不唯一或存在中段引用：{key}")
                if offset in rx_targets:
                    raise BuildError(f"日版词表重复目标：{key}")
                if zh and zh != jp:
                    rx_targets[offset] = {
                        "offset": offset, "string_start": offset, "size": len(raw), "zh": zh,
                        "rx_pc": pcs[0], "refs": [{"where": "ui", "jp": jp, "en": None}],
                    }
                continue
            if any(refs[target].get(field) != source.get(field) for field in ("text", "jp", "en", "slot_bytes")):
                raise BuildError(f"日版引用或原文不符：{key} ({jp!r})")
            key = target
        if key in resolved:
            raise BuildError(f"日版词表重复目标：{key}")
        resolved[key] = value
    return resolved, rx_targets, skipped


def resolve_targets(
    catalog: dict, translations: dict[str, str | tuple[str, str]], component1: bytes,
) -> tuple[dict[int, dict], dict[int, dict], int, list[dict]]:
    """两种构建共用相同的指针定位，标题和入口即使同名也必须分别匹配。"""
    from tools.apps.app_hub import STOCK_52E127_SHA256, STOCK_52J127_SHA256

    empty_offset = _dialog_empty_offset(catalog, component1)
    rx_targets = {}
    skipped = []
    if catalog["source"]["dat_sha256"] == STOCK_52J127_SHA256:
        baseline = json.loads((ROOT / catalog_tool.STOCK_CATALOG).read_text(encoding="utf-8"))
        if baseline["source"]["dat_sha256"] != STOCK_52E127_SHA256:
            raise BuildError("词表基准清单不是 52E127 原厂清单")
        translations, rx_targets, skipped = _remap_translations(baseline, catalog, component1, translations)
    targets = collect_targets(catalog, translations)
    targets.update(rx_targets)
    return targets, collect_shared_targets(catalog, translations), empty_offset, skipped


def collect_targets(
    catalog: dict,
    translations: dict[str, str | tuple[str, str]],
) -> dict[int, dict]:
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
            targets[offset] = {
                "offset": offset,
                "size": size,
                "zh": zh,
                "string_start": offset - (1 if icon else 0),
                "refs": [ref],
            }
            return
        if record["zh"] != zh:
            raise BuildError(
                f"同一字符串被译成两种文本：0x{offset:x} "
                f"{record['zh']!r} / {zh!r}（{record['refs'][0]['where']} 与 {ref['where']}）"
            )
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
            add(
                offset,
                slot["slot_bytes"],
                zh,
                {"where": slot["where"], "jp": source, "en": slot["en"]},
                slot["icon_prefix_bytes"],
            )
            continue

        source, zh = key, value
        if source not in sources:
            raise BuildError(f"原厂清单未收录的译文键：{source!r}")
        if not zh or zh == source:
            continue
        for slot in sources[source]:
            if slot["shared_with_english"]:
                continue
            add(
                int(slot["text_offset"], 16),
                slot["slot_bytes"],
                zh,
                {"where": slot["where"], "jp": source, "en": slot["en"]},
                slot["icon_prefix_bytes"],
            )

    return targets


def pointer_index(component1: bytes | bytearray) -> dict[int, list[int]]:
    index: dict[int, list[int]] = {}
    for i, (value,) in enumerate(struct.iter_unpack(">I", component1[: len(component1) // 4 * 4])):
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


def collect_shared_targets(
    catalog: dict,
    translations: dict[str, str | tuple[str, str]],
) -> dict[int, dict]:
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


def split_display_language(
    component1: bytearray,
    catalog: dict,
    labels: dict,
    overrides: dict[int, dict],
    dest: int = C1_ALLOC_START,
) -> dict:
    """复制四个语言选项，仅重定向显示设置，不改变语言枚举或默认值。"""
    if not isinstance(labels, dict) or not all(
        isinstance(labels.get(k), str) and labels[k] for k in ("en", "zh")
    ):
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
    if component1[dest : dest + 16] != b"\xff" * 16:
        raise BuildError("显示语言选项表分配区非空")
    component1[dest : dest + 16] = component1[table : table + 16]
    struct.pack_into(">I", component1, slots["Display Language"], core.COMPONENT1_BASE + dest)
    for delta, key, original in ((4, "en", "Japanese"), (12, "zh", "日本語")):
        ptr = dest + delta
        overrides[ptr] = {
            "pointer_offset": ptr,
            "source": "Display Language " + key,
            "jp": original,
            "zh": labels[key],
        }
    return {
        "original": hex(table),
        "display": hex(dest),
        "slots": {name: hex(ptr) for name, ptr in slots.items()},
    }


def apply_pointer_overrides(
    component1: bytearray,
    overrides: dict[int, dict],
    mapping: dict[str, int],
    alloc_start: int = C1_ALLOC_START,
    alloc_end: int = C1_ALLOC_END,
    empty_string_offset: int = EMPTY_STRING_OFFSET,
) -> tuple[list[dict], list[dict]]:
    """在 component1 空闲 0xFF 区域写入重定位译文（相同译文自动去重复用）并改写指针槽位。"""
    written, skipped = [], []
    cursor = alloc_start
    allocated: dict[bytes, int] = {}
    for pointer_offset in sorted(overrides):
        record = overrides[pointer_offset]
        expected_jp, zh = record["jp"], record["zh"]
        source = record.get("source", f"0x{pointer_offset:x}")
        target = int.from_bytes(component1[pointer_offset : pointer_offset + 4], "big") - core.COMPONENT1_BASE
        if target < 0 or target >= len(component1):
            raise BuildError(f"指针槽位 0x{pointer_offset:x} 未指向 component1")
        end = component1.find(b"\0", target)
        if end < 0 or bytes(component1[target:end]) != expected_jp.encode("cp932"):
            raise BuildError(f"指针槽位 0x{pointer_offset:x} 原文不符：期望 {expected_jp!r}")
        if zh == "":
            if component1[empty_string_offset] != 0:
                raise BuildError(f"空串偏移 0x{empty_string_offset:x} 不是 NUL")
            component1[pointer_offset : pointer_offset + 4] = (
                core.COMPONENT1_BASE + empty_string_offset
            ).to_bytes(4, "big")
            written.append({
                "offset": f"0x{empty_string_offset:x}",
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
            if cursor + need > alloc_end or any(b != 0xFF for b in component1[cursor : cursor + need]):
                raise BuildError(f"component1 空闲区 0x{cursor:x} 空间不足或非 0xFF")
            component1[cursor : cursor + need] = payload
            allocated[payload] = cursor
            addr_off = cursor
            cursor += need
        component1[pointer_offset : pointer_offset + 4] = (core.COMPONENT1_BASE + addr_off).to_bytes(4, "big")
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
    raw = bytes(component1[offset : offset + span - 1])
    allowed = {core.COMPONENT1_BASE + record["string_start"], core.COMPONENT1_BASE + offset}
    risky = []
    for word in owners:
        value = int.from_bytes(component1[word : word + 4], "big")
        if value in allowed:
            continue
        delta = value - (core.COMPONENT1_BASE + offset)
        if delta < 0 or delta > len(raw):
            continue
        if is_text_boundary(raw, delta):
            risky.append(word)
    return risky


def apply_patches(
    component1: bytearray,
    targets: dict[int, dict],
    mapping: dict[str, int],
    text_pointer_words: set[int] | None = None,
) -> tuple[list[dict], list[dict]]:
    """在原槽位内写入译文并返回写入与跳过记录。保留指针引用的原始后缀。"""
    written, skipped = [], []
    pointers = pointer_index(component1)
    for offset in sorted(targets):
        record = targets[offset]
        zh = record["zh"]
        buffer, missing = firmware_text.encode_zh(zh, mapping)
        need = len(buffer) + 1
        span = record["size"]
        rx_pc = record.get("rx_pc")
        owners = [
            word
            for pos in range(record["string_start"], offset + span)
            for word in pointers.get(pos, ())
            if rx_pc is not None or text_pointer_words is None or word in text_pointer_words
        ]
        entry = {
            "offset": f"0x{offset:x}",
            "size": span,
            "zh": zh,
            "jp": record["refs"][0]["jp"],
            "en": record["refs"][0]["en"],
            "refs": [ref["where"] for ref in record["refs"]],
            "bytes_written": need,
            "spare": span - need,
            "pointer_owners": len(owners),
        }
        if missing:
            entry["skip"] = "无法编码：" + "".join(missing)
            skipped.append(entry)
            continue
        if need > span:
            entry["skip"] = f"超出槽位（需 {need} 字节，槽位 {span} 字节）"
            skipped.append(entry)
            continue
        stray = stray_owners(component1, record, owners)
        writable = min(
            (int.from_bytes(component1[word : word + 4], "big") - core.COMPONENT1_BASE - offset for word in stray),
            default=span,
        )
        entry["spare"] = writable - need
        if need > writable:
            entry["skip"] = f"存在指向文本中段的字符边界指针（{len(stray)} 处）"
            skipped.append(entry)
            continue
        if rx_pc is not None:
            if not rx_mov_points_to(component1, rx_pc, offset) or catalog_tool.read_cstr(component1, offset) != entry["jp"].encode("cp932"):
                raise BuildError(f"日版 RX 引用或原文已变化：{offset:#x}")
            entry["rx_pc"] = hex(rx_pc)
        elif not pointers.get(record["string_start"]) and not pointers.get(offset):
            entry["skip"] = "没有任何指针指向该字符串"
            skipped.append(entry)
            continue
        before = bytes(component1[offset : offset + span])
        component1[offset : offset + writable] = buffer + b"\0" * (writable - need + 1)
        entry["before_hex"] = before.hex()
        entry["after_hex"] = bytes(component1[offset : offset + span]).hex()
        written.append(entry)
    return written, skipped


def app_translations(word_data: dict) -> dict[str, dict[bytes, str]]:
    """Plugin labels have stable source strings but no stock ROM offsets."""
    apps = word_data.get("app_translations", {})
    if not isinstance(apps, dict):
        raise BuildError("app_translations 须为按模块名分组的字典")
    result: dict[str, dict[bytes, str]] = {}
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


def encode_app_labels(
    apps: dict[str, dict[bytes, str]],
    mapping: dict[str, int],
) -> dict[str, dict[bytes, bytes]]:
    result: dict[str, dict[bytes, bytes]] = {}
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
    words_path: Path = DEFAULT_WORDS,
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
    targets, overrides, empty_off, unmatched = resolve_targets(catalog, translations, orig_c1)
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
    texts.extend(text for app_lbls in apps.values() for text in app_lbls.values())
    hanzi = sorted({ch for t in texts for ch in t if firmware_text.is_hanzi(ch)})

    fonts = [f for f in core.read_fonts(orig_c1, orig_c4) if f["index"] in TARGET_FONTS]
    if len(fonts) != len(TARGET_FONTS):
        raise BuildError("字库目录里找不到字体 0/3/4")

    patched_c4, glyphs = firmware_text.inject(
        hanzi, fonts, orig_c4, str(DEFAULT_FONT), redraw_hanzi=True
    )
    mapping = {char: int(code, 0) for char, code in glyphs["mapping"].items()}
    if render_tiles:
        patched_c4 = menu_tiles.render(patched_c4, next(f for f in fonts if f["index"] == 3), mapping, tiles)
    if bitmap_labels:
        patched_c4 = menu_tiles.render_badges(patched_c4, catalog, bitmap_labels, DEFAULT_FONT)
    if glyph_map.read(patched_c4) != {v: k for k, v in mapping.items()}:
        raise BuildError("component4 内嵌 Unicode 映射表回读失败")
    comp4[:] = patched_c4

    ptr_words = pointer_table_words(catalog)
    str_start = c1_alloc_start + (16 if language else 0)
    ov_written, ov_skipped = apply_pointer_overrides(
        comp1, overrides, mapping, str_start, c1_alloc_end, empty_string_offset=empty_off
    )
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
        "skipped": len(unmatched) + len(ov_skipped) + len(skipped),
        "skipped_entries": unmatched + ov_skipped + skipped,
        "tiles_redrawn": sum(1 for t in tiles if t),
        "badges_redrawn": len(bitmap_labels),
        "zh_mapping": mapping,
        "app_labels": encode_app_labels(apps, mapping),
    }
