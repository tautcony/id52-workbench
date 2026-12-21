"""Localized resource metadata must fail closed on damaged or unrelated images."""

import unittest

from emu.utils import glyph_map


class GlyphMapTests(unittest.TestCase):
    def test_round_trip_is_deterministic(self):
        chars = {"级": 0xE32B, "请": 0xE428, "钟": 0xE43D}
        payload = glyph_map.encode(chars)
        self.assertEqual(payload, glyph_map.encode(dict(reversed(list(chars.items())))))
        self.assertEqual(glyph_map.read(b"prefix" + payload + b"suffix"), {v: k for k, v in chars.items()})

    def test_invalid_metadata(self):
        payload = glyph_map.encode({"级": 0xE32B})
        for image in (b"", payload[:-1], payload + payload, b"ID52UMAP",
                      payload[:8] + b"\x00\x02" + payload[10:],
                      payload[:-1] + bytes([payload[-1] ^ 1])):
            self.assertEqual(glyph_map.read(image), {})
        with self.assertRaises(ValueError):
            glyph_map.encode({"级": 0xE32B, "请": 0xE32B})
