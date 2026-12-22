"""用原厂 DAT 复核文案清单、词表覆盖和原位槽位。"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))

from _id52 import catalog as cat  # noqa: E402
from _id52 import dat as core  # noqa: E402
from _id52 import menu_tiles
from _id52 import preview as proto  # noqa: E402

from tools.apps import zh_cn as menu  # noqa: E402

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
        cls.catalog = cat.build_catalog(cls.main, STOCK, report["input_sha256"], component4=cls.nor)
        cls.bitmap_labels = menu_tiles.translations(cls.catalog, json.loads(WORDS.read_text(encoding="utf-8")))
        cls.tiles = [cls.bitmap_labels.get(str(i)) for i in range(347, 357)]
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

    def test_physical_slots_and_language_boundaries(self):
        refs = self.catalog["text_references"]
        self.assertEqual(refs["0x55bb0"]["en"], ["0x29df8", "0x29e40"])
        self.assertNotIn("jp", refs["0x55bb0"])
        self.assertEqual(refs["0x573d7"]["jp"], ["0x2c0d8"])
        self.assertEqual(refs["0x5bd7f"]["pointer_count"], 13)
        self.assertIn("0x2a82c", {ptr for ref in refs.values() for ptr in ref.get("jp", ())})
        physical = set()
        for offset, ref in refs.items():
            slots = [ptr for lang in ("en", "jp", "candidate") for ptr in ref.get(lang, ())]
            self.assertFalse(physical.intersection(slots), offset)
            physical.update(slots)
            self.assertEqual(len(slots), len(set(slots)))
            self.assertEqual(len(slots), ref["pointer_count"])
            for ptr in slots:
                target = cat.pointer_at(self.main, int(ptr, 16))
                assert target is not None
                if target != int(offset, 16):
                    self.assertEqual(target + 1, int(offset, 16))
                    self.assertIn(self.main[target], range(1, 32))
        for entries in self.catalog["japanese_texts"].values():
            for entry in entries:
                english = refs[entry["text_offset"]].get("en", ())
                for ptr in entry.get("pointer_offsets", [entry["pointer_offset"]]):
                    self.assertNotIn(ptr, english)

    def test_dialog_review_resolves_overrides_per_use(self):
        self.assertEqual(len(self.catalog["dialogs"]), 327)
        report = {"skipped_entries": [], "written_entries": [
            {"offset": "0x5f59b", "zh": "正在写入固件。"},
            {"pointer_offset": "0x4ccb8", "offset": "0x5b9ab", "zh": ""},
            {"pointer_offset": "0x4cd98", "offset": "0x18fdcc", "zh": "要写入固件"},
        ]}
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            path = menu.write_reference_review(Path(directory), self.catalog, report)
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = {row["pointer_offset"]: row for row in csv.DictReader(stream)}
        self.assertEqual(rows["0x4ccb8"]["effective"], "")
        self.assertTrue(rows["0x4ccb0"]["context_zh"].startswith("正在写入固件。こ"))
        self.assertEqual(rows["0x4cd98"]["context_zh"], "要写入固件ますか？")
        self.assertEqual(rows["0x4cd98"]["context_jp"], "ファームウェアを書換えますか？")

    def test_reviewed_dialog_contexts_and_usb_warning(self):
        overrides = menu.collect_shared_targets(self.catalog, self.translations)
        overrides.update(menu.load_pointer_overrides(WORDS, self.catalog))
        refs = self.catalog["text_references"]

        def line(ptr, offset):
            if int(ptr, 16) in overrides:
                return overrides[int(ptr, 16)]["zh"]
            record = self.targets.get(int(offset, 16))
            return record["zh"] if record else refs[offset]["text"]

        dialogs = {}
        for dialog in self.catalog["dialogs"]:
            slots = sorted(dialog["jp"].items(), key=lambda pair: int(pair[0], 16))
            text = "".join(line(ptr, off) for ptr, off in slots[:6])
            dialogs[dialog["offset"]] = text
            self.assertFalse(has_kana(text), dialog["offset"])
            self.assertNotRegex(text, r"部分完成|修正完成|电台可能导致电台|超过[0-9]+的部分|。。")
            self.assertEqual(text.count("#"), sum(refs[off]["text"].count("#") for _, off in slots[:6]))
        self.assertIn("发送图片历史保存失败", dialogs["0x48a08"])
        self.assertIn("接收图片历史保存失败", dialogs["0x48bf8"])
        self.assertIn("部分存储数据已清除。", dialogs["0x464bc"])
        self.assertIn("超过25条的部分未能导入", dialogs["0x4b314"])
        self.assertIn("超过50条的部分未能导入", dialogs["0x4bc24"])
        self.assertTrue(dialogs["0x4cc74"].startswith("正在写入固件。此过程"))
        self.assertEqual(dialogs["0x4cd5c"], "要写入固件吗？")
        self.assertIn("电台可能无法正常开机。", dialogs["0x4c9bc"])
        warning_parts = []
        for ptr in (0x41154, 0x4113c, 0x41124):
            off = cat.pointer_at(self.main, ptr)
            assert off is not None
            warning_parts.append(line(hex(ptr), hex(off)))
        warning = "".join(warning_parts)
        self.assertEqual(warning, "处理期间请勿拔出USB线或关闭电源。")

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
                              0x5b5c0: "小时"}.items():
            self.assertEqual(self.targets[offset]["zh"], label)
        fonts = [f for f in core.read_fonts(self.main, self.nor) if f["index"] in menu.TARGET_FONTS]
        labels = [r["zh"] for r in self.targets.values()] + list(filter(None, self.tiles))
        chars = sorted({c for label in labels for c in label if proto.is_hanzi(c)})
        patched_nor, glyphs = proto.inject(chars, fonts, self.nor,
                                          str(ROOT / "assets/fonts/NotoSansSC-Regular.otf"),
                                          redraw_hanzi=True)
        mapping = {char: int(code, 16) for char, code in glyphs["mapping"].items()}
        self.assertEqual(set(mapping), set(chars))
        self.assertIn("置", glyphs["redrawn_native"])
        self.assertEqual(mapping["置"], core.encode_sjis("置"))
        for font in fonts:
            index = font["index"]
            for char, code in mapping.items():
                glyph = core.glyph_of(font, patched_nor, code)
                assert glyph is not None
                record = glyphs["records"][char][index]
                self.assertEqual(glyph["offset"], record["bitmap_offset"])
                self.assertGreater(record["ink_px"], 0)
                self.assertNotEqual(glyph, core.glyph_of(font, self.nor, code))
            width, _, height = proto.reference_metrics(font, self.nor)
            for char in "设置":
                pixels = proto.rasterize(char, str(ROOT / "assets/fonts/NotoSansSC-Regular.otf"),
                                         width, height, pixel_format=font["pixel_format"])["rows"]
                blank = 3 if font["pixel_format"] == "gray2" else 15
                while min(pixels[0]) == blank:
                    pixels.pop(0)
                while min(pixels[-1]) == blank:
                    pixels.pop()
                self.assertEqual(core.glyph_raster(font, patched_nor, mapping[char]), pixels)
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
            0x573d7: "USB/BT→遥控联动地址",
            0x58a7f: "直升机",
        }.items():
            self.assertEqual(self.targets[offset]["zh"], label)

    def test_bitmap_inventory_and_words(self):
        rows = self.catalog["bitmaps"]
        self.assertEqual([r["id"] for r in rows], list(range(842)))
        for theme in ("light_roles", "dark_roles"):
            self.assertEqual(sorted(i for r in rows for i in r[theme]), list(range(444)))
        self.assertEqual(rows[8]["light_roles"], [8, 10])
        groups = self.catalog["bitmap_texts"]
        self.assertEqual(groups["347"]["ids"], [347, 357, 735, 745])
        self.assertEqual(set(groups) - set(self.bitmap_labels), {"353"})
        self.assertEqual(menu_tiles.translations(self.catalog, {}), {})
        for key, pair in (("409", ["DESTINATION", "目标"]), ("410", ["误", "目标"]), ("440", ["FMラジオ", ""])):
            with self.assertRaises(ValueError):
                menu_tiles.translations(self.catalog, {"bitmap_translations": {key: pair}})

    def test_bitmap_badges_only_change_text_area(self):
        font = ROOT / "assets/fonts/NotoSansSC-Regular.otf"
        result = menu_tiles.render_badges(self.nor, self.catalog, self.bitmap_labels, font)
        restored = bytearray(result)
        for i in (410, 798, 440, 820):
            row = self.catalog["bitmaps"][i]
            offset, w = int(row["offset"], 16), row["width"]
            x, y, end, bottom = (3, 1, 68, 15) if w == 71 else (23, 0, 150, 20)
            stop = offset + w * row["height"] * 2
            self.assertNotEqual(result[offset:stop], self.nor[offset:stop])
            for j in range(y, bottom):
                start = offset + (j * w + x) * 2
                stop = offset + (j * w + end) * 2
                restored[start:stop] = self.nor[start:stop]
        self.assertTrue(restored == self.nor)
        with self.assertRaises(ValueError):
            menu_tiles.render_badges(self.nor, self.catalog, {"440": "超宽" * 8}, font)

    def test_full_bitmap_review(self):
        from _id52 import bitmaps
        from PIL import Image

        patched = menu_tiles.render_badges(self.nor, self.catalog, {"410": "目标"},
                                           ROOT / "assets/fonts/NotoSansSC-Regular.otf")
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            out = Path(directory)
            bitmaps.export_review(self.nor, patched, self.catalog, [410, 798], out)
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertEqual(html.count("<section "), 842)
            self.assertEqual(html.count('class="changed"'), 2)
            self.assertTrue((out / "changes.png").is_file())
            for name, data in (("before", self.nor), ("after", patched)):
                base = out / name
                self.assertEqual(len(list(base.glob("*.png"))), 4)
                self.assertEqual(len(list((base / "images").glob("*.png"))), 842)
                for i in (0, 410, 798, 841):
                    row = self.catalog["bitmaps"][i]
                    expected = bitmaps.rgb_image(data, int(row["offset"], 16), row["width"], row["height"])
                    with Image.open(base / "images" / f"{i:03}.png") as image:
                        self.assertEqual(image.size, expected.size)
                        self.assertEqual(image.tobytes(), expected.tobytes())

    def test_menu_tiles_preserve_english_gps_and_selection_frame(self):
        font = core.read_fonts(self.main, self.nor)[3]
        labels = list(filter(None, self.tiles))
        mapping = {c: core.encode_sjis("日") for c in "".join(labels) if proto.is_hanzi(c)}
        result = menu_tiles.render(self.nor, font, mapping, self.tiles)
        for first in (347, 357, 735, 745):
            for i in range(10):
                start = menu_tiles.tile_offset(self.nor, first + i)
                end = start + 106 * 24 * 2
                if self.tiles[i]:
                    self.assertNotEqual(result[start:end], self.nor[start:end])
                else:
                    self.assertEqual(result[start:end], self.nor[start:end])
                # 标签第一行紧接图标，包含原厂倒影。两侧边框和下部圆角也必须保留。
                self.assertEqual(result[start:start + 212], self.nor[start:start + 212])
                self.assertEqual(result[start + 19 * 212:end], self.nor[start + 19 * 212:end])
                for y in range(19):
                    row = start + y * 212
                    self.assertEqual(result[row:row + 8], self.nor[row:row + 8])
                    self.assertEqual(result[row + 204:row + 212], self.nor[row + 204:row + 212])
                en = menu_tiles.tile_offset(self.nor, first + i - 20)
                self.assertEqual(result[en:en + 5088], self.nor[en:en + 5088])

    def test_menu_reflections_under_text(self):
        # 频谱倒影有彩色条纹，同一格的英日文字遮挡位置不同。
        light, dark = menu_tiles._background(self.nor, 9)
        for pixels, flat in ((light, 0xffff), (dark, 0)):
            row = pixels[7 * 106 + 25:7 * 106 + 81]
            self.assertGreater(len(set(row)), 4)
            self.assertGreater(sum(v != flat for v in row), 30)
            self.assertEqual(menu_tiles._blend(row[0], 0x2945, 15), row[0])
            self.assertEqual(menu_tiles._blend(row[0], 0x2945, 0), 0x2945)
        self.assertEqual(menu_tiles.review_image(self.nor).size, (424, 790))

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

    def test_only_display_language_gets_chinese_choices(self):
        component = bytearray(self.main)
        labels = json.loads(WORDS.read_text(encoding="utf-8"))["display_language"]
        overrides = {}
        tables = menu.split_display_language(component, self.catalog, labels, overrides)
        display = int(tables["display"], 16)
        mapping = {"中": 0xE020, "文": 0xE021, "英": 0xE022, "语": 0xE023, "日": 0xE024}
        _, skipped = menu.apply_pointer_overrides(component, overrides, mapping, display + 16)
        self.assertFalse(skipped)
        _, skipped = menu.apply_patches(component, {o: self.targets[o] for o in (0x55b18, 0x55b1d)}, mapping)
        self.assertFalse(skipped)
        self.assertEqual(component[0x29d70:0x29d80], self.main[0x29d70:0x29d80])
        for slot in (0x2bdac, 0x2e71c, 0x2e760):
            table = cat.pointer_at(component, slot)
            assert table is not None
            choices = []
            for i in (0, 4, 8, 12):
                ptr = cat.pointer_at(component, table + i)
                assert ptr is not None
                raw = cat.read_cstr(component, ptr)
                assert raw is not None
                choices.append(proto.decode_text(raw, mapping))
            if slot == 0x2e71c:
                self.assertEqual(choices, ["English", "Chinese", "英语", "中文"])
            else:
                self.assertEqual(choices, ["English", "Japanese", "英语", "日语"])

    def test_squelch_labels_and_dprs_terms(self):
        self.assertEqual(self.targets[0x5482c]["zh"], "Unproto地址")
        for off in (0x56396, 0x563a2, 0x563b0, 0x563ba):
            self.assertNotIn(hex(off), self.translations)
        lengths = {int(item["offset"], 16): int(item["length_offset"], 16)
                   for item in self.catalog["ascii_strings"] if "length_offset" in item}
        for first in (0x3d1a4, 0x4342c):
            for i, label in enumerate(["全开", "自动", *(f"等级{n}" for n in range(1, 10))]):
                ptr = first + 12 * i
                off = cat.pointer_at(self.main, ptr)
                assert off is not None
                self.assertEqual(lengths[off], ptr + 4)
                self.assertEqual(self.targets[off]["zh"], label)

    def test_pointer_overrides_loaded_separately_with_source(self):
        overrides = menu.load_pointer_overrides(WORDS, self.catalog)
        self.assertNotIn(0x29d74, overrides)
        self.assertIn(0x4cd98, overrides)
        for ptr_off, entry in overrides.items():
            self.assertTrue(entry["source"], f"0x{ptr_off:x} 缺少 source 说明")
        shared = menu.collect_shared_targets(self.catalog, self.translations)
        self.assertIn(0x1c1d0, shared)
        self.assertIn(0x3a66c, shared)
        ascii_by_off = {item["offset"]: item for item in self.catalog["ascii_strings"]}
        self.assertEqual(ascii_by_off["0x5902c"]["category"], "single_lang_ui")
        self.assertEqual(ascii_by_off["0x5905d"]["category"], "single_lang_ui")
        self.assertEqual(self.targets[0x5902c]["zh"], "使用反射器")
        self.assertEqual(self.targets[0x5905d]["zh"], "回声测试")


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
