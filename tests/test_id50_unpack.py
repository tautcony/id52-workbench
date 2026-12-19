import hashlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path

from tools._id52 import dat, rxdis, unpack
from tools._id52.runtime import create_directory
from tools.analysis.probe_id50 import EXPECTED


class ID50UnpackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path(__file__).resolve().parents[1] / "50J105.dat"
        if not cls.source.exists():
            raise unittest.SkipTest("缺少 50J105.dat")
        cls.raw = cls.source.read_bytes()

    def test_extract_dat_and_zip(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            archive = Path(tmp) / "firmware.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("radio/update.dat", self.raw)

            # id52 unpack 生成 ELF、DSP 引导清单与 artifacts
            out_full = Path(tmp) / "full"
            self.assertEqual(unpack.main([str(self.source), str(out_full)]), 0)
            self.assertEqual(
                sorted(p.name for p in out_full.iterdir()),
                ["component1.bin", "component1.elf", "component2.bin", "component2_boot.json", "manifest.json"],
            )
            elf = (out_full / "component1.elf").read_bytes()
            self.assertEqual(elf[:4], b"\x7fELF")
            e_machine, _e_ver, e_entry = struct.unpack_from("<HII", elf, 18)
            self.assertEqual(e_machine, unpack.EM_RX)
            self.assertEqual(e_entry, 0xFFFFE7E1)
            boot = json.loads((out_full / "component2_boot.json").read_text())
            self.assertEqual(len(boot["boot_images"]), 2)
            full_manifest = json.loads((out_full / "manifest.json").read_text())
            self.assertEqual(full_manifest["artifacts"]["component1.bin"]["elf"]["base"], "0xffe08000")
            self.assertEqual(full_manifest["artifacts"]["component1.bin"]["elf"]["entry"], "0xffffe7e1")

            # id52 dat unpack 提取裸组件与 manifest.json，支持 ZIP
            out_raw = Path(tmp) / "raw"
            self.assertEqual(dat.main(["unpack", str(archive), str(out_raw)]), 0)
            self.assertEqual(sorted(p.name for p in out_raw.iterdir()),
                             ["component1.bin", "component2.bin", "manifest.json"])
            report = json.loads((out_raw / "manifest.json").read_text())
            self.assertEqual(report["model"], "ID-50")
            self.assertFalse(report["integrity_verified"])
            self.assertEqual(report["trailer_hex"], "4389")
            self.assertEqual(report["signature_hex"], self.raw[-0x100:].hex())
            self.assertEqual(report["header_hex"], self.raw[:0x24].hex())
            for c, digest, start, end in zip(report["components"], EXPECTED,
                                             (0x24, 0x14FC3B), (0x14FC3B, 0x15D622), strict=True):
                self.assertEqual(c["offset"], start)
                self.assertEqual(c["signature_hex"], self.raw[start + c["stored_size"]:end].hex())
                self.assertEqual(hashlib.sha256((out_raw / c["file"]).read_bytes()).hexdigest(), digest)

    def test_runtime_directory_seeds_dsp_bootloader_version(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            target = Path(tmp) / "radio"
            create_directory(self.source, target)
            spi = (target / "spi.bin").read_bytes()
            marker = b"0.10-000".decode().encode("utf-16be")
            self.assertEqual(spi[0x3FFEE:0x3FFEE + len(marker)], marker)
            manifest = json.loads((target / "runtime.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["model"], "ID-50")
            self.assertEqual(manifest["components"][0]["offset"], 0x208000)
            self.assertEqual(manifest["components"][0]["size"], 0x1F8000)
            self.assertEqual(manifest["components"][1]["offset"], 0x0)
            self.assertEqual(manifest["components"][1]["size"], 0x30000)

    def test_verify_and_disasm(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            out = Path(tmp) / "unpack"
            self.assertEqual(unpack.main([str(self.source), str(out)]), 0)
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(dat.main(["verify", str(self.source)]), 0)
            self.assertIn("通过", buf.getvalue())

            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(rxdis.main(["--rom", str(out / "component1.bin"), "0xFFFFE7E1", "0xFFFFE7E8"]), 0)
            self.assertIn("MVTC #0x404, CR10", buf.getvalue())

    def test_invalid_input(self):
        corrupt = bytearray(self.raw)
        corrupt[0x24] ^= 1
        for raw in (self.raw[:32], self.raw[:-1], self.raw + b"x", bytes(corrupt)):
            with self.assertRaises(ValueError):
                dat.unpack(raw, allow_id50=True)

    def test_id52_only_consumers(self):
        with self.assertRaisesRegex(ValueError, "ID-50"):
            dat.unpack(self.raw)
