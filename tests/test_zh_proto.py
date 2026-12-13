"""ID-52 简体中文单页原型的离线测试。全部不依赖网络，不修改原厂固件。

固件相关用例在 build/127 缺失时自动跳过。
"""

from __future__ import annotations

import json
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import id52_dat as core                    # noqa: E402
import id52_zh_proto as zh                 # noqa: E402

COMPONENTS = ROOT / "build" / "127"
SPEC = ROOT / "wordlists" / "zh_cn_display.json"
PATCHED = ROOT / "build" / "zh" / "component4.patched.bin"
MAPPING = ROOT / "build" / "zh" / "glyphs.json"
PATCH_C1 = ROOT / "build" / "zh" / "component1.patched.bin"
PATCH_META = ROOT / "build" / "zh" / "patch.json"
HAVE_FIRMWARE = (COMPONENTS / "component1.bin").exists()


class DecoderModelTests(unittest.TestCase):
    """对应 Ghidra 0xffe98051 / 0xfff10f3a 的实测语义。"""

    def test_lead_byte_boundaries(self):
        for byte in (0x81, 0x9F, 0xE0, 0xEF):
            self.assertTrue(zh.is_lead_byte(byte), hex(byte))
        for byte in (0x00, 0x40, 0x7F, 0x80, 0xA0, 0xDF, 0xF0, 0xFF):
            self.assertFalse(zh.is_lead_byte(byte), hex(byte))

    def test_double_byte_is_unvalidated_passthrough(self):
        # 0xE0FD 的尾字节不是合法 SJIS 值，固件仍原样拼成 0xE0FD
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
    def test_spec_rows_are_resolved_against_firmware(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/127")
        c1, _ = core.load_components(COMPONENTS)
        page = zh.resolve_spec(zh.load_spec(SPEC), c1)
        self.assertEqual(page["title"]["en_bytes"], b"DISPLAY")
        self.assertEqual(page["title"]["jp_text"], "ディスプレイ設定")
        self.assertEqual([r["en_text"] for r in page["rows"][:5]],
                         ["Backlight", "Background Color", "Contrast",
                          "Display Language", "System Language"])
        # 中文词表（含标题）覆盖要求的三个字
        text = "".join(r["zh"] for r in zh.page_items(page))
        for char in ("设", "显", "频"):
            self.assertIn(char, text)


class MeasurementTests(unittest.TestCase):
    def test_missing_glyph_contributes_zero_width(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/127")
        c1, c4 = core.load_components(COMPONENTS)
        font = core.read_fonts(c1, c4)[3]
        # 0xE0FD 在 1.27 原厂固件里没有描述符
        run = zh.run_text(bytes.fromhex("e0fd"), font, c4)
        self.assertEqual(run["advance_px"], 0)
        self.assertEqual(len(run["events"]), 1)
        self.assertFalse(run["events"][0]["has_glyph"])

    def test_space_advances_without_bitmap(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/127")
        c1, c4 = core.load_components(COMPONENTS)
        font = core.read_fonts(c1, c4)[3]
        run = zh.run_text(b" ", font, c4)
        self.assertEqual(run["events"][0]["width_px"], 5)
        self.assertFalse(run["events"][0]["has_glyph"])


class EncodingTests(unittest.TestCase):
    def test_mapping_roundtrip(self):
        mapping = {"设": 0xE102, "显": 0xE0FE, "频": 0xE104}
        buffer, missing = zh.encode_zh("设显频", mapping)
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
        buffer, dropped = zh.encode_stock("对比度")
        self.assertEqual(buffer, "比度".encode("shift_jis"))
        self.assertEqual(dropped, ["对"])


class CanvasTests(unittest.TestCase):
    def test_png_header_matches_requested_size(self):
        canvas = zh.Canvas(zh.PAGE_W, zh.PAGE_H, "#ffffff")
        image = canvas.png()
        self.assertTrue(image.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(struct.unpack_from(">II", image, 16), (zh.PAGE_W, zh.PAGE_H))

    def test_documented_text_budget(self):
        # ui04-localization.md：36 px 图标 + 12 px chevron + 左右 16 px 边距 -> 240 px
        self.assertEqual(zh.TEXT_BUDGET, 240)
        self.assertEqual(zh.TEXT_X, 52)


class SlotTests(unittest.TestCase):
    def test_free_slots_avoid_nul_and_restricted_trails(self):
        if not HAVE_FIRMWARE:
            self.skipTest("缺少 build/127")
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
    """需要先运行 tools/id52_zh_proto.py inject。"""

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
                width, top, bottom, height, pointer = desc
                self.assertGreater(width, 0)
                self.assertGreater(height, 0)
                self.assertEqual(top + height + bottom, font["line_height"])
                self.assertNotEqual(pointer, 0)

    def test_bitmap_stays_inside_the_image(self):
        fonts = core.read_fonts(self.c1, self.patched)
        for char, code in self.mapping.items():
            for index in (3, 4):
                font = fonts[index]
                width, _, _, height, pointer = zh.descriptor(font, self.patched, code)
                size = ((width * 4 + 7) // 8) * height
                self.assertLessEqual(pointer - zh.RESOURCE_BASE + size, len(self.patched))

    def test_stock_glyphs_are_untouched(self):
        font = core.read_fonts(self.c1, self.c4)[3]
        for char in "日設背光周波数":
            code = core.encode_sjis(char)
            entry = core.glyph_of(font, self.c4, code)
            self.assertFalse(entry["empty"], char)
            size = ((entry["advance"] * 4 + 7) // 8) * entry["height"]
            start = entry["offset"]
            self.assertEqual(self.c4[start:start + size], self.patched[start:start + size],
                             f"{char} 的原厂点阵被改写")

    def test_real_menu_slots_encode_every_chinese_character_through_mapping(self):
        if not PATCH_C1.exists() or not PATCH_META.exists():
            self.skipTest("缺少补丁菜单槽位")
        c1 = PATCH_C1.read_bytes()
        entries = json.loads(PATCH_META.read_text(encoding="utf-8"))["entries"]
        for item in entries:
            if item.get("synthetic"):
                continue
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
        codes = [self.mapping[c] for c in "设显频"]
        first, _ = zh.render_page(self.c1, self.patched, fonts, 4, 3, codes, [("设显频", codes)])
        second, _ = zh.render_page(self.c1, self.patched, fonts, 4, 3, codes, [("设显频", codes)])
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
