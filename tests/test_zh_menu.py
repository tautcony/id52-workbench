"""用原厂 DAT 复核文案清单、词表覆盖和原位槽位。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from _id52 import build as menu  # noqa: E402
from _id52 import catalog as cat  # noqa: E402
from _id52 import dat as core  # noqa: E402
from _id52 import menu_tiles
from _id52 import preview as proto  # noqa: E402

WORDS = ROOT / "wordlists" / "zh_cn_menu.json"
STOCK = ROOT / cat.STOCK_DAT
STOCK_CATALOG = ROOT / cat.STOCK_CATALOG


def predicted_bytes(text: str) -> int:
    """按固件路径预估编码长度：汉字走两字节私有码位，其余按 Shift-JIS。"""
    total = 0
    for char in text:
        if proto.is_hanzi(char):
            total += 2
        else:
            total += len(char.encode("shift_jis"))
    return total


def has_kana(text: str) -> bool:
    return any("\u3040" <= char <= "\u30ff" or "\uff66" <= char <= "\uff9f" for char in text)


class MenuCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        images, report = core.unpack(STOCK.read_bytes())
        cls.main = images[0][1]
        cls.nor = images[3][1]
        cls.catalog = cat.build_catalog(cls.main, STOCK, report["input_sha256"])
        cls.pages = cls.catalog["pages"]
        cls.items = cls.catalog["items"]
        cls.options = cls.catalog["options"]
        cls.translations = menu.load_translations(WORDS)
        cls.targets = menu.collect_targets(cls.catalog, cls.translations)

    def test_stock_catalog_is_reproducible_and_matches_firmware_pointers(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            generated = Path(directory) / STOCK_CATALOG.name
            cat.write_catalog(generated, self.catalog)
            self.assertEqual(generated.read_bytes(), STOCK_CATALOG.read_bytes())
        for source, slots in self.catalog["japanese_texts"].items():
            for slot in slots:
                self.assertIs(slot["ascii_only"], source.isascii())
                offset = int(slot["text_offset"], 16)
                address = int(slot["text_address"], 16)
                pointer = cat.read_u32(self.main, int(slot["pointer_offset"], 16))
                self.assertEqual(address, core.COMPONENT1_BASE + offset)
                self.assertEqual(pointer, address - slot["icon_prefix_bytes"])
                self.assertEqual(self.main[offset:offset + slot["slot_bytes"]], source.encode("cp932") + b"\0")

    def test_catalog_with_edited_address_is_rejected(self):
        saved = json.loads(STOCK_CATALOG.read_text(encoding="utf-8"))
        saved["japanese_texts"]["ディスプレイ設定"][0]["text_address"] = "0xffe5508d"
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            modified = Path(directory) / STOCK_CATALOG.name
            cat.write_catalog(modified, saved)
            with self.assertRaisesRegex(menu.BuildError, "文案清单不一致"):
                menu.check_catalog(modified, self.catalog, STOCK)

    def test_unknown_translation_key_is_rejected(self):
        with self.assertRaisesRegex(menu.BuildError, "原厂清单未收录"):
            menu.collect_targets(self.catalog, {"不存在的原文": "译文"})

    def test_page_table_pairs_triples_by_position(self):
        self.assertEqual(len(self.pages), 193)
        self.assertEqual(self.catalog["unpaired_pages"], [])
        for page in self.pages:
            self.assertEqual(int(page["jp_triple"], 16) - int(page["en_triple"], 16), cat.LANG_STRIDE)
            self.assertIsNotNone(page["jp_title"])
            self.assertIsNotNone(page["en_title"])
            self.assertFalse(page["icon_mismatch"])
        lcd = self.pages[-1]
        self.assertEqual((lcd["en_title"], lcd["jp_title"], lcd["jp_label"]), ("", "", "LCDチェック"))
        self.assertEqual(self.catalog["japanese_texts"]["LCDチェック"][0]["text_address"], "0xffe55aa4")
        self.assertTrue(all(slot["shared_with_english"] for slot in self.catalog["japanese_texts"]["REFLECTOR"]))

    def test_item_table_starts_at_documented_offset_and_stops_at_table_end(self):
        self.assertEqual(self.items[0]["record_offset"], "0x2af84")
        self.assertEqual(self.items[0]["en"], "DTMF Speed")
        self.assertEqual(self.items[-1]["en"], "SKIP")
        self.assertEqual(len(self.items), 311)
        self.assertEqual(sum(1 for item in self.items if item["shared_text"]), 36)

    def test_option_tables_split_evenly_between_two_languages(self):
        self.assertGreater(len(self.options), 700)
        english = [option for option in self.options if option["lang"] == "en"]
        japanese = [option for option in self.options if option["lang"] == "jp"]
        self.assertEqual(sum(1 for option in english if option["text"]), len(english))
        self.assertTrue(any(option["text"] == "OFF" for option in english))
        self.assertTrue(any(option["text"] == "オート" for option in japanese))

    def test_every_kana_string_in_catalog_has_a_translation(self):
        needed = set()
        for page in self.pages:
            needed.update((page["jp_title"], page["jp_label"] or ""))
        for item in self.items:
            if item["jp"]:
                needed.add(item["jp"])
        for option in self.options:
            if option["lang"] == "jp":
                needed.add(option["text"])
        translated_jps = {v[0] if isinstance(v, tuple) else k for k, v in self.translations.items()}
        missing = sorted(text for text in needed
                         if has_kana(text) and text not in translated_jps)
        # 方位角与坐标模板使用半角 ﾟ 作为拼接符。
        self.assertEqual(missing, ["135ﾟSE", "180ﾟS", "225ﾟSW", "270ﾟW", "315ﾟNW",
                                   "360ﾟN", "45ﾟNE", "90ﾟE", "ddd.ddddﾟ",
                                   "dddﾟmm'ss\"", "dddﾟmm.mm'", "ﾟC", "ﾟF"])

    def test_wordlist_has_no_duplicate_or_conflicting_targets(self):
        by_offset = {}
        for offset, record in self.targets.items():
            self.assertNotIn(offset, by_offset)
            by_offset[offset] = record["zh"]
            self.assertTrue(record["zh"].strip(), f"0x{offset:x} 译文为空")

    def test_every_target_fits_its_original_slot(self):
        overflow = []
        for _offset, record in self.targets.items():
            need = predicted_bytes(record["zh"]) + 1
            if need > record["size"]:
                overflow.append((record["zh"], need, record["size"]))
        self.assertEqual(overflow, [])

    def test_shared_english_strings_are_not_retargeted(self):
        shared = {int(item["jp_offset"], 16) for item in self.items if item["shared_text"]}
        self.assertFalse(shared & set(self.targets))
        slots = self.catalog["japanese_texts"]["OFF"]
        shared_options = {int(slot["text_offset"], 16) for slot in slots
                          if slot["where"].startswith("option[") and slot["shared_with_english"]}
        self.assertTrue(shared_options)
        self.assertFalse(shared_options & set(menu.collect_targets(self.catalog, {"OFF": "关闭"})))

    def test_ascii_source_can_be_written_to_an_independent_slot(self):
        component = bytearray(8)
        component.extend(b"Check\0")
        component[:4] = (core.COMPONENT1_BASE + 8).to_bytes(4, "big")
        source = {"japanese_texts": {"Check": [{
            "text_offset": "0x8", "slot_bytes": 6, "where": "page[0].jp_label",
            "en": "Check", "icon_prefix_bytes": 0, "shared_with_english": False,
        }]}}
        targets = menu.collect_targets(source, {"Check": "检查"})
        written, skipped = menu.apply_patches(component, targets, {"检": 0xE020, "查": 0xE021})
        self.assertEqual(len(written), 1)
        self.assertEqual(skipped, [])
        self.assertEqual(component[8:], bytes.fromhex("e020e0210000"))

    def test_glyph_slots_cover_all_hanzi(self):
        fonts = [font for font in core.read_fonts(self.main, self.nor)
                 if font["index"] in menu.TARGET_FONTS]
        self.assertEqual(len(fonts), 3)
        shared = set(proto.free_slots(fonts[0], self.nor, limit=None))
        for font in fonts[1:]:
            shared &= set(proto.free_slots(font, self.nor, limit=None))
        hanzi = {char for record in self.targets.values()
                 for char in record["zh"] if proto.is_hanzi(char)}
        self.assertGreaterEqual(len(shared), len(hanzi))

    def test_ui_slots_include_return_prompts_and_active_log(self):
        for offset, label in {0x5b9c4: "是", 0x5b9c9: "否", 0x5b9dd: "确认取消编辑",
                              0x5e4c1: "以下功能正在运行", 0x5e4eb: "  通联日志",
                              0x54485: "语音发送", 0x59a84: "小时",
                              0x5b5c0: "时间"}.items():
            self.assertEqual(self.targets[offset]["zh"], label)
        fonts = [f for f in core.read_fonts(self.main, self.nor) if f["index"] in menu.TARGET_FONTS]
        labels = [r["zh"] for r in self.targets.values()] + list(filter(None, menu_tiles.LABELS))
        chars = sorted({c for label in labels for c in label if proto.is_hanzi(c)})
        stock = menu.stock_codes(chars, fonts, self.nor)
        injected = sorted(set(chars) - stock.keys())
        shared = set.intersection(*(set(proto.free_slots(f, self.nor, None)) for f in fonts))
        available = sorted(code for code in shared if code & 255 >= 32)
        self.assertLessEqual(len(injected), len(available))
        mapping = stock | dict(zip(injected, available))
        patched = bytearray(self.main)
        written, _ = menu.apply_patches(patched, self.targets, mapping)
        written_offsets = {int(item["offset"], 16) for item in written}
        for offset in (0x5b9c4, 0x5b9c9, 0x5b9dd, 0x5e4c1, 0x5e4eb, 0x54485):
            self.assertIn(offset, written_offsets)
            raw = bytes(patched[offset:patched.index(0, offset)])
            self.assertEqual(proto.decode_text(raw, mapping), self.targets[offset]["zh"])

    def test_secondary_menu_labels_are_translated(self):
        for offset, label in {
            0x570f5: "屏幕截图 电源键",
            0x57141: "屏幕截图 保存格式",
            0x573d7: "CI-V USB/Bluetooth→REMOTE 收发联动地址",
            0x58a7f: "直升机",
        }.items():
            self.assertEqual(self.targets[offset]["zh"], label)

    def test_menu_tiles_preserve_english_gps_and_selection_frame(self):
        font = core.read_fonts(self.main, self.nor)[3]
        labels = list(filter(None, menu_tiles.LABELS))
        mapping = {c: core.encode_sjis("日") for c in "".join(labels) if proto.is_hanzi(c)}
        result = menu_tiles.render(self.nor, font, mapping)
        for first in (347, 357, 735, 745):
            for i in range(10):
                start = menu_tiles.tile_offset(self.nor, first + i)
                end = start + 106 * 24 * 2
                if menu_tiles.LABELS[i]:
                    self.assertNotEqual(result[start:end], self.nor[start:end])
                else:
                    self.assertEqual(result[start:end], self.nor[start:end])
                self.assertEqual(result[start:start + 8], self.nor[start:start + 8])
                en = menu_tiles.tile_offset(self.nor, first + i - 20)
                self.assertEqual(result[en:en + 5088], self.nor[en:en + 5088])

    def test_shared_suffix_is_preserved_and_overlaps_are_rejected(self):
        component = bytearray(8) + bytearray(b"abcdef\0")
        for word, delta in ((0, 0), (4, 4)):
            component[word:word + 4] = (core.COMPONENT1_BASE + 8 + delta).to_bytes(4, "big")
        record = {"offset": 8, "string_start": 8, "size": 7, "zh": "ABCD",
                  "refs": [{"jp": "abcdef", "en": "", "where": "test"}]}
        written, skipped = menu.apply_patches(component, {8: record}, {})
        self.assertEqual(len(skipped), 1)
        self.assertEqual(component[8:], b"abcdef\0")
        record["zh"] = "ABC"
        written, skipped = menu.apply_patches(component, {8: record}, {})
        self.assertEqual(len(written), 1)
        self.assertEqual(component[8:], b"ABC\0ef\0")

    def test_words_outside_text_pointer_tables_are_not_stray_owners(self):
        component = bytearray(16) + bytearray(b"abcdef\0")
        component[0:4] = (core.COMPONENT1_BASE + 16).to_bytes(4, "big")
        # 代码区里恰好等于后缀地址的四字节值，不在任何文本指针表中。
        component[12:16] = (core.COMPONENT1_BASE + 18).to_bytes(4, "big")
        record = {"offset": 16, "string_start": 16, "size": 7, "zh": "ABCD",
                  "refs": [{"jp": "abcdef", "en": "", "where": "test"}]}
        written, skipped = menu.apply_patches(component, {16: record}, {},
                                              text_pointer_words={0})
        self.assertEqual(len(written), 1)
        self.assertEqual(skipped, [])
        self.assertEqual(component[16:], b"ABCD\0\0\0")

    def test_catalog_records_all_pointer_offsets_for_shared_ui_strings(self):
        masu = next(slot for slot in self.catalog["japanese_texts"]["ます。"]
                    if slot["text_offset"] == "0x5bd7f")
        self.assertEqual(len(masu["pointer_offsets"]), 13)
        self.assertIn("0x4c9ac", masu["pointer_offsets"])
        fw = next(slot for slot in self.catalog["japanese_texts"]["ファームウェアを書換え"]
                  if slot["text_offset"] == "0x5f59b")
        self.assertEqual(fw["pointer_offsets"], ["0x4ccb0", "0x4cd98"])

    def test_pointer_overrides_relocate_and_redirect_empty_strings(self):
        component = bytearray(menu.C1_ALLOC_START + 32)
        component[menu.EMPTY_STRING_OFFSET] = 0
        component[menu.C1_ALLOC_START:] = b"\xFF" * 32
        jp = "ファームウェアを書換え".encode("cp932")
        masu = "ます。".encode("cp932")
        component[0x100:0x100 + len(jp) + 1] = jp + b"\0"
        component[0x120:0x120 + len(masu) + 1] = masu + b"\0"
        component[0x40:0x44] = (core.COMPONENT1_BASE + 0x100).to_bytes(4, "big")
        component[0x44:0x48] = (core.COMPONENT1_BASE + 0x120).to_bytes(4, "big")
        overrides = {
            0x40: {"pointer_offset": 0x40, "jp": "ファームウェアを書換え", "zh": "ABC"},
            0x44: {"pointer_offset": 0x44, "jp": "ます。", "zh": ""},
        }
        written, skipped = menu.apply_pointer_overrides(component, overrides, {})
        self.assertEqual(skipped, [])
        self.assertEqual(len(written), 2)
        self.assertEqual(int.from_bytes(component[0x40:0x44], "big"),
                         core.COMPONENT1_BASE + menu.C1_ALLOC_START)
        self.assertEqual(component[menu.C1_ALLOC_START:menu.C1_ALLOC_START + 4], b"ABC\0")
        self.assertEqual(int.from_bytes(component[0x44:0x48], "big"),
                         core.COMPONENT1_BASE + menu.EMPTY_STRING_OFFSET)

    def test_pointer_overrides_loaded_separately_with_source(self):
        overrides = menu.load_pointer_overrides(WORDS, self.catalog)
        self.assertIn(0x29d74, overrides)
        self.assertEqual(overrides[0x29d74]["zh"], "Chinese")
        self.assertIn(0x4cd98, overrides)
        for ptr_off, entry in overrides.items():
            self.assertTrue(entry["source"], f"0x{ptr_off:x} 缺少 source 说明")
        shared = menu.collect_shared_targets(self.catalog, self.translations)
        self.assertIn(0x1c1d0, shared)
        self.assertIn(0x3a66c, shared)


class WordlistFileTests(unittest.TestCase):
    def test_schema_and_string_types(self):
        data = json.loads(WORDS.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "id52-zh-menu-v2")
        self.assertIn("glossary", data)
        for key, value in data["translations"].items():
            self.assertIsInstance(key, str)
            self.assertFalse(key.startswith("@"))
            self.assertIsInstance(value, list)
            self.assertEqual(len(value), 2)
            self.assertTrue(all(isinstance(item, str) for item in value))
        for key, value in data.get("pointer_overrides", {}).items():
            self.assertIsInstance(key, str)
            self.assertFalse(key.startswith("@"))
            self.assertEqual(set(value.keys()), {"source", "jp", "zh"})
            self.assertTrue(all(isinstance(value[f], str) for f in ("source", "jp", "zh")))

    def test_translations_are_chinese_or_latin_only(self):
        data = json.loads(WORDS.read_text(encoding="utf-8"))
        for key, value in data["translations"].items():
            zh = value[1] if isinstance(value, list) else value
            self.assertFalse(has_kana(zh), f"{key} 的译文仍含假名：{zh}")

    def test_duplicate_translation_keys_are_rejected(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            words = Path(directory) / WORDS.name
            words.write_text('{"translations":{"オート":"自动","オート":"自适应"}}', encoding="utf-8")
            with self.assertRaisesRegex(menu.BuildError, "重复键"):
                menu.load_translations(words)


if __name__ == "__main__":
    unittest.main()
