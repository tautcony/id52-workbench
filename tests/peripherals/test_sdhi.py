"""Tests for the on-chip SDHI controller, virtual SD card, and FAT32 builder."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from emu.core.memory import MemoryBus
from emu.hardware.onchip.icu import Icu
from emu.hardware.onchip.sdhi import (
    ARG,
    BUF0,
    CMD,
    DMA_MODE,
    DMA_MODE_EN,
    DMAC2_BASE,
    DMAC2I_VECTOR,
    INFO1,
    INFO1_AE,
    INFO1_CD,
    INFO1_RE,
    INFO1_WP,
    INFO2,
    INFO2_RSPTO,
    INFO2_RXRDY,
    INFO2_SCLKDIVEN,
    OCR,
    RCA,
    RSP0,
    SDHI_BASE,
    SDHI_DMA_VECTOR,
    SECCNT,
    SIZE,
    SdCard,
    SdhiController,
)
from emu.runtime.session import EmuSession
from emu.ui_server import make_handler
from emu.utils.fatfs import FatError, FatVolume
from tools.analysis.sd_image import make_fat16_image, make_fat32_image, make_sd_image


class SdhiTests(unittest.TestCase):
    def _setup(self, image: bytearray | None = None):
        mem = MemoryBus(b"")
        icu = Icu()
        icu.install(mem)
        sdhi = SdhiController(None if image is None else SdCard(image))
        sdhi.install(mem, icu)
        return mem, icu, sdhi

    def _issue(self, mem: MemoryBus, cmd: int, arg: int = 0) -> None:
        mem.write_u32(SDHI_BASE + ARG, arg)
        mem.write_u32(SDHI_BASE + CMD, cmd)

    def test_no_card_times_out_commands(self):
        mem, _, _ = self._setup(None)
        self.assertEqual(mem.read_u32(SDHI_BASE + INFO1) & INFO1_CD, 0)
        self.assertEqual(mem.read_u32(SDHI_BASE + INFO2), INFO2_SCLKDIVEN)
        self._issue(mem, 0x408, 0x1AA)
        self.assertTrue(mem.read_u32(SDHI_BASE + INFO2) & INFO2_RSPTO)
        self.assertFalse(mem.read_u32(SDHI_BASE + INFO1) & INFO1_RE)

    def test_init_and_dmac2_sector_read_write(self):
        img = make_fat32_image(files={b"HELLO   TXT": b"hi"})
        mem, icu, sdhi = self._setup(img)
        self.assertEqual(mem.read_u32(SDHI_BASE + INFO1) & (INFO1_CD | INFO1_WP), INFO1_CD | INFO1_WP)

        # CMD0 -> CMD8 (echo 0x1AA) -> ACMD41 (busy then ready) -> CMD2/3/7
        self._issue(mem, 0x300, 0)
        self.assertTrue(mem.read_u32(SDHI_BASE + INFO1) & INFO1_RE)

        self._issue(mem, 0x408, 0x1AA)
        self.assertEqual(mem.read_u32(SDHI_BASE + RSP0), 0x1AA)

        self._issue(mem, 0x437, 0)
        self._issue(mem, 0x769, 0x41FF8000)
        self.assertEqual(mem.read_u32(SDHI_BASE + RSP0) & (1 << 31), 0)

        self._issue(mem, 0x437, 0)
        self._issue(mem, 0x769, 0x41FF8000)
        self.assertEqual(mem.read_u32(SDHI_BASE + RSP0), OCR)

        self._issue(mem, 0x602, 0)
        self._issue(mem, 0x403, 0)
        self.assertEqual(mem.read_u32(SDHI_BASE + RSP0) >> 16, RCA)
        self._issue(mem, 0x507, RCA << 16)

        # Route SDHI DMA vector 44 to DMAC2 and read sector 0 via DMAC2.
        icu.dmrsr[2] = SDHI_DMA_VECTOR
        mem.write_u32(SDHI_BASE + SIZE, 512)
        mem.write_u32(SDHI_BASE + SECCNT, 1)
        mem.write_u32(SDHI_BASE + DMA_MODE, DMA_MODE_EN)
        self._issue(mem, 0x1C11, 0)
        self.assertTrue(mem.read_u32(SDHI_BASE + INFO2) & INFO2_RXRDY)

        # Arm DMAC2 in block mode: 128 x 32-bit words, 1 block -> 0x4000.
        mem.write_u32(DMAC2_BASE + 0x00, SDHI_BASE + BUF0)
        mem.write_u32(DMAC2_BASE + 0x04, 0x4000)
        mem.write_u32(DMAC2_BASE + 0x08, 0x00800080)
        mem.write_u32(DMAC2_BASE + 0x0C, 0x00010000)
        mem.write_u16(DMAC2_BASE + 0x10, 0x8201)
        mem.write_u8(DMAC2_BASE + 0x13, 0x10)
        mem.write_u8(DMAC2_BASE + 0x1C, 0x01)

        # Still visible before tick(); drained on tick().
        self.assertTrue(mem.read_u32(SDHI_BASE + INFO2) & INFO2_RXRDY)
        sdhi.tick()
        self.assertFalse(mem.read_u32(SDHI_BASE + INFO2) & INFO2_RXRDY)
        self.assertTrue(mem.read_u32(SDHI_BASE + INFO1) & INFO1_AE)
        self.assertEqual(icu.ir[DMAC2I_VECTOR], 1)
        self.assertEqual(mem.read_bytes(0x4000, 512), bytes(img[:512]))

        # Write sector 1 via DMAC2 and verify image is updated.
        payload = bytes((i & 0xFF) for i in range(512))
        mem.write_bytes(0x5000, payload)
        icu.ir[DMAC2I_VECTOR] = 0
        self._issue(mem, 0x0C18, 1)
        mem.write_u32(DMAC2_BASE + 0x00, 0x5000)
        mem.write_u32(DMAC2_BASE + 0x04, SDHI_BASE + BUF0)
        mem.write_u32(DMAC2_BASE + 0x08, 0x00800080)
        mem.write_u32(DMAC2_BASE + 0x0C, 0x00010000)
        mem.write_u16(DMAC2_BASE + 0x10, 0x9201)
        mem.write_u8(DMAC2_BASE + 0x13, 0x10)
        mem.write_u8(DMAC2_BASE + 0x1C, 0x01)
        sdhi.tick()
        self.assertTrue(mem.read_u32(SDHI_BASE + INFO1) & INFO1_AE)
        self.assertEqual(bytes(img[512:1024]), payload)

    def test_snapshot_roundtrip(self):
        img = bytearray(512 * 1024)
        mem, _, sdhi = self._setup(img)
        self._issue(mem, 0x408, 0x1AA)
        snap = sdhi.snapshot()

        _, _, sdhi2 = self._setup(bytearray(512 * 1024))
        sdhi2.restore(snap)
        self.assertEqual(sdhi2.rsp, sdhi.rsp)
        self.assertEqual(sdhi2.info1, sdhi.info1)
        self.assertEqual(sdhi2.argument, sdhi.argument)

    def test_sd_image_format_and_size_validation(self):
        with self.assertRaises(ValueError):
            make_fat32_image(16 * 1024 * 1024)
        with self.assertRaises(ValueError):
            make_fat32_image(33 * 1024 * 1024)
        with self.assertRaises(ValueError):
            make_fat16_image(2 * 1024 * 1024)
        with self.assertRaises(ValueError):
            make_sd_image(16 * 1024 * 1024, fs="fat32")
        with self.assertRaises(ValueError):
            make_sd_image(16 * 1024 * 1024, fs="ext4")
        with self.assertRaises(ValueError):
            make_sd_image(64 * 1024 * 1024, fs="unformatted")
        unfmt = make_sd_image(128 * 1024 * 1024, fs="unformatted")
        self.assertEqual(unfmt[510:512], b"\x55\xaa")

        fat16 = make_sd_image(16 * 1024 * 1024, fs="fat16")
        self.assertEqual(fat16[446 + 4], 0x06)
        self.assertEqual(fat16[2048 * 512 + 54:2048 * 512 + 62], b"FAT16   ")

        fat32 = make_sd_image(34 * 1024 * 1024, fs="fat32")
        self.assertEqual(fat32[446 + 4], 0x0C)
        self.assertEqual(fat32[2048 * 512 + 82:2048 * 512 + 90], b"FAT32   ")

    def test_fatfs_read_write_delete_and_http_api(self):
        for img, expected_fs in (
            (make_sd_image(16 * 1024 * 1024, fs="fat16"), "FAT16"),
            (make_fat32_image(34 * 1024 * 1024, files={b"HELLO   TXT": b"hello world"}), "FAT32"),
        ):
            vol = FatVolume(img)
            self.assertEqual(vol.fs_type, expected_fs)
            vol.write_file("/TEST.BIN", b"payload-123")
            names = [e["name"] for e in vol.list_dir("/")]
            self.assertIn("TEST.BIN", names)
            self.assertEqual(vol.read_file("/TEST.BIN"), b"payload-123")
            vol.delete_file("/TEST.BIN")
            self.assertNotIn("TEST.BIN", [e["name"] for e in vol.list_dir("/")])
            with self.assertRaises(FatError):
                vol.read_file("/TEST.BIN")

            # mkdir, nested file/dir, rename, delete_dir (non-recursive & recursive)
            vol.mkdir("/APPS")
            vol.write_file("/APPS/DEMO.TXT", b"nested")
            self.assertEqual(vol.read_file("/APPS/DEMO.TXT"), b"nested")
            vol.rename("/APPS/DEMO.TXT", "REN.TXT")
            self.assertEqual(vol.read_file("/APPS/REN.TXT"), b"nested")
            vol.rename("/APPS", "TOOLS")
            self.assertEqual(vol.read_file("/TOOLS/REN.TXT"), b"nested")
            with self.assertRaises(FatError):
                vol.delete_dir("/TOOLS")
            vol.delete_dir("/TOOLS", recursive=True)
            self.assertNotIn("TOOLS", [e["name"] for e in vol.list_dir("/")])

            vol.mkdir("/EMPTY")
            vol.delete_dir("/EMPTY")
            self.assertNotIn("EMPTY", [e["name"] for e in vol.list_dir("/")])

        # HTTP /api/sd/files and /api/sd/file (with disk persistence)
        rom = bytearray(b"\xff" * 0x200000)
        rom[0x1FFFFC:0x200000] = (0xFFE00000).to_bytes(4, "big")
        img = make_fat32_image(34 * 1024 * 1024, files={b"README  TXT": b"id52"})
        with TemporaryDirectory(prefix="id52-test-") as tmp:
            sd_file = Path(tmp) / "sd.img"
            sd_file.write_bytes(img)
            with patch.object(EmuSession, "_run_steps"):
                session = EmuSession(bytes(rom), b"", sd_image=bytearray(sd_file.read_bytes()))
            session.sd_path = sd_file
            assert session.sdhi.card is not None
            session.sdhi.card.write_sector(2047, b"SEC" + b"\x00" * 509)
            self.assertEqual(sd_file.read_bytes()[2047 * 512 : 2047 * 512 + 3], b"SEC")

            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(session))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                listing = json.loads(urllib.request.urlopen(f"{base}/api/sd/files?path=/").read())
                self.assertEqual(listing["fs"], "FAT32")
                self.assertEqual([e["name"] for e in listing["entries"]], ["README.TXT"])
                self.assertEqual(urllib.request.urlopen(f"{base}/api/sd/file?path=/README.TXT").read(), b"id52")

                req = urllib.request.Request(f"{base}/api/sd/file?path=/NEW.TXT", data=b"abc", method="POST")
                self.assertTrue(json.loads(urllib.request.urlopen(req).read())["ok"])
                self.assertEqual(FatVolume(bytearray(sd_file.read_bytes())).read_file("/NEW.TXT"), b"abc")

                del_req = urllib.request.Request(f"{base}/api/sd/file?path=/NEW.TXT", method="DELETE")
                self.assertTrue(json.loads(urllib.request.urlopen(del_req).read())["ok"])
                self.assertNotIn("NEW.TXT", [e["name"] for e in FatVolume(bytearray(sd_file.read_bytes())).list_dir("/")])

                mkdir_req = urllib.request.Request(f"{base}/api/sd/dir?path=/SUBDIR", data=b"", method="POST")
                self.assertTrue(json.loads(urllib.request.urlopen(mkdir_req).read())["ok"])
                self.assertIn("SUBDIR", [e["name"] for e in FatVolume(bytearray(sd_file.read_bytes())).list_dir("/")])

                sub_file = urllib.request.Request(f"{base}/api/sd/file?path=/SUBDIR/A.TXT", data=b"hi", method="POST")
                self.assertTrue(json.loads(urllib.request.urlopen(sub_file).read())["ok"])

                ren_req = urllib.request.Request(
                    f"{base}/api/sd/rename",
                    data=json.dumps({"path": "/SUBDIR", "name": "DIR2"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                ren_resp = json.loads(urllib.request.urlopen(ren_req).read())
                self.assertTrue(ren_resp["ok"])
                self.assertEqual(ren_resp["path"], "/DIR2")
                self.assertEqual(FatVolume(bytearray(sd_file.read_bytes())).read_file("/DIR2/A.TXT"), b"hi")

                rmdir_req = urllib.request.Request(f"{base}/api/sd/dir?path=/DIR2&recursive=1", method="DELETE")
                self.assertTrue(json.loads(urllib.request.urlopen(rmdir_req).read())["ok"])
                self.assertNotIn("DIR2", [e["name"] for e in FatVolume(bytearray(sd_file.read_bytes())).list_dir("/")])
            finally:
                server.shutdown()
                server.server_close()

    def test_dat_mode_keeps_sd_path_for_persistence(self):
        from emu import ui_server

        with TemporaryDirectory(prefix="id52-test-") as tmp:
            dat_file = Path(tmp) / "fw.dat"
            sd_file = Path(tmp) / "sd.img"
            dat_file.write_bytes(b"")
            sd_file.write_bytes(b"")
            captured: dict[str, object] = {}

            def fake_create(src, dst, *, icf=None, eeprom=None, sd=None):
                captured["create_sd"] = sd

            def fake_run(_parser, args):
                captured["run_sd"] = args.sd
                return 0

            with (
                patch("tools._id52.runtime.create_directory", side_effect=fake_create),
                patch.object(ui_server, "_run_console", side_effect=fake_run),
            ):
                rc = ui_server.main(["--dat", str(dat_file), "--sd", str(sd_file)])
            self.assertEqual(rc, 0)
            self.assertIsNone(captured["create_sd"])
            self.assertEqual(captured["run_sd"], sd_file)
