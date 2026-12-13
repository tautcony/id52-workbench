import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import id52_dat as core  # noqa: E402
import id52_update_check as update_check  # noqa: E402
import id52_zh_proto as zh  # noqa: E402


class UpdateCheckTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "52E127.dat").is_file() and
                         (ROOT / "build/zh/52E127-zh-proto-verify-only.dat").is_file() and
                         (ROOT / "build/zh/component4.patched.bin").is_file() and
                         (ROOT / "build/zh/glyphs.json").is_file(),
                         "requires local factory, verify-only DAT, and main patched resources")
    def test_offline_update_check_detects_skip_and_models_recovery(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/id52_update_check.py"),
             "--resources", str(ROOT / "build/zh/component4.patched.bin"),
             "--glyph-map", str(ROOT / "build/zh/glyphs.json")],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        report = json.loads(result.stdout)
        glyphs = json.loads((ROOT / "build/zh/glyphs.json").read_text(encoding="utf-8"))
        compatible_c4 = ROOT / "build/p1_font0/component4.patched.bin"
        if compatible_c4.exists():
            self.assertEqual(compatible_c4.read_bytes(),
                             (ROOT / "build/zh/component4.patched.bin").read_bytes())
        compatible_map = ROOT / "build/p1_font0/glyphs.json"
        if compatible_map.exists():
            self.assertEqual(json.loads(compatible_map.read_text(encoding="utf-8"))["mapping"],
                             glyphs["mapping"])
        c1, _ = core.load_components(ROOT / "build/127")
        page = zh.resolve_spec(zh.load_spec(ROOT / "wordlists/zh_cn_display.json"), c1)
        expected_chars = set(zh.wordlist_hanzi(page))
        self.assertEqual(set(glyphs["mapping"]), expected_chars)
        for char, code in glyphs["mapping"].items():
            records = glyphs["records"][char]
            self.assertEqual(set(records), {"0", "3", "4"})
            self.assertEqual({entry["slot"] for entry in records.values()}, {code})

        current = report["current_result"]
        self.assertFalse(current["bank1_install_selected"])
        self.assertTrue(current["changed_bank1_payload_would_be_skipped"])
        self.assertTrue(current["boot_version_marker_consistent"])

        proposal = report["in_memory_candidate"]
        stock_pairs, _ = core.unpack((ROOT / "52E127.dat").read_bytes())
        stock = dict(stock_pairs)
        patched_c4 = (ROOT / "build/zh/component4.patched.bin").read_bytes()
        expected_sectors = update_check.changed_sectors(
            stock["component4.bin"], patched_c4, 0x20000, 0xF00000)
        # The P2 simulation also changes the bank-1 marker at 0xEFFFF0.
        marker_sector = 0xEFFFF0 // 0x20000
        if marker_sector not in expected_sectors:
            expected_sectors.append(marker_sector)
        expected_sectors.sort()
        self.assertTrue(proposal["codec_roundtrip_exact"])
        self.assertTrue(proposal["install_selects_bank1"])
        self.assertTrue(proposal["install_state_equals_candidate"])
        self.assertTrue(proposal["install_boot_bank1_markers_match"])
        self.assertEqual(proposal["install_bank1_sector_indices"], expected_sectors)
        self.assertEqual(proposal["install_bank1_sectors_written"], len(expected_sectors))
        self.assertTrue(proposal["install_static_boot_audit_passes"])
        self.assertTrue(proposal["font0_resource"]["mapping_compatible"])
        self.assertTrue(proposal["font0_resource"]["diff_confined_to_bank1"])
        self.assertTrue(proposal["comp2_comp3_stored_streams_preserved"])
        self.assertTrue(proposal["rollback_selects_bank1"])
        self.assertTrue(proposal["rollback_restores_bank1_exactly"])
        self.assertTrue(proposal["recovery_restores_all_four_components"])
        self.assertTrue(proposal["rollback_floor_passes"])
        self.assertTrue(proposal["recovery_boot_bank1_markers_match"])
        self.assertEqual(proposal["rollback_bank1_sector_indices"], expected_sectors)
        self.assertEqual(proposal["rollback_bank1_sectors_written"], len(expected_sectors))
        self.assertTrue(proposal["recovery_static_boot_audit_passes"])
        self.assertTrue(proposal["negative_same_version_recovery_skips_modified_bank"])
        self.assertTrue(proposal["boot_block_unchanged"])
        self.assertIn("no DAT serialization", proposal["note"])
