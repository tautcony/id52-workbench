"""用原厂 DAT 复核文案清单、词表覆盖和原位槽位。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from _id52 import dat as core          # noqa: E402
from _id52 import catalog as cat  # noqa: E402
from _id52 import build as menu      # noqa: E402
from _id52 import preview as proto    # noqa: E402

WORDS = ROOT / "wordlists" / "zh_cn_menu.json"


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
        images, _report = core.unpack((ROOT / "52E127.dat").read_bytes())
        cls.main = images[0][1]
        cls.nor = images[3][1]
        cls.pages, cls.en_only = cat.iter_pages(cls.main)
        cls.items = cat.iter_items(cls.main)
        cls.options = cat.iter_options(cls.main, cls.items)
        cls.translations = menu.load_translations(WORDS)
        cls.targets = menu.collect_targets(
            {"pages": cls.pages, "items": cls.items, "options": cls.options},
            cls.translations)

    def test_page_table_pairs_every_japanese_triple(self):
        self.assertEqual(len(self.pages), 174)
        for page in self.pages:
            self.assertTrue(page["jp_title"], f"页面 {page['index']} 日文标题为空")
            self.assertIsNotNone(page["en_title"])
            self.assertFalse(page["icon_mismatch"])
            self.assertGreater(page["sizes"]["jp_title"], 1)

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
            needed.add(page["jp_title"])
        for item in self.items:
            if item["jp"]:
                needed.add(item["jp"])
        for option in self.options:
            if option["lang"] == "jp":
                needed.add(option["text"])
        missing = sorted(text for text in needed
                         if has_kana(text) and text not in self.translations)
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
        for offset, record in self.targets.items():
            need = predicted_bytes(record["zh"]) + 1
            if need > record["size"]:
                overflow.append((record["zh"], need, record["size"]))
        self.assertEqual(overflow, [])

    def test_shared_english_strings_are_not_retargeted(self):
        shared = {int(item["jp_offset"], 16) for item in self.items if item["shared_text"]}
        self.assertFalse(shared & set(self.targets))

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

    def test_only_shared_suffix_pages_are_left_unwritten(self):
        """后缀指针依赖原始字符边界，因此这两个槽位保留原文。"""
        blocked = {record["refs"][0]["jp"] for record in self.targets.values()
                   if menu.stray_owners(self.main, record)}
        self.assertEqual(sorted(blocked), ["グループリンク", "ｽｸﾘｰﾝｷｬﾌﾟﾁｬ 保存形式"])


class WordlistFileTests(unittest.TestCase):
    def test_schema_and_string_types(self):
        data = json.loads(WORDS.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], "id52-zh-menu-v1")
        self.assertIn("glossary", data)
        for key, value in data["translations"].items():
            self.assertIsInstance(key, str)
            self.assertIsInstance(value, str)

    def test_translations_are_chinese_or_latin_only(self):
        data = json.loads(WORDS.read_text(encoding="utf-8"))
        for key, value in data["translations"].items():
            self.assertFalse(has_kana(value), f"{key} 的译文仍含假名：{value}")


if __name__ == "__main__":
    unittest.main()
