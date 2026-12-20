import unittest
from pathlib import Path

from tools.analysis import probe_dat_signatures as probe

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = {
    "52PLUSE113.dat": {
        "model": "ID-52",
        "signatures": {
            "global": ("239e0fdd3ea068f9e8623db4a8ab35957892f183eccb5b99c7ff182c912fa131",
                       0, 0x882F8B, 0x882F8B),
        },
    },
    "50J105.dat": {
        "model": "ID-50",
        "signatures": {
            "component1": ("788f8af1f8915d6ed50fe65fee74111d59eecd1e8b458238a2e3dbb806af876b",
                           0x24, 0x14FB3B, 0x14FB3B),
            "component2": ("aa2a38ed5d24002ba07e22d9b5a1f0465073aa151d8c510ca453c2f83f9881d7",
                           0x14FC3B, 0x15D522, 0x15D522),
            "global": ("11d4f7be25b9b0689523c321786a8c0a258309ac0c21bc362412e226a23a28d2",
                       0, 0x15D624, 0x15D624),
        },
    },
}


class DATSignatureTests(unittest.TestCase):
    def test_signatures_verify(self):
        for name, expected in EXPECTED.items():
            source = ROOT / name
            if not source.exists():
                raise unittest.SkipTest(f"缺少 {name}")
            with self.subTest(file=name):
                result = probe.inspect(source)
                self.assertEqual(result["model"], expected["model"])
                self.assertEqual(result["exponent"], 0x10001)
                self.assertEqual(len(result["signatures"]), len(expected["signatures"]))
                for item in result["signatures"]:
                    digest, start, end, sig_at = expected["signatures"][item["name"]]
                    self.assertTrue(item["verified"], item["name"])
                    self.assertEqual(item["sha256"], digest)
                    self.assertEqual(item["message_offset"], start)
                    self.assertEqual(item["message_offset"] + item["message_size"], end)
                    self.assertEqual(item["signature_offset"], sig_at)


if __name__ == "__main__":
    unittest.main()
