"""Official full-screen menu comparison and cross-language chrome checks."""

from __future__ import annotations

import unittest

from tools.analysis.paths import FIXTURES
from tools.analysis.research import screenshots as checker

SCREENSHOT = FIXTURES / "inventory/basic-ui-001.png"
MULTIPAGE = FIXTURES / "inventory/ui-002.png"
PATCHED_C4 = FIXTURES / "zh/component4.patched.bin"
MAPPING = FIXTURES / "zh/glyphs.json"


class FirmwareStringPointerTests(unittest.TestCase):
    def test_official_time_set_source_strings_and_pointers_are_checked(self):
        c1_path = FIXTURES / "127/component1.bin"
        if not c1_path.is_file():
            self.skipTest(f"firmware source is unavailable: {c1_path}")
        if not checker.REFERENCE.is_file():
            self.skipTest(f"TIME SET source reference is unavailable: {checker.REFERENCE}")
        reference = checker.json.loads(checker.REFERENCE.read_text(encoding="utf-8"))
        source = checker.verify_time_set_source(c1_path.read_bytes(), reference)
        self.assertFalse(source["zh_is_factory_text"])
        self.assertEqual(len(source["verified"]), 5)
        self.assertEqual([row["key"] for row in source["verified"]], [
            "title", "time_set.date_time", "time_set.gps_time_correct",
            "time_set.utc_offset", "time_set.auto_power_off",
        ])
        self.assertEqual(source["verified"][0]["en_offset"], "0x550fc")
        self.assertEqual(source["verified"][0]["jp_offset"], "0x5510f")

    def test_time_set_rejects_wrong_text_and_inconsistent_secondary_pointer(self):
        reference = checker.json.loads(checker.REFERENCE.read_text(encoding="utf-8"))
        rom = (FIXTURES / "127/component1.bin").read_bytes()
        for word in (0x275D4, 0x275E4, 0x2FBCC):
            with self.subTest(word=word), self.assertRaises(AssertionError):
                corrupt = bytearray(rom)
                corrupt[word:word + 4] = rom[0x2EBDC:0x2EBDC + 4]
                checker.verify_time_set_source(bytes(corrupt), reference)


@unittest.skipUnless(SCREENSHOT.is_file(),
                     "official TIME SET screenshot missing; full-screen comparison unverified")
class OfficialMenuScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for path in (SCREENSHOT, checker.REFERENCE,
                     FIXTURES / "127/component1.bin", FIXTURES / "127/component4.bin",
                     PATCHED_C4, MAPPING,
                     MULTIPAGE):
            if not path.is_file():
                raise FileNotFoundError(f"required independent screen fixture missing: {path}")
        cls.report = checker.check_menu_screen(
            SCREENSHOT, components=FIXTURES / "127", patched=PATCHED_C4,
            mapping_path=MAPPING, multipage=MULTIPAGE,
        )

    def test_full_screen_reports_raw_difference_and_independently_verified_pdf_export_match(self):
        self.assertEqual(self.report["validation"]["status"], "pass",
                         self.report["validation"]["errors"])
        comparison = self.report["time_set_full_screen"]
        regions = comparison["regions"]
        self.assertGreater(regions["full_screen"]["different_pixels"], 0)
        self.assertEqual(regions["full_screen"]["max_channel_delta"], 7)
        self.assertGreater(regions["full_screen"]["mean_abs_channel_delta"], 0.9)
        export_model = comparison["pdf_rgb565_export_model"]
        self.assertTrue(export_model["full_screen_exact_match"])
        self.assertIn("r&248,g&252,b&248", export_model["transformation"])
        for region in export_model["regions"].values():
            self.assertEqual(region["different_pixels"], 0)
        for region in ("full_screen", "header", "page_counter", "selection",
                       "bottom_background", "arrows"):
            self.assertIn("different_pixels", regions[region], region)
            self.assertIn("exact_coverage", regions[region], region)
            self.assertIn("mean_abs_channel_delta", regions[region], region)
            self.assertIn("max_channel_delta", regions[region], region)
        self.assertGreater(regions["selection"]["reference_blue_coverage"], 0.1)
        self.assertGreater(regions["selection"]["rendered_blue_coverage"], 0.1)
        self.assertLessEqual(abs(regions["selection"]["reference_blue_coverage"] -
                                 regions["selection"]["rendered_blue_coverage"]), 0.02)
        self.assertGreater(regions["page_counter"]["reference_ink_coverage"], 0)
        self.assertGreater(regions["page_counter"]["rendered_ink_coverage"], 0)
        for index, (reference, rendered) in enumerate(zip(
                regions["arrows"]["reference_ink_coverage"],
                regions["arrows"]["rendered_ink_coverage"])):
            if index < 3:
                self.assertGreater(reference, 0)
                self.assertGreater(rendered, 0)
            self.assertLessEqual(abs(reference - rendered), 0.02)

    def test_display_english_japanese_chinese_share_nontext_pixels(self):
        comparison = self.report["display_nontext_cross_language"]
        self.assertEqual(comparison["languages"], ["en", "jp", "zh"])
        self.assertTrue(comparison["same_stock_resource_references"])
        self.assertEqual(set(comparison["comparisons"]), {"en_vs_jp", "en_vs_zh"})
        for result in comparison["comparisons"].values():
            self.assertGreater(result["nontext_pixels"], 0)
            self.assertEqual(result["different_pixels"], 0)
            self.assertEqual(result["exact_coverage"], 1.0)

    def test_real_c1_c4_resources_drive_the_stock_ui_layers(self):
        resources = self.report["time_set_full_screen"]["stock_resource_references"]
        layers = resources["verified_layers"]
        self.assertTrue(layers)
        roles = {int(item["role"], 0) for item in layers}
        self.assertTrue({0x0B, 0x0C, 0x10, 0x12}.issubset(roles))
        for item in layers:
            self.assertGreater(item["image_id"], 0)
            self.assertGreater(int(item["bitmap_offset"], 0), 0)
            self.assertGreater(item["size_px"][0], 0)
            self.assertGreater(item["size_px"][1], 0)
        self.assertEqual(resources["c1_color"]["source"], "C1 palette")


@unittest.skipUnless(MULTIPAGE.is_file(),
                     "official SET (2/3) screenshot missing; scrollbar/chrome comparison unverified")
class OfficialScrollbarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not MULTIPAGE.is_file():
            raise FileNotFoundError(MULTIPAGE)
        cls.comparison = checker.check_scrollbar_screen(MULTIPAGE, FIXTURES / "127")

    def test_set_two_of_three_scrollbar_matches_official_right_rail(self):
        comparison = self.comparison
        self.assertEqual(comparison["scroll_state"], [2, 3])
        self.assertEqual(comparison["layout"]["bounds_inclusive"], [310, 40, 318, 278])
        self.assertGreaterEqual(comparison["regions"]["rail"]["coverage_within_1_rgb"], 0.99)
        regions = comparison["regions"]
        self.assertIn("track", regions)
        self.assertIn("thumb", regions)
        self.assertIn("top_cap", regions)
        self.assertIn("bottom_cap", regions)
        self.assertTrue(comparison["stock_cap_references"])
        self.assertEqual({int(item["role"], 0) for item in comparison["stock_cap_references"]},
                         {0x0E, 0x0F})
        for name in ("top_cap", "track", "thumb", "bottom_cap"):
            self.assertGreaterEqual(regions[name]["coverage_within_1_rgb"], 0.99, name)

    def test_set_two_of_three_shared_chrome_matches_exactly(self):
        comparison = checker.check_multipage_shared_chrome(MULTIPAGE, FIXTURES / "127")
        self.assertEqual(comparison["page_counter"], "2/3")
        self.assertEqual(comparison["selected_row_index_0_based"], 0)
        for name, metrics in comparison["regions"].items():
            self.assertEqual(metrics["different_pixels"], 0, name)
            self.assertEqual(metrics["exact_coverage"], 1.0, name)
        self.assertEqual(len(comparison["arrows"]), 6)
        self.assertEqual([row["role"] for row in comparison["arrows"]],
                         ["0x0c", "0x0b", "0x0b", "0x0b", "0x0b", "0x0b"])
        for arrow in comparison["arrows"]:
            self.assertEqual(arrow["different_pixels"], 0, arrow["row_index"])
            self.assertEqual(arrow["exact_coverage"], 1.0, arrow["row_index"])


if __name__ == "__main__":
    unittest.main()
