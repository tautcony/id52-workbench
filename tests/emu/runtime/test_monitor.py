"""Shared session control and read-only monitor views."""

import asyncio
import base64
import json
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import urlopen

from emu.runtime.session import EmuSession
from emu.ui_server import make_handler
from tests.emu.runtime.test_snapshot import _make_rom


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.session = EmuSession(_make_rom(), b"")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.session))
        self.base = f"http://127.0.0.1:{self.server.server_port}/api/"
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, **payload):
        body = json.dumps(payload).encode() if payload else None
        with urlopen(self.base + path, data=body, timeout=10) as response:
            return json.load(response)

    def test_monitor_and_inputs(self):
        self.request("action", type="gpio", port=2, pin=2, level=1)
        self.request("action", type="adc", unit=0, channel=6, value=1525)
        self.request("action", type="rtc", time="2026-05-12T10:20:30")
        devices = self.request("state")["devices"]
        self.assertEqual(devices["adc"]["channels"][0][6], 1525)
        self.assertEqual(devices["gpio"][2]["input"] & 4, 4)
        self.assertEqual(devices["rtc"], "2026-05-12T10:20:30")
        self.assertEqual(devices["cpu"]["registers"], self.session.cpu.r)
        self.request("action", type="gpio", port=2, pin=2, level=None)
        self.assertEqual(self.session.gpio.ext_mask[2] & 4, 0)
        for fields in (dict(type="adc", unit=0, channel=6, value=4096),
                       dict(type="gpio", port=1, pin=-1, level=1),
                       dict(type="power", external_mv=13000, battery_mv=-100)):
            with self.assertRaises(HTTPError) as error:
                self.request("action", **fields)
            self.assertEqual(error.exception.code, 400)
        assert self.session.subcpu is not None
        self.assertEqual(self.session.subcpu.external_mv, 12000)

    def test_ram_only(self):
        self.session.mem.ram_low[4:8] = b"TEST"
        self.assertEqual(self.request("memory?address=0x4&length=4")["hex"], "54 45 53 54")
        for address, size in ((0x87000, 1), (0x7FFFF, 2), (0, 4097), (0, 0), (-1, 1)):
            with self.assertRaises(HTTPError) as error:
                self.request(f"memory?address={address}&length={size}")
            self.assertEqual(error.exception.code, 400)

    def test_remote_pause(self):
        self.assertTrue(self.request("action", type="run")["running"])
        try:
            with self.assertRaises(HTTPError) as error:
                self.request("action", type="tick", count=500)
            self.assertEqual(error.exception.code, 400)
            deadline = time.monotonic() + 5
            while not self.session.ticks and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            stopped = self.request("action", type="pause")
        self.assertFalse(stopped["running"])
        self.assertGreater(stopped["ticks"], 0)
        self.assertEqual(stopped["run_ticks"], stopped["ticks"])
        self.assertLessEqual(stopped["run_ticks"], stopped["run_wall_ms"])
        self.assertAlmostEqual(stopped["run_ratio"], stopped["run_ticks"] / stopped["run_wall_ms"])
        self.assertEqual(self.request("action", type="tick", count=1)["ticks"], stopped["ticks"] + 1)

    def test_universal_screen_state_without_firmware_identity(self):
        from emu.runtime.screen import screen_state

        view = screen_state(self.session)
        self.assertEqual(view["kind"], "blank")
        self.assertEqual(view["source"], "layout")
        self.assertTrue(view["visible"])

        # Draw a synthetic 3-row list with cursor on row 2 directly into LCD GRAM.
        fb = bytearray(b"\xff\xff" * (320 * 280))
        fb[39 * 640:40 * 640] = b"\x84\x10" * 320
        for row in range(3):
            y = 48 + 40 * row
            fb[(y * 320 + 12) * 2:(y * 320 + 100) * 2] = b"\x00\x00" * 88
        for y in range(80, 118):
            fb[(y * 320) * 2:(y * 320 + 300) * 2] = b"\x00\x1f" * 300
        view = screen_state(self.session, bytes(fb))
        self.assertEqual(view["kind"], "list")
        self.assertEqual(view["cursor"], 2)
        self.assertEqual(len(view["items"]), 3)
        self.assertEqual(view["selected"], {"label": None})

    def test_mcp_stdio(self):
        import sys

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.types import ImageContent

        async def exercise():
            params = StdioServerParameters(command=sys.executable, args=[
                "-c", "from emu.ui_server import main; main()", "mcp", "--port", str(self.server.server_port),
            ])
            async with stdio_client(params, errlog=sys.stderr) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    response = await client.call_tool("set_power", {"external_mv": 13100})
                    self.assertFalse(response.isError)
                    assert self.session.subcpu is not None
                    self.assertEqual(self.session.subcpu.external_mv, 13100)
                    limit = await client.call_tool("set_realtime", {"enabled": False})
                    assert limit.structuredContent is not None
                    self.assertFalse(limit.structuredContent["realtime"])
                    view = await client.call_tool("inspect_device", {"device": "screen"})
                    assert view.structuredContent is not None
                    self.assertEqual(view.structuredContent["screen"], self.session.state_dict()["devices"]["screen"])
                    image = await client.call_tool("screen", {})
                    assert isinstance(image.content[0], ImageContent)
                    self.assertEqual(base64.b64decode(image.content[0].data), self.session.frame_png())
                    info = await client.call_tool("inspect_device", {"device": "cpu"})
                    assert info.structuredContent is not None
                    self.assertEqual(info.structuredContent["cpu"]["psw"], self.session.cpu.psw)
                    invalid = await client.call_tool("read_memory", {"address": "0x87000"})
                    self.assertTrue(invalid.isError)

        asyncio.run(exercise())
