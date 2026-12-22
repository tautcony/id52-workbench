import ast
import json
import sys
import unittest
from pathlib import Path

from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from _id52 import dat as core
from _id52 import preview as zh
from analysis.research import pcode as p1_render


class P1RenderInputTests(unittest.TestCase):
    @unittest.skipUnless((FIXTURES / "zh/component1.patched.bin").exists()
                         and (FIXTURES / "zh/component4.patched.bin").exists()
                         and (FIXTURES / "zh/patch.json").exists(),
                         "P1 patched firmware fixtures are required")
    def test_specs_come_from_patched_slots_and_real_descriptors(self):
        p1 = FIXTURES / "p1_render"
        slots = json.loads((FIXTURES / "zh/patch.json").read_text())["entries"]
        c1 = (FIXTURES / "zh/component1.patched.bin").read_bytes()
        self.assertTrue(slots)
        self.assertFalse(any("synthetic" in item for item in slots))
        actual = slots
        for item in actual:
            start = item["slot_offset"]
            self.assertEqual(item["after_hex"], c1[start:start + item["slot_size"]].hex())
        specs = (p1 / "spec.txt").read_text().strip().split(";")
        self.assertTrue(specs)
        self.assertEqual(p1_render.prepare.__defaults__, (zh.DEFAULT_MENU_FONT,))
        self.assertEqual((zh.TITLE_FONT, zh.ROW_FONT), (0, 0))
        c4 = (FIXTURES / "zh/component4.patched.bin").read_bytes()
        fonts = core.read_fonts(c1, c4)
        entries = [item for item in slots if item["key"] != "set.display.item"]
        entries.sort(key=lambda item: (item["key"] != "title", item["slot_offset"]))
        expected_specs = []
        row_index = 0
        row_origins = []
        for item in entries:
            is_title = item["key"] == "title"
            font = fonts[zh.TITLE_FONT if is_title else zh.ROW_FONT]
            raw = c1[item["slot_offset"]:item["slot_offset"] + item["slot_size"]].split(b"\0", 1)[0]
            origin_x = zh.TITLE_X if is_title else zh.ROW_PARENT_X + zh.ROW_LOCAL_X
            if is_title:
                x, y = zh.TITLE_X, zh.TITLE_Y
                bottom, budget = zh.HEADER_H, zh.PAGE_W - 24
                ramp = 0x0A
            else:
                parent_y = zh.ROW_TOP + row_index * zh.ROW_PITCH
                _, y, budget, row_height = zh.row_text_rect(
                    c1, zh.ROW_PARENT_X, parent_y)
                x = origin_x
                bottom = y + row_height
                ramp = 0x0C if row_index == 0 else 0x0A
                row_origins.append((x, y))
            cursor = x
            index = 0
            while index < len(raw):
                code, used = zh.decode_next(raw, index)
                self.assertIsNotNone(code)
                assert code is not None
                self.assertGreater(used, 0)
                glyph = core.glyph_of(font, c4, code)
                self.assertIsNotNone(glyph)
                assert glyph is not None
                advance = glyph["advance"]
                if not glyph["empty"]:
                    width = max(0, min(advance, budget - (cursor - origin_x)))
                    height = max(0, min(glyph["height"], bottom - y - glyph["top"]))
                    if width and height:
                        expected_specs.append((glyph["offset"], width, height,
                                               (advance + 1) // 2,
                                               y + glyph["top"], cursor, ramp))
                cursor += advance
                index += used
            if not is_title:
                row_index += 1
        actual_specs = [tuple(map(int, spec.split(","))) for spec in specs]
        self.assertEqual(actual_specs, expected_specs)
        self.assertTrue(actual_specs)
        self.assertEqual(row_origins,
                         [(5, 42 + i * 40) for i in range(len(entries) - 1)])
        title_raw = c1[entries[0]["slot_offset"]:
                       entries[0]["slot_offset"] + entries[0]["slot_size"]].split(b"\0", 1)[0]
        first_title_code, _ = zh.decode_next(title_raw, 0)
        assert first_title_code is not None
        first_title_glyph = core.glyph_of(fonts[zh.TITLE_FONT], c4, first_title_code)
        self.assertIsNotNone(first_title_glyph)
        assert first_title_glyph is not None
        self.assertEqual(next(spec[4] for spec in actual_specs
                              if spec[0] == first_title_glyph["offset"]),
                         zh.TITLE_Y + first_title_glyph["top"])
        for spec in specs:
            off, width, height, stride, top, x, ramp = map(int, spec.split(","))
            self.assertGreaterEqual(off, 0)
            self.assertGreater(width, 0)
            self.assertGreater(height, 0)
            self.assertEqual((width + 1) // 2, stride)
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(top, 0)
            self.assertLessEqual(x + width, p1_render.FB_WIDTH)
            self.assertIn(ramp, (0x0A, 0x0C))

    def test_all_p1_measurement_paths_default_to_font_zero(self):
        self.assertEqual(zh.DEFAULT_MENU_FONT, 0)
        self.assertEqual(p1_render.prepare.__defaults__, (0,))

        def option_default(function_name, option):
            tree = ast.parse(Path(p1_render.__file__).read_text(encoding="utf-8"))
            function = next(node for node in tree.body
                            if isinstance(node, ast.FunctionDef) and node.name == function_name)
            matches = []
            for node in ast.walk(function):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr != "add_argument" or not node.args:
                    continue
                if isinstance(node.args[0], ast.Constant) and node.args[0].value == option:
                    defaults = [kw.value for kw in node.keywords if kw.arg == "default"]
                    if defaults:
                        matches.append(ast.literal_eval(defaults[0]))
            self.assertEqual(len(matches), 1, f"{function_name} {option}")
            return matches[0]

        self.assertEqual(option_default("loop_main", "--font"), 0)
        self.assertEqual(option_default("measure_main", "--row-font"), 0)
        self.assertEqual(option_default("render_main", "--row-font"), 0)

    @unittest.skipUnless((FIXTURES / "zh/component1.patched.bin").exists()
                         and (FIXTURES / "zh/component4.patched.bin").exists()
                         and (FIXTURES / "p1_render/text.bin").exists(),
                         "P1 rendered firmware fixture is required")
    def test_full_frame_pixel_match_and_one_pixel_negative(self):
        c1 = (FIXTURES / "zh/component1.patched.bin").read_bytes()
        c4 = (FIXTURES / "zh/component4.patched.bin").read_bytes()
        frame = bytearray((FIXTURES / "p1_render/text.bin").read_bytes())
        self.assertGreater(p1_render.verify_frame(frame, c1, c4, glyph_dir=FIXTURES / "p1_render"), 0)
        ink_byte = next(i for i in range(0, len(frame), 2) if frame[i:i + 2] != b"\0\0")
        frame[ink_byte] ^= 1
        with self.assertRaisesRegex(AssertionError, "frame mismatch"):
            p1_render.verify_frame(bytes(frame), c1, c4, glyph_dir=FIXTURES / "p1_render")


if __name__ == "__main__":
    unittest.main()
