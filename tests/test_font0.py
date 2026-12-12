"""Font 0 (gray2) extension checks for the ID-52 Chinese glyph prototype."""

from __future__ import annotations

import json
import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import id52_dat as core  # noqa: E402
import id52_zh_proto as zh  # noqa: E402

COMPONENTS = ROOT / "build" / "127"
OLD_MAP = ROOT / "build" / "zh" / "glyphs.json"
FONT = ROOT / "assets" / "fonts" / "NotoSansSC-Regular.otf"
HAVE_INPUTS = (COMPONENTS / "component1.bin").exists() and OLD_MAP.exists()
HAVE_PILLOW = importlib.util.find_spec("PIL") is not None


@unittest.skipUnless(HAVE_INPUTS and HAVE_PILLOW,
                     "requires build/127, build/zh mapping, and Pillow")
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
            chars, [cls.fonts[i] for i in (3, 4, 0)], cls.c4, str(FONT),
            existing_mapping=cls.old_mapping)

    def test_two_bit_packing_is_row_padded_and_compact(self):
        raster = zh.rasterize("设", str(FONT), 25, 24, pixel_format="gray2")
        self.assertEqual(len(raster["bitmap"]), 7 * 24)
        self.assertTrue(all(0 <= value <= 3 for row in raster["rows"] for value in row))
        for row in range(24):
            self.assertEqual(raster["bitmap"][row * 7 + 6] & 0x3F, 0x3F)
        self.assertEqual(self.record["mapping"],
                         {char: f"0x{code:04x}" for char, code in self.old_mapping.items()})
        self.assertEqual(set(self.record["mapping"]), set(self.chars))
        self.assertEqual(len(set(self.record["mapping"].values())), 17)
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
                width, top, bottom, height, pointer = desc
                self.assertEqual(top + bottom + height, patched_fonts[font_id]["line_height"])
                self.assertNotEqual(pointer, 0)
                bits = 2 if font_id == 0 else 4
                bitmap_bytes = ((width * bits + 7) // 8) * height
                start = pointer - zh.RESOURCE_BASE
                self.assertGreaterEqual(start, zh.GLYPH_ALLOC)
                self.assertLessEqual(start + bitmap_bytes, 0xEFFFF0)

    def test_seven_actual_display_labels_have_glyphs_in_all_three_fonts(self):
        page = zh.resolve_spec(zh.load_spec(ROOT / "wordlists" / "zh_cn_display.json"), self.c1)
        labels = [page["title"], page["list_item"], *page["rows"][:5]]
        self.assertEqual(len(labels), 7)
        fonts = core.read_fonts(self.c1, self.patched)
        for label in labels:
            for char in label["zh"]:
                if ord(char) < 0x80:
                    continue
                code = self.old_mapping.get(char, core.encode_sjis(char))
                self.assertIsNotNone(code, f"{label.get('key')}: {char} has no firmware code")
                for font_id in (0, 3, 4):
                    glyph = core.glyph_of(fonts[font_id], self.patched, code)
                    self.assertIsNotNone(glyph, f"{label.get('key')}: {char} font {font_id}")
                    self.assertFalse(glyph["empty"], f"{label.get('key')}: {char} font {font_id}")

    def test_original_font3_and_font4_glyphs_are_unchanged(self):
        page = zh.resolve_spec(zh.load_spec(ROOT / "wordlists" / "zh_cn_display.json"), self.c1)
        labels = [page["title"], page["list_item"], *page["rows"][:5]]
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
