"""复核 Display 首屏的字符解码、字库与原位写回。"""

from __future__ import annotations

import json
import struct
import sys
import unittest
from pathlib import Path

from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from _id52 import dat as core  # noqa: E402
from _id52 import preview as zh  # noqa: E402

COMPONENTS = FIXTURES / "127"
SPEC = ROOT / "wordlists" / "zh_cn_display.json"
PATCHED = FIXTURES / "zh" / "component4.patched.bin"
MAPPING = FIXTURES / "zh" / "glyphs.json"
PATCH_C1 = FIXTURES / "zh" / "component1.patched.bin"
PATCH_META = FIXTURES / "zh" / "patch.json"
HAVE_FIRMWARE = (COMPONENTS / "component1.bin").exists()


class DecoderModelTests(unittest.TestCase):
    """对应固件 0xffe98051 / 0xfff10f3a 的实测语义。"""

    def test_lead_byte_boundaries(self):
        for byte in (0x81, 0x9F, 0xE0, 0xEF):
            self.assertTrue(zh.is_lead_byte(byte), hex(byte))
        for byte in (0x00, 0x40, 0x7F, 0x80, 0xA0, 0xDF, 0xF0, 0xFF):
            self.assertFalse(zh.is_lead_byte(byte), hex(byte))

    def test_double_byte_is_unvalidated_passthrough(self):
        # 固件的直通模式保留 0xE0FD 的两个字节。
        self.assertEqual(zh.decode_next(bytes.fromhex("e0fd"), 0), (0xE0FD, 2))
        self.assertEqual(zh.decode_next(bytes.fromhex("8440"), 0), (0x8440, 2))

    def test_mode_zero_collapses_double_byte(self):
        self.assertEqual(zh.decode_next(bytes.fromhex("8440"), 0, mode=0), (0x81AC, 2))

    def test_trailing_lead_consumes_nothing(self):
        self.assertEqual(zh.decode_next(bytes.fromhex("e0"), 0), (None, 0))

    def test_single_byte_remap_only_in_mode_zero(self):
        self.assertEqual(zh.decode_next(b"A", 0, mode=1), (0x41, 1))
        self.assertEqual(zh.decode_next(bytes([0xA1]), 0, mode=1), (0xA1, 1))
        self.assertEqual(zh.decode_next(bytes([0xA1]), 0, mode=0), (0x5F, 1))
        self.assertEqual(zh.decode_next(bytes([0x5C]), 0, mode=0), (0xA0, 1))


class SpecTests(unittest.TestCase):
    EXPECTED_ROWS = [
        ("0x57a79", "Backlight", "バックライト", "0x2dfa4"),
        ("0x57a90", "Backlight Timer", "バックライトタイマー", "0x2dfe8"),
        ("0x57ab5", "Brightness", "明るさ", "0x2e02c"),
        ("0x57ac7", "Dim Screen", "ディマー", "0x2e070"),
        ("0x57adb", "Dim Timer", "ディマータイマー", "0x2e0b4"),
        ("0x57af6", "Brightness (Dim)", "明るさ (ディマー)", "0x2e0f8"),
    ]

    def test_spec_rows_are_resolved_against_firmware(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/tests/fixtures/127")
        c1, _ = core.load_components(COMPONENTS)
        page = zh.resolve_spec(zh.load_spec(SPEC), c1)
        self.assertEqual(page["title"]["en_bytes"], b"DISPLAY")
        self.assertEqual(page["title"]["jp_text"], "ディスプレイ設定")
        self.assertFalse(any("synthetic" in entry for entry in zh.page_items(page)))
        rows = page["rows"]
        self.assertEqual([(f"0x{r['en_offset']:x}", r["en_text"], r["jp_text"],
                           f"0x{r['jp_ptr_word']:x}") for r in rows], self.EXPECTED_ROWS)
        # 用原厂文件偏移作为顺序与原文的复核基准。
        c1, _ = core.load_components(COMPONENTS)
        spec = zh.load_spec(SPEC)
        for row, (offset, english, japanese, pointer_word) in zip(spec["rows"], self.EXPECTED_ROWS):
            source = int(offset, 0)
            end = c1.index(b"\0", source)
            self.assertEqual(c1[source:end].decode("ascii"), english)
            jp_start = end + 1
            jp_end = c1.index(b"\0", jp_start)
            self.assertEqual(c1[jp_start:jp_end].decode("cp932"), japanese)
            self.assertEqual(row["firmware_file_offset"], offset)
            self.assertEqual(row["jp_ptr_word"], int(pointer_word, 0))
            self.assertEqual(struct.unpack_from(">I", c1, int(pointer_word, 0))[0] - zh.BASE,
                             jp_start)
        glyph_mapping = FIXTURES / "zh/glyphs.json"
        if not glyph_mapping.exists():
            self.skipTest("缺少注入映射，无法验证汉字码位的一一映射")
        mapping = json.loads(glyph_mapping.read_text(encoding="utf-8"))["mapping"]
        text = "".join(item["zh"] for item in zh.page_items(page))
        required = {char for char in text if zh.is_hanzi(char)}
        self.assertTrue(required.issubset(mapping))
        codes = [int(mapping[ch], 0) for ch in required]
        self.assertEqual(len(codes), len(set(codes)))


class MeasurementTests(unittest.TestCase):
    def test_missing_glyph_contributes_zero_width(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/tests/fixtures/127")
        c1, c4 = core.load_components(COMPONENTS)
        font = core.read_fonts(c1, c4)[3]
        # 0xE0FD 在 1.27 原厂固件里没有描述符
        run = zh.run_text(bytes.fromhex("e0fd"), font, c4)
        self.assertEqual(run["advance_px"], 0)
        self.assertEqual(len(run["events"]), 1)
        self.assertFalse(run["events"][0]["has_glyph"])

    def test_space_advances_without_bitmap(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/tests/fixtures/127")
        c1, c4 = core.load_components(COMPONENTS)
        font = core.read_fonts(c1, c4)[3]
        run = zh.run_text(b" ", font, c4)
        self.assertEqual(run["events"][0]["width_px"], 5)
        self.assertFalse(run["events"][0]["has_glyph"])


class EncodingTests(unittest.TestCase):
    def test_mapping_roundtrip(self):
        mapping = {"背": 0xE102, "光": 0xE0FE, "定": 0xE104}
        buffer, missing = zh.encode_zh("背光定", mapping)
        self.assertEqual(missing, [])
        self.assertEqual(buffer, bytes.fromhex("e102e0fee104"))
        codes, index = [], 0
        while index < len(buffer):
            code, used = zh.decode_next(buffer, index)
            codes.append(code)
            index += used
        self.assertEqual(codes, [0xE102, 0xE0FE, 0xE104])

    def test_unencodable_characters_are_reported(self):
        buffer, missing = zh.encode_zh("设A", {})
        self.assertEqual(buffer, b"A")
        self.assertEqual(missing, ["设"])

    def test_native_hanzi_cannot_fall_back_to_japanese_glyphs(self):
        self.assertEqual(zh.encode_zh("背光 145.5 MHz", {}), (b" 145.5 MHz", ["背", "光"]))

    def test_stock_encoder_drops_simplified_characters(self):
        buffer, dropped = zh.encode_stock("显示设置")
        self.assertEqual(buffer, bytes.fromhex("8ea69275"))
        self.assertEqual(dropped, ["显", "设"])


class CanvasTests(unittest.TestCase):
    def test_png_header_matches_requested_size(self):
        canvas = zh.Canvas(zh.PAGE_W, zh.PAGE_H, "#ffffff")
        image = canvas.png()
        self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(struct.unpack_from(">II", image, 16), (zh.PAGE_W, zh.PAGE_H))

    def test_row_text_rect_helper_applies_parent_origin_to_factory_local_rect(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/tests/fixtures/127")
        c1, _ = core.load_components(COMPONENTS)
        self.assertEqual(zh.row_text_rect_local(c1), (4, 2, 296, 34))
        self.assertEqual(zh.row_text_rect(c1, 13, 29), (17, 31, 296, 34))
        self.assertEqual(zh.DEFAULT_MENU_FONT, 0)
        self.assertEqual((zh.TITLE_FONT, zh.ROW_FONT), (0, 0))
        self.assertEqual((zh.TITLE_X, zh.TITLE_Y), (5, 3))
        self.assertEqual((zh.ROW_PARENT_X, zh.ROW_TOP, zh.ROW_PITCH), (1, 40, 40))
        self.assertEqual(zh.row_text_rect(c1, zh.ROW_PARENT_X, zh.ROW_TOP)[:2], (5, 42))

    def test_row_text_rect_and_stock_palette_match_firmware_bytes(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/tests/fixtures/127")
        c1, _ = core.load_components(COMPONENTS)
        rect = struct.unpack_from(">4h", c1, 0x159A8 + 0x579 * 8)
        self.assertEqual(rect, (4, 2, 299, 35))
        self.assertEqual(rect[2] - rect[0] + 1, 296)
        self.assertEqual(zh.row_text_rect_local(c1), (4, 2, 296, 34))
        expected = {
            0x03: "0000 0841 10a2 2104 2965 31a6 4208 4a69 5acb 630c 6b6d 7bcf 8430 8c71 9cd3 a534",
            0x0A: "0000 1082 2104 3186 4228 52aa 632c 73ae 8c51 9cd3 ad55 bdd7 ce79 defb ef7d ffff",
            0x0C: "ffff efbf df5f cefe bebe ae5d 9dfd 8dbd 7d5c 6cfc 5cbb 4c5b 3bfa 2bba 1b5a 0af9",
        }
        for ramp, words in expected.items():
            raw = struct.unpack_from(">16H", c1, 0x41790 + 0x6A + ramp * 32)
            self.assertEqual(raw, tuple(int(word, 16) for word in words.split()))
            self.assertEqual(zh.stock_palette(c1, ramp),
                             [zh.rgb565_to_rgb888(value) for value in raw])


class SlotTests(unittest.TestCase):
    def test_free_slots_avoid_nul_and_restricted_trails(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/tests/fixtures/127")
        c1, c4 = core.load_components(COMPONENTS)
        font = core.read_fonts(c1, c4)[3]
        slots = zh.free_slots(font, c4, limit=8)
        self.assertGreater(len(slots), 0)
        for slot in slots:
            trail = slot & 0xFF
            self.assertNotIn(trail, (0x00, 0x0A, 0x0D, 0xFF))
            self.assertFalse(0x40 <= trail <= 0xFC)
            self.assertTrue(zh.is_lead_byte(slot >> 8))


@unittest.skipUnless(PATCHED.exists() and MAPPING.exists(), "缺少注入产物")
class InjectionTests(unittest.TestCase):
    """需要先运行 python -m tools.analysis.prepare_fixtures。"""

    @classmethod
    def setUpClass(cls):
        cls.c1, cls.c4 = core.load_components(COMPONENTS)
        cls.patched = PATCHED.read_bytes()
        cls.mapping = {c: int(v, 0) for c, v in
                       json.loads(MAPPING.read_text(encoding="utf-8"))["mapping"].items()}

    def test_component_size_is_unchanged(self):
        self.assertEqual(len(self.patched), len(self.c4))

    def test_descriptors_are_geometrically_valid(self):
        fonts = core.read_fonts(self.c1, self.patched)
        for char, code in self.mapping.items():
            for index in (3, 4):
                font = fonts[index]
                desc = zh.descriptor(font, self.patched, code)
                self.assertIsNotNone(desc, f"{char} f{index}")
                assert desc is not None
                width, top, bottom, height, pointer = desc
                self.assertGreater(width, 0)
                self.assertGreater(height, 0)
                self.assertEqual(top + height + bottom, font["line_height"])
                self.assertNotEqual(pointer, 0)

    def test_bitmap_stays_inside_the_image(self):
        fonts = core.read_fonts(self.c1, self.patched)
        for _char, code in self.mapping.items():
            for index in (3, 4):
                font = fonts[index]
                desc = zh.descriptor(font, self.patched, code)
                assert desc is not None
                width, _, _, height, pointer = desc
                size = ((width * 4 + 7) // 8) * height
                self.assertLessEqual(pointer - zh.RESOURCE_BASE + size, len(self.patched))

    def test_stock_glyphs_are_untouched(self):
        stock_fonts = core.read_fonts(self.c1, self.c4)
        patched_fonts = core.read_fonts(self.c1, self.patched)[3]
        font = stock_fonts[3]
        for char in "日設背光周波数BacklightTimerBrightnessDimScreen() ":
            code = core.encode_sjis(char)
            if code is None:
                continue
            entry = core.glyph_of(font, self.c4, code)
            self.assertIsNotNone(entry, char)
            assert entry is not None
            self.assertEqual(core.glyph_of(patched_fonts, self.patched, code), entry,
                             f"{char} 的原厂描述符被改写")
            if entry["empty"]:
                self.assertEqual(char, " ", f"意外空白原厂字形：{char}")
                self.assertEqual(entry["advance"], 5, char)
                continue
            size = ((entry["advance"] * 4 + 7) // 8) * entry["height"]
            start = entry["offset"]
            self.assertEqual(self.c4[start:start + size], self.patched[start:start + size],
                             f"{char} 的原厂点阵被改写")

    def test_real_menu_slots_encode_every_chinese_character_through_mapping(self):
        if not PATCH_C1.exists() or not PATCH_META.exists():
            self.skipTest("缺少改写后的菜单槽位")
        c1 = PATCH_C1.read_bytes()
        entries = json.loads(PATCH_META.read_text(encoding="utf-8"))["entries"]
        self.assertFalse(any("synthetic" in item for item in entries))
        for item in entries:
            text = item.get("zh", "")
            start, size = item["slot_offset"], item["slot_size"]
            slot = c1[start:start + size]
            self.assertEqual(slot[-1:], b"\0")
            encoded, missing = zh.encode_zh(text, self.mapping)
            self.assertEqual(missing, [], text)
            self.assertEqual(slot, encoded.ljust(size, b"\0"), text)
            self.assertEqual(encoded, b"".join(
                self.mapping[ch].to_bytes(2, "big") if zh.is_hanzi(ch) else ch.encode("ascii")
                for ch in text), text)

    def test_english_measurement_is_identical(self):
        stock = core.read_fonts(self.c1, self.c4)[3]
        after = core.read_fonts(self.c1, self.patched)[3]
        for text in ("Backlight", "Background Color", "Display Language"):
            buffer = text.encode("shift_jis")
            self.assertEqual(zh.run_text(buffer, stock, self.c4)["advance_px"],
                             zh.run_text(buffer, after, self.patched)["advance_px"])

    def test_render_is_deterministic(self):
        fonts = core.read_fonts(self.c1, self.patched)
        page = zh.resolve_spec(zh.load_spec(SPEC), self.c1)

        def codes(text):
            encoded, missing = zh.encode_zh(text, self.mapping)
            self.assertEqual(missing, [], text)
            values, index = [], 0
            while index < len(encoded):
                value, used = zh.decode_next(encoded, index)
                self.assertIsNotNone(value)
                self.assertGreater(used, 0)
                values.append(value)
                index += used
            return values

        title_codes = codes(page["title"]["zh"])
        rows = [(entry["zh"], codes(entry["zh"])) for entry in page["rows"]]
        first, layout = zh.render_page(self.c1, self.patched, fonts,
                                       zh.TITLE_FONT, zh.ROW_FONT,
                                       title_codes, rows)
        second, second_layout = zh.render_page(self.c1, self.patched, fonts,
                                               zh.TITLE_FONT, zh.ROW_FONT,
                                               title_codes, rows)
        self.assertEqual(first, second)
        self.assertEqual(layout, second_layout)
        coordinates = layout["coordinates"]
        self.assertEqual(coordinates["title_font"], 0)
        self.assertEqual(coordinates["title_origin_px"], [5, 3])
        self.assertEqual(coordinates["row_font"], 0)
        self.assertEqual([row["text_origin_px"] for row in layout["rows"]],
                         [[5, 42 + index * 40] for index in range(len(rows))])


if __name__ == "__main__":
    unittest.main()
