"""Font 0 (gray2) extension checks for the ID-52 Chinese glyph prototype."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path

from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from _id52 import dat as core  # noqa: E402
from _id52 import preview as zh  # noqa: E402

COMPONENTS = FIXTURES / "127"
OLD_MAP = FIXTURES / "zh" / "glyphs.json"
FONT = ROOT / "assets" / "fonts" / "NotoSansSC-Regular.otf"
HAVE_INPUTS = (COMPONENTS / "component1.bin").exists() and OLD_MAP.exists()
HAVE_PILLOW = importlib.util.find_spec("PIL") is not None


@unittest.skipUnless(HAVE_INPUTS and HAVE_PILLOW,
                     "requires build/tests/fixtures/127, build/tests/fixtures/zh mapping, and Pillow")
class Font0InjectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c1, cls.c4 = core.load_components(COMPONENTS)
        cls.fonts = core.read_fonts(cls.c1, cls.c4)
        cls.old_mapping = {char: int(code, 0) for char, code in
                           json.loads(OLD_MAP.read_text(encoding="utf-8"))["mapping"].items()}
        page = zh.load_spec(ROOT / "wordlists" / "zh_cn_display.json")
        chars = zh.wordlist_hanzi(page)
        cls.chars = chars
        cls.patched, cls.record = zh.inject(
            chars, [cls.fonts[i] for i in (0, 3, 4)], cls.c4, str(FONT),
            existing_mapping=cls.old_mapping)

    def test_unicode_map_does_not_overwrite_existing_resources(self):
        occupied = bytearray(self.c4)
        occupied[self.record["alloc_end"] - 1] = 0
        with self.assertRaisesRegex(ValueError, "Unicode"):
            zh.inject(self.chars, [self.fonts[i] for i in (0, 3, 4)], bytes(occupied), str(FONT),
                      existing_mapping=self.old_mapping)

    def test_stroke_weight_matches_stock_kanji(self):
        for index in (0, 3, 4):
            font = self.fonts[index]
            levels = 3 if index == 0 else 15
            width, _, height = zh.reference_metrics(font, self.c4)
            for char in "表示背光日":
                code = core.encode_sjis(char)
                assert code is not None
                stock = core.glyph_raster(font, self.c4, code)
                new = zh.rasterize(char, str(FONT), width, height,
                                   pixel_format=font["pixel_format"])
                def ink(rows, lv=levels):
                    return sum(lv - value for row in rows for value in row)

                self.assertAlmostEqual(ink(new["rows"]) / ink(stock), 1, delta=0.16,
                                       msg=f"font {index} {char}")

    def test_two_bit_packing_is_row_padded_and_compact(self):
        raster = zh.rasterize("设", str(FONT), 25, 24, pixel_format="gray2")
        self.assertEqual(len(raster["bitmap"]), 7 * 24)
        self.assertTrue(all(0 <= value <= 3 for row in raster["rows"] for value in row))
        for row in range(24):
            self.assertEqual(raster["bitmap"][row * 7 + 6] & 0x3F, 0x3F)
        self.assertEqual(self.record["mapping"],
                         {char: f"0x{code:04x}" for char, code in self.old_mapping.items()})
        self.assertEqual(set(self.record["mapping"]), set(self.chars))
        for char in self.chars:
            self.assertEqual(set(self.record["records"][char]), {0, 3, 4})
            slot = self.record["mapping"][char]
            self.assertEqual({entry["slot"] for entry in self.record["records"][char].values()},
                             {slot})
        self.assertEqual(len(set(self.record["mapping"].values())), len(self.record["mapping"]))
        for char, code in self.old_mapping.items():
            self.assertEqual(self.record["mapping"][char], f"0x{code:04x}")
        expected = 0
        for char in self.chars:
            for font_id in (0, 3, 4):
                item = self.record["records"][char][font_id]
                bits = 2 if font_id == 0 else 4
                size = ((item["width"] * bits + 7) // 8) * item["height"]
                self.assertEqual(item["bitmap_bytes"], size)
                expected += size
        self.assertEqual(self.record["bytes_added"], expected)
        self.assertGreater(expected, 0)

    def test_descriptors_and_bitmaps_stay_in_approved_ranges(self):
        self.assertEqual(self.record["slot_intersection_count"], 630)
        self.assertLessEqual(self.record["alloc_end"], 0xEFFFF0)
        patched_fonts = core.read_fonts(self.c1, self.patched)
        for char, code in self.old_mapping.items():
            for font_id in (0, 3, 4):
                desc = zh.descriptor(patched_fonts[font_id], self.patched, code)
                self.assertIsNotNone(desc, f"{char} font {font_id}")
                assert desc is not None
                width, top, bottom, height, pointer = desc
                self.assertEqual(top + bottom + height, patched_fonts[font_id]["line_height"])
                self.assertNotEqual(pointer, 0)
                bits = 2 if font_id == 0 else 4
                bitmap_bytes = ((width * bits + 7) // 8) * height
                start = pointer - zh.RESOURCE_BASE
                self.assertGreaterEqual(start, zh.GLYPH_ALLOC)
                self.assertLessEqual(start + bitmap_bytes, 0xEFFFF0)

    def test_each_chinese_character_uses_one_mapping_across_font_resources(self):
        page = zh.resolve_spec(zh.load_spec(ROOT / "wordlists" / "zh_cn_display.json"), self.c1)
        labels = [page["title"], page["list_item"], *page["rows"]]
        fonts = core.read_fonts(self.c1, self.patched)
        code_owners = {}
        for label in labels:
            for char in label["zh"]:
                if not zh.is_hanzi(char):
                    continue
                self.assertIn(char, self.record["mapping"], label.get("key"))
                code = int(self.record["mapping"][char], 0)
                code_owners.setdefault(code, set()).add(char)
                for font_id in (0, 3, 4):
                    original = zh.descriptor(self.fonts[font_id], self.c4, code)
                    self.assertEqual(original, (0, 0, 0, 0, 0),
                                     f"{char} 0x{code:04x} overwrites a factory descriptor in font {font_id}")
                    desc = zh.descriptor(fonts[font_id], self.patched, code)
                    self.assertIsNotNone(desc, f"{label.get('key')}: {char} font {font_id}")
                    assert desc is not None
                    width, top, bottom, height, pointer = desc
                    self.assertGreater(width, 0, f"{char} font {font_id}")
                    self.assertGreater(height, 0, f"{char} font {font_id}")
                    self.assertEqual(top + bottom + height, fonts[font_id]["line_height"])
                    self.assertNotEqual(pointer, 0, f"{char} font {font_id}")
                    glyph = core.glyph_of(fonts[font_id], self.patched, code)
                    assert glyph is not None
                    self.assertFalse(glyph["empty"], f"{label.get('key')}: {char} font {font_id}")
        self.assertTrue(code_owners)
        self.assertTrue(all(len(chars) == 1 for chars in code_owners.values()))

    def test_original_font3_and_font4_glyphs_are_unchanged(self):
        page = zh.resolve_spec(zh.load_spec(ROOT / "wordlists" / "zh_cn_display.json"), self.c1)
        labels = [page["title"], page["list_item"], *page["rows"]]
        for label in labels:
            for char in label["zh"]:
                code = core.encode_sjis(char)
                if code is None:
                    continue
                for font_id in (3, 4):
                    old = core.glyph_of(self.fonts[font_id], self.c4, code)
                    if old is None or old["empty"]:
                        continue
                    new = core.glyph_of(self.fonts[font_id], self.patched, code)
                    self.assertEqual(new, old, f"descriptor changed for {char} font {font_id}")
                    bits = 4
                    size = ((old["advance"] * bits + 7) // 8) * old["height"]
                    start = old["offset"]
                    self.assertEqual(self.patched[start:start + size], self.c4[start:start + size],
                                     f"bitmap changed for {char} font {font_id}")


if __name__ == "__main__":
    unittest.main()
