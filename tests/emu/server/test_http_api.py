"""HTTP API integration tests for SD file management and snapshot endpoints."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from wsproto import events

from emu.runtime.session import EmuSession
from emu.server.stream import AUDIO_FLUSH_MARKER, EmulatorStream
from emu.ui_server import make_handler
from emu.utils.fatfs import FatVolume
from tests.emu.runtime.test_snapshot import _make_rom
from tools.analysis.sd_image import make_fat32_image


class SdHttpApiTests(unittest.TestCase):
    def test_sd_http_api_and_disk_persistence(self):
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


class SnapshotHttpTests(unittest.TestCase):
    def test_http_snapshot_endpoints_and_stream_sync(self):
        with patch.object(EmuSession, "_run_steps"):
            session = EmuSession(_make_rom(), b"")
        session.ticks = 77
        session.mem.ram_low[0x10] = 0x99

        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(session))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/snapshot") as resp:
                self.assertEqual(resp.status, 200)
                snap_bytes = resp.read()

            # Mutate session, then restore via POST /api/snapshot.
            session.ticks = 999
            session.mem.ram_low[0x10] = 0x00

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/snapshot",
                data=snap_bytes,
                method="POST",
                headers={"Content-Type": "application/octet-stream"},
            )
            with urllib.request.urlopen(req) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(payload["ticks"], 77)
            self.assertEqual(session.mem.ram_low[0x10], 0x99)

            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/snapshot",
                data=b"invalid",
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()

        # Verify EmulatorStream pauses and flushes audio when snapshot_epoch advances.
        stream = EmulatorStream(session)
        ws = Mock()
        with patch.object(EmuSession, "_run_steps"):
            def msgs(*args):
                yield '{"type":"run","id":1}'
                session.load_snapshot(snap_bytes)
                yield None

            with patch.object(stream, "messages", msgs), \
                    patch("emu.server.stream.time.monotonic", return_value=0), \
                    patch("emu.server.stream.time.monotonic_ns", return_value=0):
                stream.serve(Mock(), ws)
        sent = [call.args[0] for call in ws.send.call_args_list]
        self.assertIn(AUDIO_FLUSH_MARKER, [e.data for e in sent if isinstance(e, events.BytesMessage)])
        replies = [json.loads(e.data) for e in sent if isinstance(e, events.TextMessage)]
        self.assertFalse(replies[-1]["running"])


if __name__ == "__main__":
    unittest.main()
