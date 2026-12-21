import json
import subprocess
import sys
import unittest
from pathlib import Path

from tools.analysis.paths import FIXTURES

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from _id52 import dat as core  # noqa: E402
from _id52 import preview as zh  # noqa: E402
from _id52 import update as update_check  # noqa: E402


class UpdateCheckTests(unittest.TestCase):
    def test_bank1_marker_tracks_factory_layout(self):
        for version, offset in [(122, 0x54377), (123, 0x543AB), (125, 0x5444F), (126, 0x5444F), (127, 0x5444F)]:
            with self.subTest(version=version):
                c1 = (FIXTURES / str(version) / "component1.bin").read_bytes()
                self.assertEqual(update_check.bank1_main_offset(c1), offset)
                with self.assertRaises(ValueError):
                    update_check.bank1_main_offset(c1 + c1)

    def test_bank1_version_changes_only_three_fields(self):
        original_marker = update_check.marker("3.31")
        main_offset = update_check.BANK1_MAIN_MARKER
        resource_offset = update_check.BANK1_RESOURCE_MARKER
        c1 = (bytes(main_offset - 17) + update_check.marker("1.00") + b"\0" + original_marker
              + b"\0" + update_check.marker("1.80") + b"main tail")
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

        patched_custom, custom_fields = update_check.with_bank1_version(images, fields, version="3.35")
        custom_marker = update_check.marker("3.35")
        self.assertEqual(custom_fields, fields[:4] + ["3.35"] + fields[5:])
        self.assertEqual(patched_custom[0][main_offset:main_offset + 16], custom_marker)
        self.assertEqual(patched_custom[3][resource_offset:resource_offset + 16], custom_marker)

    def test_bank1_version_helpers_and_validation(self):
        self.assertEqual(update_check.next_bank1_version("3.31"), "3.31.01")
        self.assertEqual(update_check.next_bank1_version("3.31.01"), "3.31.02")
        self.assertEqual(update_check.next_bank1_version("3.31.09"), "3.31.10")
        self.assertLess("3.31".ljust(8), "3.31.01".ljust(8))
        self.assertLess("3.31.01".ljust(8), "3.32".ljust(8))
        self.assertEqual(update_check.resolve_bank1_version("3.31", None, True), "3.31.01")
        self.assertEqual(update_check.resolve_bank1_version("3.31", None, False), "3.31")
        self.assertEqual(update_check.resolve_bank1_version("3.31", "3.31.05", True), "3.31.05")
        self.assertEqual(update_check.resolve_bank1_version("3.31", "3.31", True), "3.31")
        v_a = update_check.resolve_bank1_version("3.31", None, True, bank1_payload=b"payload-a")
        v_a2 = update_check.resolve_bank1_version("3.31", None, True, bank1_payload=b"payload-a")
        v_b = update_check.resolve_bank1_version("3.31", None, True, bank1_payload=b"payload-b")
        self.assertEqual(v_a, v_a2)
        self.assertNotEqual(v_a, v_b)
        self.assertTrue(v_a.startswith("3.31.") and len(v_a) == 8)
        self.assertLess("3.31".ljust(8), v_a.ljust(8))
        self.assertLess(v_a.ljust(8), "3.32".ljust(8))
        self.assertEqual(update_check.resolve_bank1_version("3.31", None, False, bank1_payload=b"payload-a"), "3.31")
        for bad in ("", "3.31 ", "3 31", "123456789", "中文"):
            with self.assertRaises(ValueError):
                update_check.validate_bank1_version(bad)
        with self.assertRaises(ValueError):
            update_check.next_bank1_version("3.31-E00")

    def test_bank1_version_official_332_overwrites_33101(self):
        stock_v = "3.31"
        zh_v = update_check.next_bank1_version(stock_v)
        official_next_v = "3.32"
        c4_stock = bytearray(0xF00000)
        c4_stock[update_check.BANK1_RESOURCE_MARKER:update_check.BANK1_RESOURCE_MARKER + 16] = update_check.marker(stock_v)
        c4_zh = bytearray(c4_stock)
        c4_zh[update_check.BANK1_RESOURCE_MARKER:update_check.BANK1_RESOURCE_MARKER + 16] = update_check.marker(zh_v)
        self.assertTrue(update_check.bank_dirty([""] * 4 + [zh_v, "", ""], bytes(c4_stock))[1])
        self.assertTrue(update_check.bank_dirty([""] * 4 + [official_next_v, "", ""], bytes(c4_zh))[1])
        self.assertTrue(update_check.bank_dirty([""] * 4 + [stock_v, "", ""], bytes(c4_zh))[1])

    def test_bank1_version_pack_roundtrip_updates_header_and_markers(self):
        import tempfile

        from _id52 import pack as pack_tool

        stock = ROOT / "52E127.dat"
        if not stock.is_file():
            self.skipTest("requires local factory 52E127.dat")
        base_raw = stock.read_bytes()
        base_pairs, base_meta = core.unpack(base_raw)
        base_images = [img for _, img in base_pairs]
        patched_images, _ = update_check.with_bank1_version(
            base_images, base_meta["header_versions"], version="3.33")
        with tempfile.TemporaryDirectory(prefix="id52-test-") as directory:
            tmp = Path(directory)
            src = tmp / "src"
            src.mkdir()
            for i, img in enumerate(patched_images, 1):
                (src / f"component{i}.bin").write_bytes(img)
            out_dat = tmp / "out.dat"
            rc = pack_tool.main([
                "--base", str(stock),
                "--src", str(src),
                "--out", str(out_dat),
                "--prefer", "bin",
                "--bank1-version", "3.33",
            ])
            self.assertEqual(rc, 0)
            roundtrip_pairs, roundtrip_meta = core.unpack(out_dat.read_bytes())
            self.assertEqual(roundtrip_meta["header_versions"][update_check.BANK1_FIELD], "3.33")
            expected_marker = update_check.marker("3.33")
            self.assertEqual(
                roundtrip_pairs[0][1][update_check.BANK1_MAIN_MARKER:update_check.BANK1_MAIN_MARKER + 16],
                expected_marker)
            self.assertEqual(
                roundtrip_pairs[3][1][update_check.BANK1_RESOURCE_MARKER:update_check.BANK1_RESOURCE_MARKER + 16],
                expected_marker)
            self.assertTrue(update_check.bank_dirty(
                roundtrip_meta["header_versions"], base_images[3])[1])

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
