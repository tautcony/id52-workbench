import json
import subprocess
import sys
import unittest
from pathlib import Path

from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from _id52 import dat as core  # noqa: E402
from _id52 import preview as zh  # noqa: E402
from _id52 import update as update_check  # noqa: E402


class UpdateCheckTests(unittest.TestCase):
    def test_bank1_version_changes_only_three_fields(self):
        original_marker = update_check.marker("3.31")
        main_offset = update_check.BANK1_MAIN_MARKER
        resource_offset = update_check.BANK1_RESOURCE_MARKER
        c1 = bytes(main_offset) + original_marker + b"main tail"
        c4 = bytes(resource_offset) + original_marker + b"resource tail"
        images = [c1, b"sub", b"dsp", c4]
        fields = ["4.01", "3.02-E00", "3.61-000", "1.80", "3.31", "1.00", "1.00"]

        patched, updated_fields = update_check.with_bank1_version(images, fields)
        expected_marker = update_check.marker("3.32")
        self.assertEqual(updated_fields, fields[:4] + ["3.32"] + fields[5:])
        self.assertEqual(patched, [c1.replace(original_marker, expected_marker), b"sub", b"dsp",
                                  c4.replace(original_marker, expected_marker)])
        self.assertEqual(fields[4], "3.31")
        self.assertEqual(images[0][main_offset:main_offset + 16], original_marker)

    @unittest.skipUnless((ROOT / "52E127.dat").is_file() and
                         (FIXTURES / "zh/52E127-zh-proto-verify-only.dat").is_file() and
                         (FIXTURES / "zh/component4.patched.bin").is_file() and
                         (FIXTURES / "zh/glyphs.json").is_file(),
                         "requires local factory, verify-only DAT, and main patched resources")
    def test_offline_update_check_detects_skip_and_models_recovery(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/id52.py"), "update", "check",
             "--candidate", str(FIXTURES / "zh/52E127-zh-proto-verify-only.dat"),
             "--prototype-glyph-map", str(FIXTURES / "zh/glyphs.json"),
             "--resources", str(FIXTURES / "zh/component4.patched.bin"),
             "--glyph-map", str(FIXTURES / "zh/glyphs.json")],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        report = json.loads(result.stdout)
        glyphs = json.loads((FIXTURES / "zh/glyphs.json").read_text(encoding="utf-8"))
        c1, _ = core.load_components(FIXTURES / "127")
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
        patched_c4 = (FIXTURES / "zh/component4.patched.bin").read_bytes()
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
