import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import p1_render


class P1RenderInputTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "build/zh/component1.patched.bin").exists()
                         and (ROOT / "build/zh/component4.patched.bin").exists()
                         and (ROOT / "build/zh/patch.json").exists(),
                         "P1 patched firmware fixtures are required")
    def test_specs_come_from_patched_slots_and_real_descriptors(self):
        subprocess.run([sys.executable, "tools/p1_render.py"], cwd=ROOT, check=True)
        p1 = ROOT / "build/p1_render"
        slots = json.loads((ROOT / "build/zh/patch.json").read_text())["entries"]
        c1 = (ROOT / "build/zh/component1.patched.bin").read_bytes()
        actual = [item for item in slots if not item.get("synthetic")]
        self.assertEqual(7, len(actual))
        for item in actual:
            start = item["slot_offset"]
            self.assertEqual(item["after_hex"], c1[start:start + item["slot_size"]].hex())
        specs = (p1 / "spec.txt").read_text().strip().split(";")
        self.assertEqual(23, len(specs))
        for spec in specs:
            off, width, height, stride, top, x = map(int, spec.split(","))
            self.assertGreaterEqual(off, 0)
            self.assertGreater(width, 0)
            self.assertGreater(height, 0)
            self.assertEqual((width + 1) // 2, stride)
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(top, 0)

    @unittest.skipUnless((ROOT / "build/zh/component1.patched.bin").exists()
                         and (ROOT / "build/zh/component4.patched.bin").exists()
                         and (ROOT / "build/p1_render/normal.bin").exists(),
                         "P1 rendered firmware fixture is required")
    def test_full_frame_pixel_match_and_one_pixel_negative(self):
        c1 = (ROOT / "build/zh/component1.patched.bin").read_bytes()
        c4 = (ROOT / "build/zh/component4.patched.bin").read_bytes()
        frame = bytearray((ROOT / "build/p1_render/normal.bin").read_bytes())
        self.assertEqual(2296, p1_render.verify_frame(frame, c1, c4, 0))
        ink_byte = next(i for i in range(0, len(frame), 2) if frame[i:i + 2] != b"\0\0")
        frame[ink_byte] ^= 1
        with self.assertRaisesRegex(AssertionError, "frame mismatch"):
            p1_render.verify_frame(bytes(frame), c1, c4, 0)


if __name__ == "__main__":
    unittest.main()
