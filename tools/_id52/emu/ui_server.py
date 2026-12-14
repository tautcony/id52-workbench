"""Real-time web UI server for the ID-52 Firmware UI Emulator (pure firmware framebuffer, no mock)."""

from __future__ import annotations

import argparse
import io
import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image

from .cpu import RxCpu, RxTrap
from .hooks import HookManager
from .memory import MemoryBus

ROOT = Path(__file__).resolve().parents[3]
FB_BASE = 0x0000B8DC
FB_WIDTH = 320
FB_HEIGHT = 280
FB_STRIDE = 0x280
FB_SIZE = FB_STRIDE * FB_HEIGHT

_HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>ID-52 Firmware UI Emulator</title>
<style>
  :root { --bg: #11161d; --panel: #1b222c; --border: #2c3746; --accent: #3b82f6; --text: #e6edf3; --muted: #8b949e; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); padding: 20px; }
  h1 { margin: 0 0 16px; font-size: 18px; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .badge { font-size: 11px; padding: 2px 8px; border-radius: 999px; background: #1f3a5f; color: #79c0ff; }
  .layout { display: grid; grid-template-columns: auto 340px; gap: 20px; align-items: start; max-width: 1060px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
  .lcd-wrap { background: #000; padding: 12px; border-radius: 8px; border: 2px solid #30363d; display: inline-block; }
  #lcd { width: 640px; height: 560px; image-rendering: pixelated; display: block; background: #000; }
  .keypad { margin-top: 14px; display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
  button { background: #26303d; color: var(--text); border: 1px solid #394657; border-radius: 6px; padding: 10px 8px; font-size: 13px; cursor: pointer; font-weight: 500; }
  button:hover { background: #313e4f; border-color: #4b5d73; }
  button:active { background: var(--accent); }
  button.primary { background: #1f4b8f; border-color: #3b82f6; }
  .stat { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: #a5d6ff; background: #0d1117; padding: 10px; border-radius: 6px; border: 1px solid var(--border); white-space: pre-wrap; }
</style>
</head>
<body>
  <h1>ID-52 Firmware UI Emulator <span class="badge">Pure Firmware LLE+HLE</span></h1>
  <div class="layout">
    <div class="card">
      <div class="lcd-wrap">
        <img id="lcd" width="640" height="560" alt="ID-52 LCD 320x280">
      </div>
      <div class="keypad">
        <button class="primary" onclick="sendAction('tick')">TICK (+1ms)</button>
        <button onclick="sendAction('step10k')">RUN 10k</button>
        <button onclick="sendAction('reset')">RESET</button>
        <button onclick="refreshState()">REFRESH</button>
      </div>
    </div>
    <div class="card">
      <h2 style="margin:0 0 12px;font-size:14px;">固件执行状态</h2>
      <div class="stat" id="stats">Loading...</div>
    </div>
  </div>
<script>
let lastSeq = -1;
async function refreshState() {
  const r = await fetch('/api/state');
  const s = await r.json();
  document.getElementById('stats').textContent =
    `PC: 0x${s.pc}\nSP: 0x${s.sp}\nSteps: ${s.steps}\nStatus: ${s.status}\nFB non-zero: ${s.fb_nonzero} bytes`;
  if (s.seq !== lastSeq) {
    lastSeq = s.seq;
    document.getElementById('lcd').src = `/api/frame.png?seq=${s.seq}`;
  }
}
async function sendAction(kind) {
  await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({type: kind})
  });
  await refreshState();
}
refreshState();
</script>
</body>
</html>
"""


class EmuSession:
    """Thread-safe emulator session running real firmware Cold Boot (no mock UI)."""

    def __init__(self, rom: bytes, ext_flash: bytes, *, eeprom: bytes = b"") -> None:
        self.lock = threading.Lock()
        self.rom = rom
        self.ext_flash = ext_flash
        if len(eeprom) > 0x40000:
            raise ValueError("EEPROM exceeds 256 KiB")
        self.eeprom = bytearray(eeprom.ljust(0x40000, b"\xff"))
        self.seq = 0
        self.status = "init"
        self._reset()

    def _reset(self) -> None:
        self.mem = MemoryBus(self.rom, self.ext_flash)
        self.hooks = HookManager()
        self.mem.mmio_reads[0x0008003C] = lambda a, s: 0xFF
        self.mem.mmio_reads[0x00080006] = lambda a, s: 0xFFFF
        self.mem.mmio_reads[0x000D0048] = lambda a, s: 0xFFFF
        self.hooks.register(0x0007D348, lambda c, m: self.hooks.ret(c, m, 0))

        def eeprom_transfer(c: RxCpu, m: MemoryBus) -> None:
            offset, buf, length = c.r[1:4]
            end = offset + length
            if end > len(self.eeprom):
                self.hooks.ret(c, m, 1)
                return
            if c.pc == 0xFFF01A80:
                m.write_bytes(buf, bytes(self.eeprom[offset:end]))
            else:
                self.eeprom[offset:end] = m.read_bytes(buf, length)
            self.hooks.ret(c, m, 0)

        self.hooks.register(0xFFF01A80, eeprom_transfer)
        self.hooks.register(0xFFF019ED, eeprom_transfer)
        self.hooks.register(0xFFEB6CF4, lambda c, m: self.hooks.ret(c, m, 0))
        self.hooks.register(0xFFE97353, lambda c, m: self.hooks.ret(c, m, 0))
        self.hooks.register(0xFFE96F28, lambda c, m: self.hooks.ret(c, m, 0))
        self.hooks.register(0xFFE97095, lambda c, m: self.hooks.ret(c, m, 0))
        self.hooks.register(0xFFEB6D94, lambda c, m: self.hooks.ret(c, m, 1))
        self.hooks.register(0xFFE8F346, lambda c, m: (m.write_u32(c.r[0], 0), False)[1])
        self.hooks.register(0xFFEB80FE, lambda c, m: (m.write_u8(0x0004BE03, 0), False)[1])
        self.hooks.register(0xFFEB823A, lambda c, m: (m.write_u8(c.r[13], 0), False)[1])
        self.hooks.register(0xFFEB6DF7, lambda c, m: (m.write_u8(0x0004BA68, 0), False)[1])

        self.cpu = RxCpu(self.mem, self.hooks)
        self.cpu.pc = self.mem.read_u32(0xFFFFFFFC)
        self._run_steps(60_000)

    def _run_steps(self, count: int) -> None:
        try:
            self.status = self.cpu.run(max_steps=count)
        except RxTrap as exc:
            self.status = f"trap: {exc}"
        self.seq += 1

    def render_png(self) -> bytes:
        with self.lock:
            raw = self.mem.read_bytes(FB_BASE, FB_SIZE)
        rgb = bytearray(FB_WIDTH * FB_HEIGHT * 3)
        pos = 0
        for y in range(FB_HEIGHT):
            row_off = y * FB_STRIDE
            for x in range(FB_WIDTH):
                p = (raw[row_off + x * 2] << 8) | raw[row_off + x * 2 + 1]
                rgb[pos] = ((p >> 11) & 0x1F) * 255 // 31
                rgb[pos + 1] = ((p >> 5) & 0x3F) * 255 // 63
                rgb[pos + 2] = (p & 0x1F) * 255 // 31
                pos += 3
        img = Image.frombytes("RGB", (FB_WIDTH, FB_HEIGHT), bytes(rgb))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def handle_action(self, payload: dict[str, Any]) -> None:
        with self.lock:
            kind = payload.get("type")
            if kind == "reset":
                self._reset()
            elif kind == "tick":
                self.cpu.trigger_interrupt(29, ipl=15)
                self._run_steps(10_000)
            elif kind == "step10k":
                self._run_steps(10_000)

    def state_dict(self) -> dict[str, Any]:
        with self.lock:
            fb = self.mem.read_bytes(FB_BASE, FB_SIZE)
            return {
                "seq": self.seq,
                "pc": f"{self.cpu.pc:08X}",
                "sp": f"{self.cpu.r[0]:08X}",
                "steps": self.cpu.steps,
                "status": self.status,
                "fb_nonzero": sum(1 for b in fb if b != 0),
            }


def make_handler(session: EmuSession) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                self._send(HTTPStatus.OK, "text/html; charset=utf-8", _HTML_PAGE.encode("utf-8"))
            elif path == "/api/state":
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
            elif path == "/api/frame.png":
                self._send(HTTPStatus.OK, "image/png", session.render_png())
            else:
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/action":
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                session.handle_action(payload)
                self._send(HTTPStatus.OK, "application/json", json.dumps(session.state_dict()).encode("utf-8"))
            else:
                self._send(HTTPStatus.NOT_FOUND, "text/plain", b"Not found")

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 ID-52 固件 UI 实时交互控制台")
    parser.add_argument("--rom", type=Path, default=ROOT / "build/127/component1.bin")
    parser.add_argument("--ext", type=Path, default=ROOT / "build/127/component4.bin")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8520)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    session = EmuSession(args.rom.read_bytes(), args.ext.read_bytes())
    server = ThreadingHTTPServer((args.host, args.port), make_handler(session))
    url = f"http://{args.host}:{args.port}/"
    print(f"ID-52 UI Emulator listening at {url}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
    return 0
