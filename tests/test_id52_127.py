"""从原包复核汉化依赖的分块、语言选项和候选字形容量。"""
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from _id52 import dat as core
from _id52 import unpack as unpacker
from _id52 import preview as zh


class Stock127Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        images, cls.report = core.unpack((ROOT / "52E127.dat").read_bytes())
        cls.main, cls.sub, cls.dsp, cls.nor = [data for _, data in images]

    def test_component_versions(self):
        components = self.report["components"]
        self.assertEqual([c["header_fields"] for c in components], [[1], [2], [3], [4, 5, 6, 7]])
        self.assertEqual(self.main[:8], b"1.27-000")
        self.assertIn(components[0]["versions"][0].encode(), self.main[0x1c:0x2c])
        self.assertEqual(self.sub[0x7ff0:0x7ff8].decode(), components[1]["versions"][0])
        self.assertEqual(self.dsp[0x10020:0x10030].decode("utf-16-be"), components[2]["versions"][0])
        layout = unpacker.component4_map(self.nor)
        self.assertEqual([b["marker"].strip() for b in layout["banks"]],
                         ["DX3867 V" + v for v in components[3]["versions"]])
        self.assertEqual(layout["unassigned_tail"]["non_ff_bytes"], 0)

    def test_language_choices_shared_with_speech(self):
        def pointer(offset):
            return struct.unpack_from(">I", self.main, offset)[0] - 0xffe00000

        def label(offset):
            start = pointer(offset)
            return self.main[start:self.main.index(b"\0", start)].decode("shift_jis")

        for record, title in [(0x2bd6c, "SPEECH Language"), (0x2e6dc, "Display Language"),
                              (0x2e720, "System Language")]:
            self.assertEqual(label(record + 0x2c), title)
            self.assertEqual(pointer(record + 0x40), 0x29d70)
        self.assertEqual([label(0x29d70 + i * 4) for i in range(6)],
                         ["English", "Japanese", "英語", "日本語", "Date", "GPS Information"])

    def test_shared_glyph_candidates(self):
        fonts = core.read_fonts(self.main, self.nor)
        slots = set.intersection(*(set(zh.free_slots(fonts[i], self.nor, limit=65536))
                                   for i in (3, 4)))
        self.assertEqual(len(slots), 630)
        self.assertEqual(sum((code & 255) >= 0x20 for code in slots), 340)
