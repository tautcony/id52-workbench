import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class UpdateCheckTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "52E127.dat").is_file() and
                         (ROOT / "build/zh/52E127-zh-proto-verify-only.dat").is_file() and
                         (ROOT / "build/p1_font0/component4.patched.bin").is_file() and
                         (ROOT / "build/p1_font0/glyphs.json").is_file(),
                         "requires local factory, verify-only DAT, and font-0 resource artifacts")
    def test_offline_update_check_detects_skip_and_models_recovery(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/id52_update_check.py"),
             "--resources", str(ROOT / "build/p1_font0/component4.patched.bin"),
             "--glyph-map", str(ROOT / "build/p1_font0/glyphs.json")],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        report = json.loads(result.stdout)
        current = report["current_result"]
        self.assertFalse(current["bank1_install_selected"])
        self.assertTrue(current["changed_bank1_payload_would_be_skipped"])
        self.assertTrue(current["boot_version_marker_consistent"])

        proposal = report["in_memory_candidate"]
        self.assertTrue(proposal["codec_roundtrip_exact"])
        self.assertTrue(proposal["install_selects_bank1"])
        self.assertTrue(proposal["install_state_equals_candidate"])
        self.assertTrue(proposal["install_boot_bank1_markers_match"])
        self.assertEqual(proposal["install_bank1_sectors_written"], 5)
        self.assertTrue(proposal["install_static_boot_audit_passes"])
        self.assertTrue(proposal["font0_resource"]["mapping_compatible"])
        self.assertTrue(proposal["font0_resource"]["diff_confined_to_bank1"])
        self.assertTrue(proposal["comp2_comp3_stored_streams_preserved"])
        self.assertTrue(proposal["rollback_selects_bank1"])
        self.assertTrue(proposal["rollback_restores_bank1_exactly"])
        self.assertTrue(proposal["recovery_restores_all_four_components"])
        self.assertTrue(proposal["rollback_floor_passes"])
        self.assertTrue(proposal["recovery_boot_bank1_markers_match"])
        self.assertEqual(proposal["rollback_bank1_sectors_written"], 5)
        self.assertTrue(proposal["recovery_static_boot_audit_passes"])
        self.assertTrue(proposal["negative_same_version_recovery_skips_modified_bank"])
        self.assertTrue(proposal["boot_block_unchanged"])
        self.assertIn("no DAT serialization", proposal["note"])
